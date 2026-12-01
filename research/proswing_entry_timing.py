# REUSE-CHECKED: entry-time variant of research/positioning_options.simulate (25 Nov lesson).
"""Does entering the Pro swing LATE hurt, and does a 'don't chase' guard fix it?

25 Nov 2026: the signal said enter at 09:20; we entered at 11:25 after NIFTY had already rallied
~300 pts toward the signal, then it reversed. For every historical signal (z 0.84 + FII confirm,
premium ~60, hold 5 days, no stop) compare entry at 09:20 / 10:30 / 11:30 / 12:30, and a guard:
skip the late entry if NIFTY already moved more than G x (day's expected 1-sd move) in the
signal direction since 09:20.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
import positioning_options as po  # noqa: E402

PREM, HOLD, DTE = 60.0, 5, 10


def run(entry_hm: tuple[int, int], guard: float | None) -> pd.DataFrame:
    p = po.load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    zf = (p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")["close"]
    vx = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    vx = vx.reindex(nf.index).ffill().bfill()
    days = nf.index.normalize().unique()
    pos = {d: i for i, d in enumerate(days)}
    out, busy = [], pd.Timestamp("1900-01-01")
    for d in z.dropna().index:
        if d not in pos or pos[d] + HOLD + 1 >= len(days):
            continue
        call, put = z[d] <= -0.84, z[d] >= 0.84
        if not (call or put) or not ((call and zf.get(d, 0) > 0) or (put and zf.get(d, 0) < 0)):
            continue
        d1 = days[pos[d] + 1]
        if d1 <= busy:
            continue
        t920 = d1 + pd.Timedelta(hours=9, minutes=20)
        te = d1 + pd.Timedelta(hours=entry_hm[0], minutes=entry_hm[1])
        end = days[pos[d] + HOLD + 1] + pd.Timedelta(hours=15, minutes=16)
        seg = nf[(nf.index >= te) & (nf.index < end)]
        seg = seg[(seg.index.hour * 60 + seg.index.minute) <= 15 * 60 + 15]
        p920 = nf[nf.index >= t920]
        if len(seg) < 10 or p920.empty:
            continue
        sgn = 1 if call else -1
        f = seg.to_numpy()
        iv = 0.85 * vx.reindex(seg.index).to_numpy() / 100
        move = sgn * (f[0] - p920.iloc[0])
        sd_day = p920.iloc[0] * iv[0] / np.sqrt(252)
        chased = move / sd_day
        if guard is not None and chased > guard:
            continue  # skip: the move already happened
        busy = d1
        dayn = np.searchsorted(days, seg.index.normalize()) - pos[d1]
        mins_left = (15 * 60 + 30 - (seg.index.hour * 60 + seg.index.minute)).to_numpy() + 375 * (DTE - dayn)
        t = np.maximum(mins_left, 1) / po.MIN_PER_YEAR
        atm = round(f[0] / 50) * 50
        ks = np.arange(atm - 1500, atm + 1550, 50.0)
        p0 = po.b76(np.full_like(ks, f[0]), ks, np.full_like(ks, t[0]), np.full_like(ks, iv[0]), call)
        ok = ks >= f[0] - 25 if call else ks <= f[0] + 25
        k = ks[ok][np.argmin(np.abs(p0[ok] - PREM))]
        val = po.b76(f, np.full_like(f, k), t, iv, call)
        held = val[dayn < HOLD]
        pnl = (held[-1] - val[0]) * 65 - 92
        out.append({"day": d1.date(), "chased_sd": round(chased, 2), "pnl": pnl})
    return pd.DataFrame(out)


def main() -> None:
    rows = []
    for hm in ((9, 20), (10, 30), (11, 30), (12, 30)):
        for g in (None, 0.5, 0.3):
            if hm == (9, 20) and g is not None:
                continue
            df = run(hm, g)
            df["y"] = pd.to_datetime(df["day"]).dt.year
            rows.append({
                "entry": f"{hm[0]:02d}:{hm[1]:02d}", "guard_sd": g, "trades": len(df),
                "win%": round((df.pnl > 0).mean() * 100, 1), "total": round(df.pnl.sum()),
                "per_trade": round(df.pnl.mean()), "a_15_20": round(df[df.y <= 2020].pnl.sum()),
                "b_21_26": round(df[df.y > 2020].pnl.sum()),
                "chased>0.5sd": int((df.chased_sd > 0.5).sum()),
            })
            print(rows[-1], flush=True)
    r = pd.DataFrame(rows)
    r.to_csv("runs/today/proswing_entry_timing.csv", index=False)
    print(r.to_string(index=False))


if __name__ == "__main__":
    main()
