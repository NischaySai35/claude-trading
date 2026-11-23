# REUSE-CHECKED: straddle follow-up to research/oracle_days.py (uses its out-of-sample
# probabilities); reuses bigmove_study.b76 and the minute lake.
"""The 09:45 model mostly predicts BIG days, not their direction. So on predicted-big days buy
BOTH the ATM CE and PE (a straddle) at 09:45: exit at +X% of the straddle, a -Y% stop, or 15:15.
'Bigness' = p_up + p_dn from the walk-forward model (out-of-sample 2018-2026)."""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402

from kitequant.options.realbt import DERIVED  # noqa: E402

MIN_PER_YEAR = 375 * 252


def main() -> None:
    w = pd.read_parquet(DERIVED / "oracle_days_oos.parquet")
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    paths = {}
    for d, g in nf[nf.index >= "2018-01-01"].groupby(nf[nf.index >= "2018-01-01"].index.normalize()):
        if d not in w.index:
            continue
        tm = (g.index.hour * 60 + g.index.minute).to_numpy()
        j = int(np.argmax(tm >= 585))
        last = int(np.where(tm <= 915)[0][-1])
        c = g["close"].to_numpy()
        v = vxs.reindex(g.index).ffill().bfill().to_numpy()
        t = np.maximum(((930 - tm[j:last + 1]) + 375 * int(w.loc[d, "dte"])) / MIN_PER_YEAR, 1e-7)
        iv = 0.85 * v[j:last + 1] / 100
        k = round(c[j] / 50) * 50
        s = c[j:last + 1]
        val = b76(s, np.full_like(s, k), t, iv, True) + b76(s, np.full_like(s, k), t, iv, False)
        paths[d] = val
    w = w.loc[list(paths)]
    w["big"] = w["p_up"] + w["p_dn"]
    w["half"] = np.where(w.index.year <= 2021, "18-21", "22-26")
    for tp, sl in ((0.20, -0.15), (0.30, -0.20), (0.50, -0.25)):
        rets = {}
        for d, val in paths.items():
            r = val / val[0] - 1
            a, b = np.where(r >= tp)[0], np.where(r <= sl)[0]
            ta, tb = (a[0] if len(a) else 10**6), (b[0] if len(b) else 10**6)
            rets[d] = tp if ta < tb else (sl if tb < ta else r[-1])
        w["ret"] = pd.Series(rets)
        w["rs"] = w["ret"] * pd.Series({d: v[0] for d, v in paths.items()}) * 65 - 2 * 92
        print(f"\nStraddle at 09:45, +{tp:.0%} / {sl:.0%} / 15:15. All days: hit {(w.ret >= tp).mean():.0%},"
              f" avg {w.ret.mean():+.1%}")
        for q in (0.0, 0.5, 0.7, 0.8, 0.9):
            sel = w[w.big >= w.big.quantile(q)]
            print(f"  top {1 - q:>4.0%} predicted-big days: n {len(sel):>4} | hit {(sel.ret >= tp).mean():>4.0%} |"
                  f" avg {sel.ret.mean():+.1%} | Rs/yr {sel.rs.sum() / 8.9:>8,.0f} | 18-21 {sel[sel.half == '18-21'].rs.sum():>8,.0f}"
                  f" 22-26 {sel[sel.half == '22-26'].rs.sum():>8,.0f}")


if __name__ == "__main__":
    main()
