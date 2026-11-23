# REUSE-CHECKED: "premium = risk" variants of research/daily_rules.py (intraday) and
# research/positioning_options.py (5-day swing); reuses their bias/signal code and b76.
"""Fit the user's hard daily loss cap (2.5% of capital) WITHOUT a stop: buy an option so cheap
that the whole premium + costs <= the cap. Noise cannot stop it out; the most a day (or a whole
5-day swing) can lose is the cap. Costs for cheap options: Rs 40 brokerage + ~Rs 5.
(A) intraday on Pro-bias days: first opening-range break in the bias direction, option with
    premium closest to P (DTE 1 or 4), exit: after the option doubles keep 60% of the peak
    value, else hold to 15:15.
(B) Pro swing (signal + FII confirm): option with premium closest to P, 10 DTE, hold 5 days;
    exit early if it reaches 10x / keep 60% of the peak after 3x.
Model: Black-76 at 0.85 x live VIX. Far-OTM calls are slightly OVER-priced by a flat IV (NIFTY
call skew is negative) -> conservative; far-OTM puts are UNDER-priced (put skew) -> optimistic.
Results are split by side for that reason.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from daily_rules import bias_table  # noqa: E402
from fii_positioning import load  # noqa: E402

MIN_PER_YEAR, LOT, COST = 375 * 252, 65, 45.0


def pick(f: float, t: float, iv: float, call: bool, prem: float) -> float:
    atm = round(f / 50) * 50
    ks = atm + (1 if call else -1) * np.arange(0, 4000, 50.0)
    p = b76(np.full_like(ks, f), ks, np.full_like(ks, t), np.full_like(ks, iv), call)
    return float(ks[np.argmin(np.abs(p - prem))])


def intraday(prem: float, dte: int) -> pd.DataFrame:
    bt = bias_table()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    rows = []
    for d, g in nf.groupby(nf.index.normalize()):
        if len(g) < 300 or d not in bt:
            continue
        side, strength = bt[d]
        call = side > 0
        c, hi, lo = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
        tm = (g.index.hour * 60 + g.index.minute).to_numpy()
        last = np.where(tm <= 15 * 60 + 15)[0][-1]
        oh, ol = hi[:15].max(), lo[:15].min()
        hit = np.where(((c > oh) if call else (c < ol)) & (tm >= 570) & (tm <= 840))[0]
        if not len(hit):
            continue
        j = hit[0]
        vx = vxs.reindex(g.index).ffill().bfill().to_numpy()
        t = ((930 - tm[j:last + 1]) + 375 * dte) / MIN_PER_YEAR
        iv = 0.85 * vx[j:last + 1] / 100
        k = pick(c[j], t[0], iv[0], call, prem)
        val = np.maximum(b76(c[j:last + 1], np.full(last + 1 - j, k), np.maximum(t, 1e-7), iv, call), 0.05)
        pk, ex = val[0], val[-1]
        for v in val:
            pk = max(pk, v)
            if pk >= 2 * val[0] and v <= 0.6 * pk:
                ex = v
                break
        rows.append({"d": d, "side": "CE" if call else "PE", "strength": strength, "p0": val[0],
                     "mult": pk / val[0], "pnl": (ex - val[0]) * LOT - COST})
    return pd.DataFrame(rows)


def swing(prem: float) -> pd.DataFrame:
    p = load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    zf = (p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")["close"]
    vx = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    vx = vx.reindex(nf.index).ffill().bfill()
    days = nf.index.normalize().unique()
    pos = {d: i for i, d in enumerate(days)}
    rows, busy = [], pd.Timestamp("1900-01-01")
    for d in z.dropna().index:
        call = z[d] <= -0.84 and zf[d] > 0
        put = z[d] >= 0.84 and zf[d] < 0
        if not (call or put) or d not in pos or pos[d] + 6 >= len(days):
            continue
        d1 = days[pos[d] + 1]
        if d1 <= busy:
            continue
        seg = nf[(nf.index >= d1 + pd.Timedelta(hours=9, minutes=20))
                 & (nf.index <= days[pos[d] + 5] + pd.Timedelta(hours=15, minutes=15))]
        seg = seg[(seg.index.hour * 60 + seg.index.minute) <= 915]
        f = seg.to_numpy()
        dayn = np.searchsorted(days, seg.index.normalize()) - pos[d1]
        t = np.maximum((930 - (seg.index.hour * 60 + seg.index.minute)).to_numpy() + 375 * (10 - dayn), 1) / MIN_PER_YEAR
        iv = 0.85 * vx.reindex(seg.index).to_numpy() / 100
        k = pick(f[0], t[0], iv[0], call, prem)
        val = np.maximum(b76(f, np.full_like(f, k), t, iv, call), 0.05)
        pk, ex = val[0], val[-1]
        for v in val:
            pk = max(pk, v)
            if v >= 10 * val[0]:
                ex = v
                break
            if pk >= 3 * val[0] and v <= 0.6 * pk:
                ex = v
                break
        rows.append({"d": d, "side": "CE" if call else "PE", "strength": abs(float(z[d])),
                     "p0": val[0], "mult": pk / val[0], "pnl": (ex - val[0]) * LOT - COST})
        busy = days[pos[d] + 5]
    return pd.DataFrame(rows)


def show(name: str, df: pd.DataFrame, years: float = 11.9) -> None:
    if df.empty:
        print(name, "no trades")
        return
    y = pd.to_datetime(df["d"]).dt.year
    by = df.groupby(y)["pnl"].sum()
    print(f"{name:<34} trades {len(df):>4} ({len(df) / years:>4.0f}/yr) | /yr {df.pnl.sum() / years:>7,.0f} | "
          f"15-20 {df[y <= 2020].pnl.sum():>8,.0f} 21-26 {df[y > 2020].pnl.sum():>8,.0f} | win "
          f"{(df.pnl > 0).mean():.0%} | >=+500 {(df.pnl >= 500).mean():.0%} | >=+3000 "
          f"{(df.pnl >= 3000).mean():.1%} | best {df.pnl.max():>7,.0f} | worst {df.pnl.min():>5,.0f} | "
          f"+yrs {(by > 0).sum()}/12")
    for s, g in df.groupby("side"):
        print(f"{'':<36}{s}: {len(g)} trades, total {g.pnl.sum():>9,.0f}, win {(g.pnl > 0).mean():.0%}")


def main() -> None:
    for prem in (3.0, 6.0):
        for dte in (1, 4):
            show(f"(A) intraday prem {prem} dte {dte}", intraday(prem, dte))
    for prem in (3.0, 6.0, 12.0):
        show(f"(B) swing 5d prem {prem}", swing(prem))


if __name__ == "__main__":
    main()
