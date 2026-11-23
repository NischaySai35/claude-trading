# REUSE-CHECKED: swing option strategy on the Pro-positioning signal (research/fii_positioning.py).
# Reuses bigmove_study.b76 for pricing; no existing multi-day option swing simulator.
"""Swing option buying on the 'Pro traders are extreme' contrarian signal (NSE participant OI).

Signal (published after day d's close, no lookahead): z = (Pro net index futures - 60d mean) /
60d std. z <= -Z: Pros very short -> buy CE; z >= +Z: Pros very long -> buy PE. Optional
confirmation: FII net index options z agrees in direction.
Entry: day d+1 at 09:20 (minute close). Option: the ATM/OTM strike in the trade direction with
premium closest to PREM (fits Rs 10k: 1 lot = 65 qty), DTE_ENTRY trading days to expiry.
Pricing: Black-76, IV = 0.85 x live India VIX minute (calibrated on real closes), time decays
in trading minutes over the hold. One position at a time. Exits (max hold N days, exit at
15:15 of the last day): target / stop / trail variants. Rs 92 per round trip.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from fii_positioning import load  # noqa: E402

MIN_PER_YEAR = 375 * 252
RULES = {
    "tp30_sl20_5d": (0.30, -0.20, 5, None),
    "tp50_sl25_5d": (0.50, -0.25, 5, None),
    "tp30_sl20_3d": (0.30, -0.20, 3, None),
    "tp100_sl30_5d": (1.00, -0.30, 5, None),
    "trail_sl25_5d": (None, -0.25, 5, 0.5),  # after +30%, keep 50% of the peak gain
    "hold_5d": (None, None, 5, None),
}


def simulate(z_thr: float, prem: float, dte_entry: int, confirm: bool) -> pd.DataFrame:
    p = load()
    z = (p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std()
    zf = (p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")["close"]
    vx = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    vx = vx.reindex(nf.index).ffill().bfill()
    days = nf.index.normalize().unique()
    day_pos = {d: i for i, d in enumerate(days)}
    out = []
    busy_until = pd.Timestamp("1900-01-01")
    for d in z.dropna().index:
        if d not in day_pos or day_pos[d] + 6 >= len(days):
            continue
        call = z[d] <= -z_thr
        put = z[d] >= z_thr
        if not (call or put):
            continue
        if confirm and not ((call and zf.get(d, 0) > 0) or (put and zf.get(d, 0) < 0)):
            continue
        d1 = days[day_pos[d] + 1]
        if d1 <= busy_until:
            continue
        seg = nf[(nf.index >= d1 + pd.Timedelta(hours=9, minutes=20))
                 & (nf.index < days[day_pos[d] + 6] + pd.Timedelta(hours=15, minutes=16))]
        seg = seg[(seg.index.hour * 60 + seg.index.minute) <= 15 * 60 + 15]
        f = seg.to_numpy()
        iv = 0.85 * vx.reindex(seg.index).to_numpy() / 100
        dayn = np.searchsorted(days, seg.index.normalize())  - day_pos[d1]
        mins_left = (15 * 60 + 30 - (seg.index.hour * 60 + seg.index.minute)).to_numpy() \
            + 375 * (dte_entry - dayn)
        t = np.maximum(mins_left, 1) / MIN_PER_YEAR
        atm = round(f[0] / 50) * 50
        ks = np.arange(atm - 1500, atm + 1550, 50.0)
        p0 = b76(np.full_like(ks, f[0]), ks, np.full_like(ks, t[0]), np.full_like(ks, iv[0]), call)
        ok = ks >= f[0] - 25 if call else ks <= f[0] + 25
        k = ks[ok][np.argmin(np.abs(p0[ok] - prem))]
        val = b76(f, np.full_like(f, k), t, iv, call)
        r = val / val[0] - 1
        rec = {"signal_day": d.date(), "entry": seg.index[0], "side": "CE" if call else "PE",
               "z": round(float(z[d]), 2), "prem": round(float(val[0]), 1), "max": r.max()}
        exit_last = seg.index[0]
        for name, (tp, sl, nd, trail) in RULES.items():
            ret, ex_i = r[-1], len(r) - 1
            peak = 0.0
            for i, x in enumerate(r):
                if dayn[i] >= nd:
                    ret, ex_i = r[i - 1], i - 1
                    break
                peak = max(peak, x)
                if tp is not None and x >= tp:
                    ret, ex_i = tp, i
                    break
                if sl is not None and x <= sl:
                    ret, ex_i = sl, i
                    break
                if trail and peak >= 0.30 and x <= peak * trail:
                    ret, ex_i = x, i
                    break
            rec[name] = ret * val[0] * 65 - 92
            if name == "tp30_sl20_5d":
                exit_last = seg.index[ex_i]
        busy_until = exit_last.normalize()
        out.append(rec)
    return pd.DataFrame(out)


def report(df: pd.DataFrame, label: str) -> None:
    df["y"] = pd.to_datetime(df["signal_day"]).dt.year
    print(f"\n=== {label}: {len(df)} trades 2015-2026 ({len(df) / 11.9:.0f}/yr), avg premium "
          f"{df.prem.mean():.0f} | reached +30%: {(df['max'] >= 0.3).mean():.0%}, +50%: "
          f"{(df['max'] >= 0.5).mean():.0%}, +100%: {(df['max'] >= 1.0).mean():.0%} ===")
    for name in RULES:
        by = df.groupby("y")[name].sum()
        a, b = df[df.y <= 2020][name].sum(), df[df.y > 2020][name].sum()
        print(f"  {name:<14} total {df[name].sum():>9,.0f} | 15-20 {a:>8,.0f} | 21-26 {b:>8,.0f} | "
              f"win {(df[name] > 0).mean():.0%} | per trade {df[name].mean():>5,.0f} | "
              f"+years {(by > 0).sum()}/{len(by)}")


def main() -> None:
    for z_thr, confirm in ((0.84, False), (1.28, False), (0.84, True)):
        df = simulate(z_thr, 140.0, 10, confirm)
        report(df, f"|z| >= {z_thr}{' + FII options confirm' if confirm else ''}, ~140 premium, 10 DTE")
        df.to_csv(f"runs/today/pro_swing_z{z_thr}{'_c' if confirm else ''}.csv", index=False)


if __name__ == "__main__":
    main()
