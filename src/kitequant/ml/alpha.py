"""Qlib-style direction model for NIFTY intraday (`kq ml-train`), built from the open-source
state of the art (research notes in docs/16):

- Features: Alpha158-inspired price/volatility factors (Microsoft Qlib) on 1-minute NIFTY, plus
  NIFTY BANK, INDIA VIX and day-structure features. Computed point-in-time from past bars only.
- Labels: triple-barrier (Lopez de Prado). Within the next H minutes, which comes first:
  +k*sigma (up=2), -k*sigma (down=0), or neither (time=1). sigma = recent 1-min vol * sqrt(H).
- Model: LightGBM multiclass (Qlib's standard strong baseline; zero-shot foundation models
  such as Chronos/TimesFM underperform LightGBM on returns per arXiv 2511.18578).
- Validation: purged walk-forward. Train on all data up to the month start minus an embargo
  (purge) of H minutes + 1 day, predict the next month, roll. Nothing from the future leaks.
Outputs out-of-sample probabilities per decision minute to data/lake/ml/oos_<tag>.parquet,
which the brain lab replays as the `ml` persona (score = P(up) - P(down)).
"""
# REUSE-CHECKED: alpha158|triple barrier|walk-forward across repo -> ml/meta.py + winrate.py
# meta-label ORB trades (per-signal features, FeatureTracker); this is an index-direction model
# on minute data with purged walk-forward; reuses labsynth's lake loader paths.

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

MIN = Path("data") / "lake" / "kite" / "minute"
OUT = Path("data") / "lake" / "ml"
WINDOWS = (5, 10, 20, 30, 60)


def _load(name: str) -> Any:
    import pandas as pd

    df = pd.read_parquet(MIN / f"{name}.parquet", columns=["date", "open", "high", "low", "close"])
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date").sort_index()


def build_features(step: int = 5) -> Any:
    """One row per `step` minutes of each session (09:30-15:00), features from the past only."""
    import numpy as np
    import pandas as pd

    nf = _load("NIFTY_50")
    bk = _load("NIFTY_BANK").reindex(nf.index).ffill()
    vx = _load("INDIA_VIX").reindex(nf.index).ffill()
    c, o, h, lo = nf["close"], nf["open"], nf["high"], nf["low"]
    r1 = np.log(c).diff()
    day = nf.index.normalize()
    f = pd.DataFrame(index=nf.index)
    # --- Alpha158-style k-line + rolling factors
    f["KMID"] = (c - o) / o
    f["KLEN"] = (h - lo) / o
    f["KUP"] = (h - np.maximum(o, c)) / o
    f["KLOW"] = (np.minimum(o, c) - lo) / o
    for w in WINDOWS:
        f[f"ROC{w}"] = c / c.shift(w) - 1
        f[f"MA{w}"] = c.rolling(w).mean() / c - 1
        f[f"STD{w}"] = r1.rolling(w).std()
        mx, mn = h.rolling(w).max(), lo.rolling(w).min()
        f[f"MAX{w}"] = mx / c - 1
        f[f"MIN{w}"] = mn / c - 1
        f[f"RSV{w}"] = (c - mn) / (mx - mn + 1e-9)
        f[f"CNTP{w}"] = (r1 > 0).rolling(w).mean()
        pos = r1.clip(lower=0).rolling(w).sum()
        f[f"SUMP{w}"] = pos / (r1.abs().rolling(w).sum() + 1e-12)
        idx = pd.Series(np.arange(len(c)), index=c.index, dtype=float)
        cov = c.rolling(w).cov(idx)
        f[f"BETA{w}"] = cov / idx.rolling(w).var() / c
        f[f"CORR{w}"] = c.rolling(w).corr(idx)
        f[f"BANK_ROC{w}"] = bk["close"] / bk["close"].shift(w) - 1
        f[f"DIV{w}"] = f[f"BANK_ROC{w}"] - f[f"ROC{w}"]
    # --- volatility regime
    f["VIX"] = vx["close"]
    f["VIX_CHG30"] = vx["close"] / vx["close"].shift(30) - 1
    # --- day structure (no look-ahead: groupby-expanding within the day)
    g = c.groupby(day)
    day_open = g.transform("first")
    f["RET_OPEN"] = c / day_open - 1
    hi_so_far = h.groupby(day).cummax()
    lo_so_far = lo.groupby(day).cummin()
    f["POS_DAY"] = (c - lo_so_far) / (hi_so_far - lo_so_far + 1e-9)
    prev_close = g.transform("last").shift(1)
    prev_close = prev_close.groupby(day).transform("first")  # yesterday's last close
    f["GAP"] = day_open / prev_close - 1
    mins = (nf.index.hour - 9) * 60 + nf.index.minute - 15
    f["TOD"] = mins
    f["DOW"] = nf.index.dayofweek
    in_or = mins < 15
    or_hi = h.where(in_or).groupby(day).transform("max")
    or_lo = lo.where(in_or).groupby(day).transform("min")
    f["ORB"] = np.where(mins >= 15, (c - (or_hi + or_lo) / 2) / ((or_hi - or_lo) / 2 + 1e-9), 0)
    tp = (h + lo + c) / 3
    f["TWAP_DEV"] = c / tp.groupby(day).transform(lambda s: s.expanding().mean()) - 1
    keep = (mins >= 15) & (mins <= 345) & (mins % step == 0)
    return f[keep].replace([np.inf, -np.inf], np.nan), nf


