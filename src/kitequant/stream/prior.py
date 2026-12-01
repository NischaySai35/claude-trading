"""Offline prior for the streaming brain (docs/23, owner LEARN).

A LightGBM multiclass model trained on ~11 years of 1-minute NIFTY bars (plus NIFTY BANK,
INDIA VIX and daily NIFTY futures OI/basis). It gives the engine a slow, multi-timescale
directional prior; the online FTRL model (model.py) adapts on top of it.

- Features (`features_from_minutes`): causal only. Rolling/EWMA/groupby-cumulative ops over
  past bars; daily futures context is shifted to the previous session. The engine can call
  the same function on its 1-minute ring buffer and take the last row (keep >= MIN_BARS bars
  so EWMAs and 1-day windows match the offline values).
- Labels: forward close-to-close move over H minutes within the same session, classified
  down / flat / up beyond a cost-equivalent band of COST_PTS NIFTY points at a NIFTY level of
  REF_LEVEL (i.e. a relative band of 4/25000 = 1.6 bp, so old low-price years are comparable).
- Validation: purged walk-forward by calendar year. Train on all earlier years with a
  1-day embargo before the test year (labels look <= 30 min ahead, so 1 day purges them).
- Score: P(up) - P(down) in [-1, 1].
"""
# REUSE-CHECKED: alpha158|walk-forward|lake loader -> ml/alpha.py (monthly WF, triple barrier,
# 5-min rows). This module adds a live-callable feature function, yearly purged WF and
# per-horizon model files for the stream engine; feature ideas are borrowed from alpha.py.

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

MIN = Path("data") / "lake" / "kite" / "minute"
FUT = Path("data") / "lake" / "kite" / "futcont"
MODELS = Path("models")
PRIOR_HORIZONS: tuple[int, ...] = (5, 15, 30)  # minutes
COST_PTS = 4.0
REF_LEVEL = 25000.0
MIN_BARS = 1500  # ~4 sessions of history for live parity
RET_W = (1, 3, 5, 15, 30, 60, 240, 375)
VOL_W = (5, 15, 30, 60, 240, 375)
EWM_SPANS = (5, 15, 60, 240)
RANGE_W = (15, 60, 375)
LGB_PARAMS: dict[str, Any] = {
    "objective": "multiclass",
    "num_class": 3,
    "learning_rate": 0.03,
    "num_leaves": 31,
    "min_data_in_leaf": 800,
    "feature_fraction": 0.7,
    "bagging_fraction": 0.7,
    "bagging_freq": 1,
    "lambda_l2": 5.0,
    "verbose": -1,
    "seed": 7,
    "num_threads": 4,
}
N_ROUNDS = 250


# ------------------------------------------------------------------------------- data
def _read(path: Path, cols: list[str]) -> pd.DataFrame:
    df = pd.read_parquet(path, columns=["date", *cols])
    df["date"] = pd.to_datetime(df["date"])
    return df.drop_duplicates("date").set_index("date").sort_index()


