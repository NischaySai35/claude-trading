# REUSE-CHECKED: one-trade-a-day ORB strategy on REAL option minutes; reuses
# realopt_oi_study.load_chain/EXP. Not a duplicate of fastopt (that trades live, model-free).
"""ORB breakout, one trade per day, REAL option minute prices (Aug-Nov 2026).

Each day: opening range = first 15 min. The first 1-min close beyond it (09:30-13:30) buys the
ATM option in the breakout direction (CE up, PE down) of a chosen expiry. Optional filter:
chain writers (ATM+-2 PE minus CE OI change over 30 min) must support the side. Exits tested:
  fixed  : +30% target / -15% stop / 15:15 time exit
  wide   : +50% target / -20% stop / 15:15
  trail  : stop -20%; once +30%, trail at 50% of peak gain; 15:15
  runner : stop -20%; book half at +30%, trail the rest at 50% of peak gain; 15:15
Costs Rs 92 per round trip (runner: +Rs 40 for the extra exit order), 1 lot (65).
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from realopt_oi_study import EXP, load_chain  # noqa: E402

LOT = 65


def exit_path(r: np.ndarray, rule: str) -> tuple[float, str]:
    peak = 0.0
    half_booked = False
    for x in r:
        peak = max(peak, x)
        if rule == "fixed":
            if x >= 0.30:
                return 0.30, "TP"
            if x <= -0.15:
                return -0.15, "SL"
        elif rule == "wide":
            if x >= 0.50:
                return 0.50, "TP"
            if x <= -0.20:
                return -0.20, "SL"
        else:
            if not half_booked and x <= -0.20:
                return -0.20, "SL"
            if rule == "runner" and not half_booked and x >= 0.30:
                half_booked = True
            if peak >= 0.30 and x <= peak * 0.5:
                if rule == "runner":
                    return 0.5 * 0.30 + 0.5 * x, "TRAIL"
                return x, "TRAIL"
    last = r[-1]
    if rule == "runner" and half_booked:
        return 0.5 * 0.30 + 0.5 * last, "TIME"
    return last, "TIME"


def run(tag: str, use_writing: bool) -> pd.DataFrame:
    exp = EXP[tag]
    ch = load_chain(tag)
    strikes = sorted({k for k, _ in ch})
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet")
    first = min(d.index.min() for d in ch.values())
    nf = nf[nf["date"] >= first].set_index("date")
    rows = []
    for d, g in nf.groupby(nf.index.normalize()):
        if d.date() >= exp or len(g) < 300:
            continue
        oh, ol = g["high"].iloc[:15].max(), g["low"].iloc[:15].min()
        c = g["close"]
        for j in range(15, len(g)):
            ts = g.index[j]
            if ts.hour * 60 + ts.minute > 13 * 60 + 30:
                break
            side = "CE" if c.iloc[j] > oh else ("PE" if c.iloc[j] < ol else None)
            if side is None:
                continue
            k = min(strikes, key=lambda x: abs(x - c.iloc[j]))
            if (k, side) not in ch:
                break
            if use_writing and j >= 30:
                ki = strikes.index(k)
                near = strikes[max(0, ki - 2):ki + 3]
                t0 = g.index[j - 30]

                def oi_at(x: float, t: str, when: pd.Timestamp) -> float:
                    s = ch.get((x, t))
                    if s is None:
                        return 0.0
                    v = s["oi"].loc[:when]
                    return float(v.iloc[-1]) if len(v) else 0.0

                w = sum(oi_at(x, "PE", ts) - oi_at(x, "PE", t0) - oi_at(x, "CE", ts) + oi_at(x, "CE", t0)
                        for x in near)
                if (w < 0 and side == "CE") or (w > 0 and side == "PE"):
                    rows.append({"d": d.date(), "skip": "writers against"})
                    break
            px = ch[(k, side)]["close"].loc[ts:g.index[-1]]
            px = px[px.index.time <= pd.Timestamp("15:15").time()]
            if len(px) < 5 or px.iloc[0] <= 0:
                break
            r = (px / px.iloc[0] - 1).to_numpy()
            rec = {"d": d.date(), "t": ts.time(), "side": side, "k": k, "prem": px.iloc[0],
                   "dte": int(np.busday_count(d.date(), exp)), "max": r.max(), "min": r.min()}
            for rule in ("fixed", "wide", "trail", "runner"):
                ret, why = exit_path(r, rule)
                cost = 92 + (40 if rule == "runner" and why in ("TRAIL", "TIME") and r.max() >= 0.3 else 0)
                rec[rule] = ret * px.iloc[0] * LOT - cost
                rec[f"{rule}_pct"] = ret
            rows.append(rec)
            break
    return pd.DataFrame(rows)


def main() -> None:
    for tag in ("26NOV", "26D01"):
        for wf in (False, True):
            df = run(tag, wf)
            t = df[df.get("side").notna()] if "side" in df else df
            skipped = int(df["skip"].notna().sum()) if "skip" in df else 0
            print(f"\n=== {tag} (exp {EXP[tag]}) | writers filter {wf} | trades {len(t)} "
                  f"| skipped {skipped} ===")
            if t.empty:
                continue
            print(f"avg premium {t.prem.mean():.0f} pts | hit +30% at some point: {(t['max'] >= 0.3).mean():.0%}"
                  f" | hit +50%: {(t['max'] >= 0.5).mean():.0%} | hit +100%: {(t['max'] >= 1.0).mean():.0%}")
            for rule in ("fixed", "wide", "trail", "runner"):
                x = t[rule]
                print(f"  {rule:<7} total Rs {x.sum():>9,.0f} | per trade {x.mean():>7,.0f} | "
                      f"win days {(x > 0).mean():.0%} | best {x.max():>7,.0f} | worst {x.min():>7,.0f}")
            t.to_csv(f"runs/today/orb_{tag}_{'w' if wf else 'nw'}.csv", index=False)


if __name__ == "__main__":
    main()
