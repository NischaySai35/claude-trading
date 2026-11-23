# REUSE-CHECKED: user's daily money rules on top of research/scalp_with_bias.py (Pro bias,
# model-priced 2015-2026). Reuses its biases(), b76 and the minute lake.
"""User rules (24 Nov), all as % of capital so they scale with the budget:
  - HARD daily loss cap 2.5% (Rs 250 on 10k): every trade's stop is sized to the REMAINING
    budget, so the day cannot go below the cap except by a 1-minute gap
  - daily aim >= 5% (Rs 500): once the day peaks above it, a floor locks max(4%, 60% of peak)
  - size up on strong Pro signals: 1 / 2 / 3 lots for |z| < 1.28 / < 1.65 / >= 1.65
Trades only on Pro-bias days, in the bias direction (docs/19). Entries: opening-range break,
then new day extremes after each exit, 09:30-14:00. Option: strike in the bias direction with
premium closest to PREM, ~4 trading days to expiry. Exit: stop (budget), trail (after +30%
keep 50% of the peak gain), floor breach, or 15:15. Costs: Rs 40 + 52 per lot per round trip.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from fii_positioning import load  # noqa: E402

MIN_PER_YEAR, DTE, LOT = 375 * 252, 4, 65


def bias_table() -> dict[pd.Timestamp, tuple[int, float]]:
    p = load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    zf = (p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std()
    nf_days = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet", columns=["date"])["date"]
    days = nf_days.dt.normalize().unique()
    pos = {d: i for i, d in enumerate(days)}
    out: dict[pd.Timestamp, tuple[int, float]] = {}
    for d in z.dropna().index:
        b = 1 if (z[d] <= -0.84 and zf[d] > 0) else (-1 if (z[d] >= 0.84 and zf[d] < 0) else 0)
        if b and d in pos:
            for k in range(1, 6):
                if pos[d] + k < len(days):
                    out[days[pos[d] + k]] = (b, abs(float(z[d])))
    return out


def run_day(g: pd.DataFrame, vx: np.ndarray, side: int, lots: int, cap: float, prem: float,
            max_trades: int) -> tuple[float, int]:
    loss_cap, aim = 0.025 * cap, 0.05 * cap
    c, hi, lo = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
    tm = (g.index.hour * 60 + g.index.minute).to_numpy()
    last = np.where(tm <= 15 * 60 + 15)[0][-1]
    rh, rl = hi[:15].max(), lo[:15].min()
    day, peak, n, j = 0.0, 0.0, 0, 15
    call = side > 0
    while j < last and n < max_trades and tm[j] <= 14 * 60:
        brk = c[j] > rh if call else c[j] < rl
        rh, rl = max(rh, hi[j]), min(rl, lo[j])
        if not brk or tm[j] < 9 * 60 + 30:
            j += 1
            continue
        floor = max(0.04 * cap, 0.6 * peak) if peak >= aim else -loss_cap
        cost = 40 + 52 * lots
        budget = day - floor - cost  # rupees this trade may lose on premium
        t = ((15 * 60 + 30 - tm[j:last + 1]) + 375 * DTE) / MIN_PER_YEAR
        iv = 0.85 * vx[j:last + 1] / 100
        atm = round(c[j] / 50) * 50
        ks = atm + (1 if call else -1) * np.arange(0, 1500, 50.0)
        p0 = b76(np.full_like(ks, c[j]), ks, np.full_like(ks, t[0]), np.full_like(ks, iv[0]), call)
        k = ks[np.argmin(np.abs(p0 - prem))]
        path = c[j:last + 1]
        val = b76(path, np.full_like(path, k), t, iv, call)
        q = lots * LOT
        stop_pct = budget / (val[0] * q)
        if stop_pct < 0.06:  # the stop would sit inside normal noise: no trade
            break
        r = val / val[0] - 1
        pk, e, ret = 0.0, len(r) - 1, r[-1]
        for i, x in enumerate(r):
            pk = max(pk, x)
            if x <= -stop_pct or (pk >= 0.30 and x <= 0.5 * pk):
                e, ret = i, x
                break
        pnl = ret * val[0] * q - cost
        day += pnl
        peak = max(peak, day)
        n += 1
        j += e + 1
        rh, rl = hi[:j].max(), lo[:j].min()
        if day <= -loss_cap:
            break
    return day, n


def evaluate(prem: float, sizing: bool, max_trades: int, cap: float = 10_000.0) -> dict[str, object]:
    bt = bias_table()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    rows = []
    for d, g in nf.groupby(nf.index.normalize()):
        if len(g) < 300:
            continue
        if d not in bt:
            rows.append({"d": d, "pnl": 0.0, "n": 0})
            continue
        side, strength = bt[d]
        lots = (1 if strength < 1.28 else 2 if strength < 1.65 else 3) if sizing else 1
        vx = vxs.reindex(g.index).ffill().bfill().to_numpy()
        pnl, n = run_day(g, vx, side, lots, cap, prem, max_trades)
        rows.append({"d": d, "pnl": pnl, "n": n})
    r = pd.DataFrame(rows)
    r["y"] = r["d"].dt.year
    t = r[r.n > 0]
    by = r.groupby("y")["pnl"].sum()
    return {
        "prem": prem, "sizing": "strength" if sizing else "1 lot", "max_tr": max_trades,
        "per_yr": round(r.pnl.sum() / 11.9), "15-20": round(r[r.y <= 2020].pnl.sum()),
        "21-26": round(r[r.y > 2020].pnl.sum()), "traded_days%": round(len(t) / len(r) * 100),
        ">=+500%": round((t.pnl >= 500).mean() * 100), ">=+3000%": round((t.pnl >= 3000).mean() * 100, 1),
        "green%": round((t.pnl > 0).mean() * 100), "loss>250%": round((t.pnl < -250).mean() * 100, 1),
        "worst": round(r.pnl.min()), "avg_day": round(t.pnl.mean()), "+yrs": int((by > 0).sum()),
    }


def main() -> None:
    out = []
    for prem in (20.0, 35.0, 50.0):
        for sizing in (False, True):
            for mt in (2, 4):
                out.append(evaluate(prem, sizing, mt))
                print(out[-1], flush=True)
    pd.set_option("display.width", 250)
    df = pd.DataFrame(out).sort_values("per_yr", ascending=False)
    print("\n" + df.to_string(index=False))
    df.to_csv("runs/today/daily_rules.csv", index=False)


if __name__ == "__main__":
    main()
