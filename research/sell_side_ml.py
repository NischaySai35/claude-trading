# REUSE-CHECKED: side-choice experiment; reuses realbt.backtest/nifty_daily, no new pricing.
"""Can a learned daily-direction model choose the spread side better than the 20-day trend?

For every 1-DTE entry we have BOTH real outcomes (put spread and call spread, same filters),
so any side rule is scored exactly. Model: walk-forward (retrained each Jan on earlier years
only) logistic regression and LightGBM on daily NIFTY/VIX features; target = next-day return
sign. Rules: trend (baseline), ml, ml-with-skip (trade only if confident), trend+ml agree.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from kitequant.costs import CostModel
from kitequant.options.realbt import SellCfg, backtest, nifty_daily


def features() -> pd.DataFrame:
    d = nifty_daily().dropna(subset=["nifty"])
    px, r = d["nifty"], np.log(d["nifty"]).diff()
    f = pd.DataFrame(index=d.index)
    for n in (1, 2, 5, 10, 20, 60):
        f[f"ret{n}"] = px / px.shift(n) - 1
    f["sma20_dist"] = px / px.rolling(20).mean() - 1
    f["sma50_dist"] = px / px.rolling(50).mean() - 1
    f["rv5"] = r.rolling(5).std() * np.sqrt(252) * 100
    f["rv20"] = d["rv20"]
    f["vix"] = d["vix"]
    f["vix_chg5"] = d["vix"] / d["vix"].shift(5) - 1
    f["vrp"] = d["vix"] / d["rv20"]
    f["hi20_dist"] = px / px.rolling(20).max() - 1
    f["lo20_dist"] = px / px.rolling(20).min() - 1
    f["up_days10"] = (r > 0).rolling(10).mean()
    f["target"] = (px.shift(-1) > px).astype(int)
    return f.dropna()


class Logit:
    """Standardised L2 logistic regression (numpy, gradient descent)."""

    def __init__(self, l2: float = 10.0) -> None:
        self.l2 = l2

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "Logit":
        a = X.to_numpy(float)
        self.mu, self.sd = a.mean(0), a.std(0) + 1e-9
        z = (a - self.mu) / self.sd
        t = y.to_numpy(float)
        self.w, self.b = np.zeros(z.shape[1]), 0.0
        for _ in range(2000):
            p = 1 / (1 + np.exp(-(z @ self.w + self.b)))
            g = p - t
            self.w -= 0.1 * (z.T @ g / len(t) + self.l2 * self.w / len(t))
            self.b -= 0.1 * g.mean()
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        z = (X.to_numpy(float) - self.mu) / self.sd
        p = 1 / (1 + np.exp(-(z @ self.w + self.b)))
        return np.column_stack([1 - p, p])


class Gbm:
    """LightGBM native API (no scikit-learn), small and heavily regularised."""

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "Gbm":
        import lightgbm as lgb

        params = {"objective": "binary", "learning_rate": 0.03, "num_leaves": 7,
                  "min_data_in_leaf": 50, "bagging_fraction": 0.8, "bagging_freq": 1,
                  "feature_fraction": 0.8, "verbose": -1, "seed": 7}
        self.m = lgb.train(params, lgb.Dataset(X, y), num_boost_round=200)
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        p = self.m.predict(X)
        return np.column_stack([1 - p, p])


def main() -> None:

    c = CostModel(backfill_earliest=True)
    span = (date(2019, 2, 1), date(2026, 11, 20))
    puts = {t.entry: t.net for t in backtest(SellCfg("p", "put_spread", 1, 0.75, 100.0, 1.2, 0.0), c, *span)}
    calls = {t.entry: t.net for t in backtest(SellCfg("c", "call_spread", 1, 0.75, 100.0, 1.2, 0.0), c, *span)}
    f = features()
    X = [x for x in f.columns if x != "target"]
    models = {
        "logit": lambda: Logit(l2=10.0),
        "lgbm": lambda: Gbm(),
    }
    prob = {k: pd.Series(index=f.index, dtype=float) for k in models}
    for y in range(2019, 2027):
        tr, te = f[f.index.year < y], f[f.index.year == y]
        tr = tr.iloc[:-1]  # the last training row's target looks into year y
        for k, mk in models.items():
            m = mk().fit(tr[X], tr["target"])
            prob[k].loc[te.index] = m.predict_proba(te[X])[:, 1]
    days = sorted(set(puts) & set(calls))
    rows = []
    for d in days:
        ts = pd.Timestamp(d)
        if ts not in f.index or pd.isna(prob["logit"].get(ts)):
            continue
        up_trend = f.loc[ts, "ret20"] > 0
        rec = {"d": d, "y": d.year, "trend": puts[d] if up_trend else calls[d],
               "next_up": f.loc[ts, "target"]}
        for k in models:
            p = prob[k][ts]
            rec[k] = puts[d] if p > 0.5 else calls[d]
            rec[f"{k}_skip"] = (puts[d] if p > 0.5 else calls[d]) if abs(p - 0.5) > 0.04 else 0.0
            rec[f"trend+{k}"] = rec["trend"] if (p > 0.5) == up_trend else 0.0
            rec[f"{k}_hit"] = int((p > 0.5) == bool(f.loc[ts, "target"]))
        rows.append(rec)
    r = pd.DataFrame(rows)
    rules = ["trend", "logit", "logit_skip", "trend+logit", "lgbm", "lgbm_skip", "trend+lgbm"]
    print(f"{len(r)} entry days scored; trend direction hit "
          f"{((f.loc[pd.to_datetime(r.d), 'ret20'] > 0).astype(int).values == r.next_up).mean():.1%}, "
          f"logit hit {r.logit_hit.mean():.1%}, lgbm hit {r.lgbm_hit.mean():.1%}")
    print(f"{'rule':<13}{'total':>9}{'19-22':>9}{'23-26':>9}{'traded':>8}  per year")
    for k in rules:
        by = r.groupby("y")[k].sum()
        print(f"{k:<13}{r[k].sum():>9.0f}{r[r.y <= 2022][k].sum():>9.0f}{r[r.y > 2022][k].sum():>9.0f}"
              f"{(r[k] != 0).sum():>8}  " + " ".join(f"{v:>6.0f}" for v in by))


if __name__ == "__main__":
    main()