def triple_barrier(nf: Any, rows: Any, horizon: int = 30, k: float = 1.0) -> Any:
    """2 = upper barrier first, 0 = lower first, 1 = neither within `horizon` minutes (same day)."""
    import numpy as np
    import pandas as pd

    c = nf["close"].to_numpy()
    h = nf["high"].to_numpy()
    lo = nf["low"].to_numpy()
    r1 = np.diff(np.log(c), prepend=np.log(c[0]))
    vol = pd.Series(r1).rolling(60).std().to_numpy() * np.sqrt(horizon)
    pos = nf.index.get_indexer(rows.index)
    days = nf.index.normalize().to_numpy()
    out = np.full(len(pos), 1, dtype=np.int8)
    ret = np.zeros(len(pos))
    for n, i in enumerate(pos):
        if not np.isfinite(vol[i]) or vol[i] <= 0:
            out[n] = -1
            continue
        j_end = min(i + horizon, len(c) - 1)
        while days[j_end] != days[i]:
            j_end -= 1
        up, dn = c[i] * (1 + k * vol[i]), c[i] * (1 - k * vol[i])
        lab = 1
        for j in range(i + 1, j_end + 1):
            if h[j] >= up and lo[j] <= dn:
                lab = 1  # both in one bar: ambiguous, call it neither
                break
            if h[j] >= up:
                lab = 2
                break
            if lo[j] <= dn:
                lab = 0
                break
        out[n] = lab
        ret[n] = c[j_end] / c[i] - 1
    return pd.DataFrame({"label": out, "fwd_ret": ret}, index=rows.index)


def walk_forward(
    start_test: date = date(2019, 1, 1),
    horizon: int = 30,
    k: float = 1.0,
    tag: str = "h30",
    version: int = 1,
) -> Any:
    import lightgbm as lgb
    import pandas as pd

    if version == 2:
        from kitequant.ml.features_v2 import build_features_v2

        X, nf = build_features_v2()
    else:
        X, nf = build_features()
    y = triple_barrier(nf, X, horizon, k)
    data = X.join(y)
    data = data[data["label"] >= 0].dropna(subset=["ROC60", "VIX"])
    feats = list(X.columns)
    months = pd.period_range(pd.Timestamp(start_test), data.index.max(), freq="M")
    preds = []
    params = {
        "objective": "multiclass",
        "num_class": 3,
        "learning_rate": 0.05,
        "num_leaves": 31,
        "min_data_in_leaf": 200,
        "feature_fraction": 0.7,
        "bagging_fraction": 0.7,
        "bagging_freq": 1,
        "lambda_l2": 1.0,
        "verbose": -1,
        "seed": 7,
    }
    for m in months:
        t0 = m.start_time
        t1 = m.end_time
        embargo = t0 - pd.Timedelta(days=1)  # purge: labels look H minutes ahead + 1 day gap
        train = data[data.index < embargo]
        test = data[(data.index >= t0) & (data.index <= t1)]
        if len(test) == 0 or len(train) < 20_000:
            continue
        model = lgb.train(params, lgb.Dataset(train[feats], train["label"]), num_boost_round=200)
        p = model.predict(test[feats])
        preds.append(
            pd.DataFrame(
                {
                    "p_down": p[:, 0],
                    "p_none": p[:, 1],
                    "p_up": p[:, 2],
                    "label": test["label"],
                    "fwd_ret": test["fwd_ret"],
                },
                index=test.index,
            )
        )
        print(f"  {m}: train {len(train):,} rows, test {len(test):,}", flush=True)
    oos = pd.concat(preds)
    OUT.mkdir(parents=True, exist_ok=True)
    oos.to_parquet(OUT / f"oos_{tag}.parquet")
    imp = pd.Series(model.feature_importance("gain"), index=feats).sort_values(ascending=False)
    imp.to_csv(OUT / f"importance_{tag}.csv")
    return oos, imp


def evaluate(oos: Any) -> str:
    """Out-of-sample quality: accuracy vs base rate, IC, and the move captured per signal."""
    import numpy as np

    pred = oos[["p_down", "p_none", "p_up"]].to_numpy().argmax(1)
    acc = (pred == oos["label"].to_numpy()).mean()
    base = oos["label"].value_counts(normalize=True).max()
    score = oos["p_up"] - oos["p_down"]
    ic = np.corrcoef(score, oos["fwd_ret"])[0, 1]
    lines = [f"OOS rows {len(oos):,} | accuracy {acc:.1%} vs base rate {base:.1%} | IC {ic:+.3f}"]
    nifty = 25000.0
    for thr in (0.1, 0.2, 0.3, 0.4):
        sel = score.abs() >= thr
        if sel.sum() == 0:
            continue
        cap = (np.sign(score[sel]) * oos["fwd_ret"][sel]).mean() * nifty
        hit = (np.sign(score[sel]) == np.sign(oos["fwd_ret"][sel])).mean()
        lines.append(
            f"  |score|>={thr:.1f}: {sel.mean():6.1%} of minutes, direction hit {hit:.1%}, "
            f"avg 30-min move captured {cap:+.1f} NIFTY pts (friction ~3 pts + decay)"
        )
    return "\n".join(lines)
