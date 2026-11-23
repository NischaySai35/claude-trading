# REUSE-CHECKED: real-option check of research/positioning_options.py using the 26DEC monthly
# contracts (a year of Kite minute history). Reuses its signal and realopt_oi_study.load_chain.
"""Pro-positioning swing trades on REAL option prices (NIFTY 26DEC monthly, exp 2026-12-29).

For every signal day in Nov 2025 .. Nov 2026 (|z| >= 0.84, Pros extreme -> contrarian side):
enter d+1 09:20 the real 26DEC option in the trade direction (ATM, and ~3% OTM), hold up to 5
trading days, exits: hold_5d / trail (stop -25%, after +30% keep 50% of peak) / tp100_sl30.
The SAME trades are re-priced with the model (Black-76, 0.85 x live VIX, same strike and
expiry) so the model's bias on multi-day holds is measured directly.
"""
from __future__ import annotations

import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from fii_positioning import load  # noqa: E402
from realopt_oi_study import load_chain  # noqa: E402

EXP = date(2026, 12, 29)
MIN_PER_YEAR = 375 * 252


def rules(r: np.ndarray, dayn: np.ndarray) -> dict[str, float]:
    out = {"hold_5d": r[-1]}
    peak, tr = 0.0, r[-1]
    for x in r:
        peak = max(peak, x)
        if x <= -0.25 or (peak >= 0.30 and x <= peak * 0.5):
            tr = x
            break
    out["trail"] = tr
    tp = r[-1]
    for x in r:
        if x >= 1.0:
            tp = 1.0
            break
        if x <= -0.30:
            tp = -0.30
            break
    out["tp100_sl30"] = tp
    return out


def main() -> None:
    p = load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    ch = load_chain("26DEC")
    strikes = sorted({k for k, _ in ch})
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")["close"]
    vx = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    nf = nf[nf.index >= "2025-11-01"]
    vx = vx.reindex(nf.index).ffill().bfill()
    days = nf.index.normalize().unique()
    pos = {d: i for i, d in enumerate(days)}
    exp_ts = pd.Timestamp(EXP)
    rows = []
    for d in z.index[(z.index >= "2025-11-24") & (z.index <= "2026-11-13")]:
        if abs(z[d]) < 0.84 or d not in pos or pos[d] + 6 >= len(days):
            continue
        call = z[d] < 0
        typ = "CE" if call else "PE"
        d1, d5 = days[pos[d] + 1], days[pos[d] + 5]
        seg = nf[(nf.index >= d1 + pd.Timedelta(hours=9, minutes=20))
                 & (nf.index <= d5 + pd.Timedelta(hours=15, minutes=15))]
        seg = seg[(seg.index.hour * 60 + seg.index.minute) <= 15 * 60 + 15]
        if len(seg) < 100:
            continue
        f0 = seg.iloc[0]
        dayn = np.searchsorted(days, seg.index.normalize()) - pos[d1]
        for label, off in (("ATM", 0.0), ("OTM3%", 0.03)):
            target = f0 * (1 + off) if call else f0 * (1 - off)
            k = min(strikes, key=lambda x: abs(x - target))
            if (k, typ) not in ch:
                continue
            px = ch[(k, typ)]["close"].reindex(seg.index).ffill()
            if px.isna().iloc[0] or px.iloc[0] <= 0:
                continue
            r_real = (px / px.iloc[0] - 1).to_numpy()
            bdays = np.array([np.busday_count(x.date(), EXP) for x in seg.index.normalize()])
            t = ((15 * 60 + 30 - (seg.index.hour * 60 + seg.index.minute)).to_numpy() + 375 * bdays) / MIN_PER_YEAR
            mv = b76(seg.to_numpy(), np.full(len(seg), k), t, 0.85 * vx.reindex(seg.index).to_numpy() / 100, call)
            r_mod = mv / mv[0] - 1
            rr, rm = rules(r_real, dayn), rules(r_mod, dayn)
            rec = {"signal": d.date(), "side": typ, "z": round(float(z[d]), 2), "strike": label,
                   "real_prem": float(px.iloc[0]), "model_prem": float(mv[0])}
            for kname in rr:
                rec[f"real_{kname}"] = rr[kname] * px.iloc[0] * 65 - 92
                rec[f"model_{kname}"] = rm[kname] * mv[0] * 65 - 92
            rows.append(rec)
    df = pd.DataFrame(rows)
    df.to_csv("runs/today/pro_swing_realcheck.csv", index=False)
    for label, g in df.groupby("strike"):
        print(f"\n=== 26DEC {label}: {len(g)} signal trades, real premium {g.real_prem.mean():.0f} "
              f"vs model {g.model_prem.mean():.0f} ===")
        for kname in ("hold_5d", "trail", "tp100_sl30"):
            r, m = g[f"real_{kname}"], g[f"model_{kname}"]
            print(f"  {kname:<11} REAL total {r.sum():>9,.0f} win {(r > 0).mean():.0%} per trade {r.mean():>6,.0f}"
                  f" | MODEL total {m.sum():>9,.0f} per trade {m.mean():>6,.0f}")


if __name__ == "__main__":
    main()
