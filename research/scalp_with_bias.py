# REUSE-CHECKED: intraday scalping filtered by the daily Pro-positioning bias; reuses
# proswing.load_positions/signal logic (via fii_positioning.load), bigmove_study.b76 and
# realopt_orb_strategy.exit_path. No existing test combines a daily bias with intraday entries.
"""Daily scalping, but only in the direction the Pro-positioning signal says (2015-2026).

Bias for day D: the latest Pro signal (z <= -0.84 & FII options z > 0 -> UP; z >= 0.84 & FII z
< 0 -> DOWN) issued on any of the 5 trading days before D (published after the close, so no
lookahead). Intraday entries on day D (up to MAX_TRADES, after each exit):
  - first 1-min close beyond the 15-min opening range IN the bias direction, then re-entries
    on new day highs (UP) / lows (DOWN) after the previous trade closes, 09:30-14:00
Option: ATM, 4 trading days to expiry (weekly-like), Black-76 at 0.85 x live VIX.
Exits per trade: +30% target / -15% stop / 15:15. Rs 92 per trade. 1 lot.
Compared with the same engine on (a) days with no bias trading both breakout sides, and (b)
bias days but trading AGAINST the bias. Capital view: % of Rs 10k per day.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from fii_positioning import load  # noqa: E402

MIN_PER_YEAR = 375 * 252
MAX_TRADES, DTE = 3, 4


def biases() -> pd.Series:
    p = load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    zf = (p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std()
    s = pd.Series(0, index=z.index)
    s[(z <= -0.84) & (zf > 0)] = 1
    s[(z >= 0.84) & (zf < 0)] = -1
    return s


def day_trades(g: pd.DataFrame, vx: np.ndarray, side: int | None) -> list[float]:
    """side: +1 calls only, -1 puts only, None = whichever side breaks out first."""
    c, hi, lo = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
    tm = (g.index.hour * 60 + g.index.minute).to_numpy()
    oh, ol = hi[:15].max(), lo[:15].min()
    last = np.where(tm <= 15 * 60 + 15)[0][-1]
    out, j, run_hi, run_lo = [], 15, oh, ol
    while j < last and len(out) < MAX_TRADES:
        if tm[j] > 14 * 60:
            break
        up, dn = c[j] > run_hi, c[j] < run_lo
        run_hi, run_lo = max(run_hi, hi[j]), min(run_lo, lo[j])
        call = None
        if up and side in (1, None) and tm[j] >= 9 * 60 + 30:
            call = True
        elif dn and side in (-1, None) and tm[j] >= 9 * 60 + 30:
            call = False
        if call is None:
            j += 1
            continue
        k = round(c[j] / 50) * 50
        path = c[j:last + 1]
        t = ((15 * 60 + 30 - tm[j:last + 1]) + 375 * DTE) / MIN_PER_YEAR
        val = b76(path, np.full_like(path, k), t, 0.85 * vx[j:last + 1] / 100, call)
        r = val / val[0] - 1
        hit = np.where((r >= 0.30) | (r <= -0.15))[0]
        e = hit[0] if len(hit) else len(r) - 1
        ret = 0.30 if r[e] >= 0.30 else (-0.15 if r[e] <= -0.15 else r[e])
        out.append(ret * val[0] * 65 - 92)
        j += e + 1
        run_hi, run_lo = hi[:j].max(), lo[:j].min()
    return out


def main() -> None:
    b = biases()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    days = nf.index.normalize().unique()
    bias_for = {}
    sig_days = [d for d in b.index if b[d] != 0]
    pos = {d: i for i, d in enumerate(days)}
    for d in sig_days:
        if d in pos:
            for k in range(1, 6):
                if pos[d] + k < len(days):
                    bias_for[days[pos[d] + k]] = int(b[d])  # later signals overwrite
    res = []
    for d, g in nf.groupby(nf.index.normalize()):
        if len(g) < 300:
            continue
        vx = vxs.reindex(g.index).ffill().bfill().to_numpy()
        bias = bias_for.get(d, 0)
        if bias:
            w = day_trades(g, vx, bias)
            a = day_trades(g, vx, -bias)
            res.append({"d": d, "kind": "WITH bias", "pnl": sum(w), "n": len(w)})
            res.append({"d": d, "kind": "AGAINST bias", "pnl": sum(a), "n": len(a)})
        else:
            x = day_trades(g, vx, None)
            res.append({"d": d, "kind": "no bias (either side)", "pnl": sum(x), "n": len(x)})
    r = pd.DataFrame(res)
    r["y"] = r["d"].dt.year
    for kind, g in r.groupby("kind"):
        by = g.groupby("y")["pnl"].sum()
        traded = g[g.n > 0]
        print(f"\n=== {kind}: {len(g)} days, {g.n.sum()} trades ===")
        print(f"  total Rs {g.pnl.sum():>10,.0f} | per year {g.pnl.sum() / 11.9:>8,.0f} | "
              f"per traded day {traded.pnl.mean():>6,.0f} = {traded.pnl.mean() / 100:.1f}% of 10k")
        print(f"  green days {(traded.pnl > 0).mean():.0%} | days >= +30% of 10k (Rs 3,000): "
              f"{(traded.pnl >= 3000).mean():.0%} | worst day {g.pnl.min():,.0f} | "
              f"+years {(by > 0).sum()}/{len(by)}")
        print("  by year:", by.round().astype(int).to_dict())
    r.to_csv("runs/today/scalp_with_bias.csv", index=False)


if __name__ == "__main__":
    main()
