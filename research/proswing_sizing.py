# REUSE-CHECKED: sizing/threshold grid over research/positioning_options.simulate.
"""Make the Pro-positioning swing survivable on Rs 10k: premium size x signal strictness x exit.

One position at a time (5-day window). Keep setups whose max drawdown on 1 lot stays above
-Rs 8,000 and report yearly stability (2015-2020 vs 2021-2026).
"""
from __future__ import annotations

import sys

import pandas as pd

sys.path.insert(0, "research")
import positioning_options as po  # noqa: E402


def one_at_a_time(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values("entry")
    keep, end = [], pd.Timestamp("1900-01-01")
    for _, r in df.iterrows():
        if r.entry > end:
            keep.append(r)
            end = r.entry + pd.tseries.offsets.BDay(5)
    return pd.DataFrame(keep)


def main() -> None:
    rows = []
    for prem in (40.0, 60.0, 90.0, 140.0):
        for z, conf in ((0.84, True), (1.28, True), (1.28, False), (1.65, False)):
            df = one_at_a_time(po.simulate(z, prem, 10, conf))
            df["y"] = pd.to_datetime(df["entry"]).dt.year
            for rule in po.RULES:
                x = df[rule]
                eq = x.cumsum()
                by = df.groupby("y")[rule].sum()
                rows.append({
                    "prem": prem, "z": z, "fii_confirm": conf, "rule": rule, "trades/yr": len(df) / 11.9,
                    "per_yr": x.sum() / 11.9, "a_15_20": df[df.y <= 2020][rule].sum(),
                    "b_21_26": df[df.y > 2020][rule].sum(), "win%": (x > 0).mean() * 100,
                    "avg_win_pct": (x[x > 0] / (df.prem[x > 0] * 65)).mean() * 100,
                    "maxDD": (eq - eq.cummax()).min(), "pos_yrs": int((by > 0).sum()),
                    "worst_yr": by.min(),
                })
            print(f"done prem {prem} z {z} confirm {conf}", flush=True)
    r = pd.DataFrame(rows)
    r.to_csv("runs/today/proswing_sizing.csv", index=False)
    ok = r[(r.maxDD > -8000) & (r.a_15_20 > 0) & (r.b_21_26 > 0)].sort_values("per_yr", ascending=False)
    pd.set_option("display.width", 220)
    print(f"\nSURVIVABLE on Rs 10k (maxDD > -8k) and positive in both halves: {len(ok)} of {len(r)}")
    print(ok.round(1).to_string(index=False))
    print("\nTop 10 by per-year profit regardless of drawdown:")
    print(r[(r.a_15_20 > 0) & (r.b_21_26 > 0)].sort_values("per_yr", ascending=False).head(10).round(1).to_string(index=False))


if __name__ == "__main__":
    main()
