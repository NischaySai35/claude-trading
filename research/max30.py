# REUSE-CHECKED: all-in "30% a day" experiment; reuses daily_rules.bias_table and b76.
"""MAX-30: the user's 'at any cost' brain. Every Pro-bias day (only then: the best direction
edge we have), at the first opening-range break in the bias direction, put the WHOLE account into
the bias-direction option (ATM or the cheaper strike that buys the most lots), ~DTE days to
expiry. Exit when the day is +30% of the account, else hold to 15:15. No stop. Compounding.
A fresh Rs 10k account starts on the 1st trading day of every month 2015-2026; it 'blows up'
when equity < Rs 2,000 (cannot buy even one cheap lot sensibly). Model-priced (0.85 x live VIX).
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from daily_rules import bias_table  # noqa: E402

MIN_PER_YEAR, LOT = 375 * 252, 65


def day_return(g: pd.DataFrame, vx: np.ndarray, call: bool, dte: int, prem: float | None) -> float | None:
    """Return of the all-in option position for the day (fraction of the money put in)."""
    c, hi, lo = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
    tm = (g.index.hour * 60 + g.index.minute).to_numpy()
    last = np.where(tm <= 915)[0][-1]
    oh, ol = hi[:15].max(), lo[:15].min()
    hit = np.where(((c > oh) if call else (c < ol)) & (tm >= 570) & (tm <= 840))[0]
    if not len(hit):
        return None
    j = hit[0]
    t = np.maximum(((930 - tm[j:last + 1]) + 375 * dte) / MIN_PER_YEAR, 1e-7)
    iv = 0.85 * vx[j:last + 1] / 100
    atm = round(c[j] / 50) * 50
    if prem is None:
        k = atm
    else:
        ks = atm + (1 if call else -1) * np.arange(0, 3000, 50.0)
        p0 = b76(np.full_like(ks, c[j]), ks, np.full_like(ks, t[0]), np.full_like(ks, iv[0]), call)
        k = float(ks[np.argmin(np.abs(p0 - prem))])
    val = np.maximum(b76(c[j:last + 1], np.full(last + 1 - j, k), t, iv, call), 0.05)
    r = val / val[0] - 1
    tgt = np.where(r >= 0.316)[0]  # +31.6% on the option ~ +30% of the account after costs
    return float(r[tgt[0]]) if len(tgt) else float(r[-1])


def main() -> None:
    bt = bias_table()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    for dte, prem, label in ((0, None, "0-DTE ATM"), (4, None, "4-DTE ATM"), (0, 15.0, "0-DTE cheap (~15)")):
        rets = {}
        for d, g in nf.groupby(nf.index.normalize()):
            if len(g) < 300 or d not in bt:
                continue
            vx = vxs.reindex(g.index).ffill().bfill().to_numpy()
            r = day_return(g, vx, bt[d][0] > 0, dte, prem)
            if r is not None:
                rets[d] = r
        s = pd.Series(rets).sort_index()
        days = nf.index.normalize().unique()
        starts = pd.Series(days).groupby([days.year, days.month]).first().to_numpy()
        res = []
        for st in starts:
            eq, peak, out, hit30, n = 10_000.0, 10_000.0, None, 0, 0
            for d, r in s[s.index >= st].items():
                stake = eq * 0.95
                pnl = stake * r - 92
                eq += pnl
                n += 1
                hit30 += pnl >= 0.3 * (eq - pnl)
                peak = max(peak, eq)
                if eq < 2_000:
                    out = (d - st).days
                    break
                if n >= 250:
                    break
            res.append({"start": st, "blown_after_days": out, "end_eq": eq, "peak": peak,
                        "trades": n, "days_30pct": hit30})
        r = pd.DataFrame(res)
        blown = r["blown_after_days"].notna()
        print(f"\n=== MAX-30, {label}: {len(s)} trade days in 2015-2026, "
              f"{(s >= 0.316).mean():.0%} of them hit +30% ===")
        print(f"  accounts started: {len(r)} | BLOWN UP (< Rs 2k): {blown.mean():.0%}"
              f" | median days to blow-up {r.loc[blown, 'blown_after_days'].median():.0f} calendar days")
        print(f"  survivors after up to 250 trades: median equity Rs {r.loc[~blown, 'end_eq'].median():,.0f}"
              f" | best Rs {r['end_eq'].max():,.0f}")
        print(f"  share of accounts that ever reached Rs 50k: {(r['peak'] >= 50_000).mean():.0%}"
              f" | Rs 1L: {(r['peak'] >= 100_000).mean():.0%}")
        print(f"  average daily result of one all-in trade: {s.mean():+.1%} (median {s.median():+.1%})")


if __name__ == "__main__":
    main()
