# REUSE-CHECKED: 11-year model-priced replay of research/realopt_orb_strategy.py; reuses its
# exit_path and the vectorised Black-76 from bigmove_study.
"""Is the ORB-breakout option edge persistent, or just Aug-Nov 2026?

Same rules as realopt_orb_strategy.py (first 1-min close beyond the 15-min opening range,
09:30-13:30, buy the option in the breakout direction, exits fixed/wide/trail/runner, Rs 92).
Option priced by Black-76 at IV = 0.85 x VIX at entry (calibrated on real closes), held
constant for the day, with a constant `dte` (trading days) so the vehicle matches a monthly
(~15 DTE) or a near weekly (~4 DTE). Strike: ATM, or the strike in the breakout direction
whose premium is closest to `target_prem` (affordable on Rs 10k).
Check 1: on Aug-Nov 2026 the model must roughly reproduce the REAL-option result.
Check 2: every year 2015-2026.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from realopt_orb_strategy import exit_path  # noqa: E402

MIN_PER_YEAR = 375 * 252
LIVE_IV = '--live-iv' in sys.argv  # IV follows intraday VIX instead of fixed


def run(dte: int, target_prem: float | None) -> pd.DataFrame:
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet")
    vx = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    nf = nf.set_index("date")
    rows = []
    for d, g in nf.groupby(nf.index.normalize()):
        if len(g) < 300:
            continue
        oh, ol = g["high"].iloc[:15].max(), g["low"].iloc[:15].min()
        c = g["close"].to_numpy()
        tm = g.index.hour * 60 + g.index.minute
        hit = np.where(((c > oh) | (c < ol)) & (tm >= 9 * 60 + 30) & (tm <= 13 * 60 + 30))[0]
        if not len(hit):
            continue
        j = hit[0]
        call = c[j] > oh
        v = vx.asof(g.index[j])
        if not (v > 0):
            continue
        iv = 0.85 * v / 100
        end = np.where(tm <= 15 * 60 + 15)[0][-1]
        path = c[j:end + 1]
        t = ((15 * 60 + 30 - tm[j:end + 1]) + 375 * dte) / MIN_PER_YEAR
        if target_prem is None:
            k = round(c[j] / 50) * 50
        else:
            ks = np.arange(round(c[j] / 50) * 50 - 1500, round(c[j] / 50) * 50 + 1550, 50.0)
            p0 = b76(np.full_like(ks, c[j]), ks, np.full_like(ks, t[0]), np.full_like(ks, iv), call)
            # only at-the-money or out-of-the-money strikes in the breakout direction
            ok = ks >= c[j] - 25 if call else ks <= c[j] + 25
            k = ks[ok][np.argmin(np.abs(p0[ok] - target_prem))]
        if LIVE_IV:
            ivp = 0.85 * vx.reindex(g.index[j:end + 1]).ffill().bfill().to_numpy() / 100
        else:
            ivp = np.full_like(path, iv)
        val = b76(path, np.full_like(path, k), t, ivp, call)
        r = val / val[0] - 1
        rec = {"d": d.date(), "y": d.year, "prem": val[0], "max": r.max()}
        for rule in ("fixed", "wide", "trail", "runner"):
            ret, why = exit_path(r, rule)
            rec[rule] = ret * val[0] * 65 - 92
        rows.append(rec)
    return pd.DataFrame(rows)


def main() -> None:
    for dte, tp, label in ((15, None, "monthly-like ATM (15 DTE)"),
                           (4, None, "weekly-like ATM (4 DTE)"),
                           (15, 140.0, "15 DTE, premium ~140 (fits Rs 10k)"),
                           (4, 140.0, "4 DTE, premium ~140 (fits Rs 10k)")):
        df = run(dte, tp)
        chk = df[(df.d >= pd.Timestamp("2026-08-26").date()) & (df.d < pd.Timestamp("2026-11-23").date())]
        print(f"\n=== {label} | {len(df)} days 2015-2026 | avg premium {df.prem.mean():.0f} ===")
        print(f"check Aug-Nov 2026 (real ATM monthly fixed = +40,408 / 54 days): model fixed "
              f"{chk.fixed.sum():,.0f} / {len(chk)} days")
        by = df.groupby("y")[["fixed", "wide", "trail", "runner"]].sum().round(0)
        by["days"] = df.groupby("y").size()
        by["fixed_win%"] = (df.groupby("y")["fixed"].apply(lambda s: (s > 0).mean()) * 100).round()
        print(by.to_string())
        print("TOTAL", by[["fixed", "wide", "trail", "runner"]].sum().to_dict(),
              "| positive years (fixed):", int((by.fixed > 0).sum()), "of", len(by))


if __name__ == "__main__":
    main()