def load_lake_minutes(start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """NIFTY 50 OHLC with bank_close and vix_close aligned (forward-filled, causal)."""
    nf = _read(MIN / "NIFTY_50.parquet", ["open", "high", "low", "close"])
    bk = _read(MIN / "NIFTY_BANK.parquet", ["close"])["close"]
    vx = _read(MIN / "INDIA_VIX.parquet", ["close"])["close"]
    nf["bank_close"] = bk.reindex(nf.index).ffill()
    nf["vix_close"] = vx.reindex(nf.index).ffill()
    t = nf.index.hour * 60 + nf.index.minute
    nf = nf[(t >= 9 * 60 + 15) & (t <= 15 * 60 + 29)]  # regular session only
    if start:
        nf = nf[nf.index >= pd.Timestamp(start)]
    if end:
        nf = nf[nf.index <= pd.Timestamp(end)]
    return nf


def load_fut_daily() -> pd.DataFrame:
    """Daily NIFTY continuous futures (close, oi) for previous-session context."""
    return _read(FUT / "NIFTY_day.parquet", ["close", "oi"])


# ------------------------------------------------------------------------------- features
def features_from_minutes(df: pd.DataFrame, fut_daily: pd.DataFrame | None = None) -> pd.DataFrame:
    """Causal multi-timescale features for every row of `df`.

    df: DatetimeIndex (or a 'date' column) of 1-minute bars, columns open/high/low/close and
    optionally bank_close, vix_close. fut_daily: optional daily frame (index date, columns
    close, oi) of NIFTY futures; each session gets the PREVIOUS session's OI change and basis.
    Row t uses only rows <= t (plus daily data dated before t's session).
    """
    if "date" in df.columns:
        df = df.set_index(pd.to_datetime(df["date"]))
    df = df.sort_index()
    idx = df.index
    c = df["close"].astype(float)
    h = df["high"].astype(float) if "high" in df else c
    lo = df["low"].astype(float) if "low" in df else c
    o = df["open"].astype(float) if "open" in df else c
    lc = np.log(c)
    r1 = lc.diff()
    f: dict[str, pd.Series] = {}
    rv60 = r1.rolling(60, min_periods=20).std()
    for w in RET_W:
        rw = lc - lc.shift(w)
        f[f"ret_{w}"] = rw
        f[f"z_{w}"] = rw / (rv60 * np.sqrt(w) + 1e-9)
    for w in VOL_W:
        f[f"rv_{w}"] = r1.rolling(w, min_periods=max(3, w // 3)).std()
    f["rv_ratio_5_60"] = f["rv_5"] / (f["rv_60"] + 1e-9)
    f["rv_ratio_15_375"] = f["rv_15"] / (f["rv_375"] + 1e-9)
    f["rv_ratio_60_375"] = f["rv_60"] / (f["rv_375"] + 1e-9)
    for s in EWM_SPANS:
        f[f"ewm_d_{s}"] = (c / c.ewm(span=s, adjust=False).mean() - 1) / (rv60 + 1e-9)
    f["ewm_x_15_60"] = (
        c.ewm(span=15, adjust=False).mean() / c.ewm(span=60, adjust=False).mean() - 1
    ) / (rv60 + 1e-9)
    for n in (14, 60):
        up = r1.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
        dn = (-r1).clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
        f[f"rsi_{n}"] = up / (up + dn + 1e-12)
    for w in RANGE_W:
        mx, mn = h.rolling(w, min_periods=2).max(), lo.rolling(w, min_periods=2).min()
        f[f"rpos_{w}"] = (c - mn) / (mx - mn + 1e-9)
        f[f"rwidth_{w}"] = (mx - mn) / c
    f["eff_30"] = (c - c.shift(30)).abs() / (c.diff().abs().rolling(30).sum() + 1e-9)
    f["kbody"] = (c - o) / o
    f["kwick"] = (h - lo) / o
    # --- session structure (cumulative within the day: causal)
    day = pd.Series(idx.normalize(), index=idx)
    g = c.groupby(day.values)
    day_open = o.groupby(day.values).transform("first")
    f["ret_open"] = np.log(c / day_open)
    hi_d = h.groupby(day.values).cummax()
    lo_d = lo.groupby(day.values).cummin()
    f["pos_day"] = (c - lo_d) / (hi_d - lo_d + 1e-9)
    f["range_day"] = (hi_d - lo_d) / c
    last = g.last()
    prev_close = pd.Series(last.shift(1).to_numpy(), index=last.index)
    pc = day.map(prev_close)
    f["gap"] = np.log(day_open / pc)
    f["ret_prevclose"] = np.log(c / pc)
    mins = pd.Series((idx.hour - 9) * 60 + idx.minute - 15, index=idx, dtype=float)
    f["tod"] = mins
    f["dow"] = pd.Series(idx.day_of_week, index=idx, dtype=float)
    in_or = mins < 15
    or_hi = h.where(in_or).groupby(day.values).cummax().groupby(day.values).ffill()
    or_lo = lo.where(in_or).groupby(day.values).cummin().groupby(day.values).ffill()
    orw = (or_hi - or_lo) / 2
    f["or_pos"] = ((c - (or_hi + or_lo) / 2) / (orw + 1e-9)).where(mins >= 15, 0.0)
    f["or_width"] = (or_hi - or_lo) / c
    tp = (h + lo + c) / 3
    f["twap_dev"] = (
        c / tp.groupby(day.values).cumsum() * tp.groupby(day.values).cumcount().add(1) - 1
    )
    # --- BANKNIFTY divergence
    if "bank_close" in df:
        lb = np.log(df["bank_close"].astype(float))
        for w in (5, 15, 60, 375):
            br = lb - lb.shift(w)
            f[f"bank_ret_{w}"] = br
            f[f"div_{w}"] = br - f[f"ret_{w}"]
    # --- VIX
    if "vix_close" in df:
        v = df["vix_close"].astype(float)
        f["vix"] = v
        f["vix_chg_30"] = np.log(v / v.shift(30))
        vday = v.groupby(day.values).last()
        vprev = day.map(pd.Series(vday.shift(1).to_numpy(), index=vday.index))
        f["vix_chg_day"] = np.log(v / vprev)
        f["vix_vs_rv"] = v / 100 / (f["rv_375"] * np.sqrt(375 * 252) + 1e-9)
    # --- futures (previous session only)
    if fut_daily is not None and len(fut_daily):
        fd = fut_daily.copy()
        fd.index = pd.to_datetime(fd.index).normalize()
        oi = fd["oi"].astype(float).where(fd["oi"] > 0)
        ctx = pd.DataFrame({"fut_oi_chg": np.log(oi / oi.shift(1)), "fut_close": fd["close"]})
        days = pd.DatetimeIndex(sorted(set(day.values)))
        # value known at session d = last futures row strictly before d
        pos = ctx.index.searchsorted(days, side="left") - 1
        ok = pos >= 0
        oi_chg = np.full(len(days), np.nan)
        fclose = np.full(len(days), np.nan)
        oi_chg[ok] = ctx["fut_oi_chg"].to_numpy()[pos[ok]]
        fclose[ok] = ctx["fut_close"].to_numpy()[pos[ok]]
        dmap_oi = pd.Series(oi_chg, index=days)
        dmap_fc = pd.Series(fclose, index=days)
        f["fut_oi_chg_prev"] = day.map(dmap_oi)
        f["fut_basis_prev"] = day.map(dmap_fc) / pc - 1
    out = pd.DataFrame(f, index=idx)
    return out.replace([np.inf, -np.inf], np.nan).astype("float32")


def feature_names(
    with_bank: bool = True, with_vix: bool = True, with_fut: bool = True
) -> list[str]:
    rng = pd.date_range("2024-01-01 09:15", periods=5, freq="min")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0}, index=rng)
    if with_bank:
        df["bank_close"] = 1.0
    if with_vix:
        df["vix_close"] = 1.0
    fut = pd.DataFrame({"close": [1.0], "oi": [1.0]}, index=[pd.Timestamp("2023-12-29")])
    return list(features_from_minutes(df, fut if with_fut else None).columns)


# ------------------------------------------------------------------------------- labels
def make_labels(df: pd.DataFrame, horizon: int, cost_pts: float = COST_PTS) -> pd.DataFrame:
    """fwd = log(c[t+H]/c[t]) within the same session (NaN otherwise); label 0/1/2 = down/flat/up
    beyond the relative band cost_pts/REF_LEVEL."""
    c = df["close"].to_numpy(float)
    day = df.index.normalize().to_numpy()
    fwd = np.full(len(c), np.nan)
    if len(c) > horizon:
        same = day[horizon:] == day[:-horizon]
        r = np.log(c[horizon:] / c[:-horizon])
        fwd[:-horizon] = np.where(same, r, np.nan)
    band = cost_pts / REF_LEVEL
    lab = np.where(fwd > band, 2, np.where(fwd < -band, 0, 1)).astype(float)
    lab[~np.isfinite(fwd)] = np.nan
    return pd.DataFrame({"fwd": fwd, "label": lab}, index=df.index)


# ------------------------------------------------------------------------------- training
def _metrics(
    score: np.ndarray, proba: np.ndarray, y: np.ndarray, fwd: np.ndarray
) -> dict[str, float]:
    acc = float((proba.argmax(1) == y).mean())
    base = float(pd.Series(y).value_counts(normalize=True).max())
    ic = float(pd.Series(score).corr(pd.Series(fwd), method="spearman"))
    thr = np.quantile(np.abs(score), 0.9)
    top = np.abs(score) >= thr
    nz = top & (fwd != 0)
    hit = float((np.sign(score[nz]) == np.sign(fwd[nz])).mean()) if nz.any() else float("nan")
    cap = float((np.sign(score[top]) * fwd[top]).mean() * REF_LEVEL)
    up_rate = float((fwd > 0).mean())
    return {
        "n": len(y),
        "acc": acc,
        "base": base,
        "ic": ic,
        "top10_hit": hit,
        "top10_pts": cap,
        "up_rate": up_rate,
    }


def train_prior(
    horizons: tuple[int, ...] = PRIOR_HORIZONS,
    step: int = 5,
    first_test_year: int = 2018,
    out_dir: Path = MODELS,
    n_rounds: int = N_ROUNDS,
    verbose: bool = True,
) -> pd.DataFrame:
    """Purged yearly walk-forward + final fit on all data. Saves models/stream_prior_h{H}.txt
    with .meta.json and returns the out-of-sample table (one row per horizon x test year)."""
    import lightgbm as lgb

    t0 = time.time()
    raw = load_lake_minutes()
    fut = load_fut_daily()
    X = features_from_minutes(raw, fut)
    names = list(X.columns)
    mins = X["tod"].to_numpy()
    if verbose:
        print(f"features {X.shape} in {time.time() - t0:.0f}s", flush=True)
    rows: list[dict[str, Any]] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for H in horizons:
        lab = make_labels(raw, H)
        keep = (mins >= 5) & (mins % step == 0) & np.isfinite(lab["label"].to_numpy())
        keep &= np.isfinite(X["rv_60"].to_numpy())
        Xs, ys = X[keep], lab[keep]
        years = Xs.index.year.to_numpy()
        for yr in range(first_test_year, int(years.max()) + 1):
            test = years == yr
            embargo = pd.Timestamp(f"{yr}-01-01") - pd.Timedelta(days=1)
            train = Xs.index < embargo
            if test.sum() == 0 or train.sum() < 20_000:
                continue
            mdl = lgb.train(
                LGB_PARAMS, lgb.Dataset(Xs[train], ys["label"][train]), num_boost_round=n_rounds
            )
            p = mdl.predict(Xs[test])
            s = p[:, 2] - p[:, 0]
            m = _metrics(s, p, ys["label"][test].to_numpy(), ys["fwd"][test].to_numpy())
            rows.append({"h": H, "year": yr, **m})
            if verbose:
                print(
                    f"h{H} {yr}: n={m['n']} acc={m['acc']:.3f} base={m['base']:.3f} "
                    f"ic={m['ic']:+.3f} top10hit={m['top10_hit']:.3f} pts={m['top10_pts']:+.2f} "
                    f"[{time.time() - t0:.0f}s]",
                    flush=True,
                )
        final = lgb.train(LGB_PARAMS, lgb.Dataset(Xs, ys["label"]), num_boost_round=n_rounds)
        final.save_model(str(out_dir / f"stream_prior_h{H}.txt"))
        imp = pd.Series(final.feature_importance("gain"), index=names).sort_values(ascending=False)
        meta = {
            "horizon_min": H,
            "features": names,
            "train_start": str(Xs.index.min()),
            "train_end": str(Xs.index.max()),
            "rows": len(Xs),
            "step_min": step,
            "cost_pts": COST_PTS,
            "ref_level": REF_LEVEL,
            "min_bars": MIN_BARS,
            "classes": ["down", "flat", "up"],
            "score": "p_up - p_down",
            "params": LGB_PARAMS,
            "n_rounds": n_rounds,
            "top_features": imp.head(15).round(1).to_dict(),
            "oos": [r for r in rows if r["h"] == H],
        }
        (out_dir / f"stream_prior_h{H}.meta.json").write_text(json.dumps(meta, indent=1))
    table = pd.DataFrame(rows)
    if verbose:
        print(f"done in {time.time() - t0:.0f}s", flush=True)
    return table


# ------------------------------------------------------------------------------- live scoring
class PriorModel:
    """Loads models/stream_prior_h{H}.txt; score() returns P(up)-P(down) in [-1, 1]."""

    def __init__(
        self,
        horizons: tuple[int, ...] = PRIOR_HORIZONS,
        model_dir: Path = MODELS,
        default_horizon: int = 15,
    ) -> None:
        import lightgbm as lgb

        self.boosters: dict[int, Any] = {}
        self.meta: dict[int, dict[str, Any]] = {}
        for H in horizons:
            path = Path(model_dir) / f"stream_prior_h{H}.txt"
            if path.exists():
                self.boosters[H] = lgb.Booster(model_file=str(path))
                self.meta[H] = json.loads(path.with_suffix(".meta.json").read_text())
        if not self.boosters:
            raise FileNotFoundError(f"no stream_prior_h*.txt in {model_dir}; run train_prior()")
        self.default_horizon = (
            default_horizon if default_horizon in self.boosters else next(iter(self.boosters))
        )
        self.names: list[str] = self.meta[self.default_horizon]["features"]

    def _row(self, x: Any) -> np.ndarray:
        if isinstance(x, dict):
            return np.array([[float(x.get(n, np.nan)) for n in self.names]])
        if isinstance(x, pd.Series):
            return x.reindex(self.names).to_numpy(float)[None, :]
        if isinstance(x, pd.DataFrame):
            return x.reindex(columns=self.names).to_numpy(float)
        a = np.asarray(x, dtype=float)
        return a[None, :] if a.ndim == 1 else a

    def score(self, x: Any, horizon: int | None = None) -> float:
        """x: dict / Series / 1-D array (in self.names order) of one row. NaN = missing."""
        b = self.boosters[horizon or self.default_horizon]
        p = b.predict(self._row(x)[-1:])
        return float(np.clip(p[0, 2] - p[0, 0], -1.0, 1.0))

    def scores(self, x: Any) -> dict[int, float]:
        return {H: self.score(x, H) for H in self.boosters}

    def proba(self, x: Any, horizon: int | None = None) -> np.ndarray:
        """(n, 3) probabilities [down, flat, up]."""
        return self.boosters[horizon or self.default_horizon].predict(self._row(x))

    def score_minutes(
        self, df: pd.DataFrame, fut_daily: pd.DataFrame | None = None
    ) -> dict[int, float]:
        """Convenience for the engine: features from a 1-minute ring buffer, score the last bar."""
        feats = features_from_minutes(df, fut_daily)
        return self.scores(feats.iloc[-1])
