# REUSE-CHECKED: real-option-minute study; reads data/lake/kite/options (kq download
# kite-options). No existing study combines real option minutes with intraday OI flow.
"""REAL option prices + OI: does order flow in the option chain predict +30% before -15%?

Contracts with Kite minute history (still live when downloaded): NIFTY 26NOV monthly (exp
2026-11-23, 61 days), 26D01 weekly (exp 12-01, 24 days), 26D08 (exp 12-08, 14 days).
Every 5 minutes 09:20-14:30, for each expiry: the ATM CE and PE, real minute closes, 60-min
horizon, +30% target / -15% stop, Rs 92 friction. Features:
  - setup filters from docs/18 (first 40 min, wide day, ORB direction, 15-min momentum)
  - own-option build-up over 30 min: long build-up (price up, OI up), short covering
    (price up, OI down), short build-up (price down, OI up), long unwinding
  - chain writing: OI change of PEs minus CEs at ATM+-2 strikes over 30 min (put writing =
    support = bullish), sign-flipped for PE so '+' favours the option
  - option volume surge: last 15 min vs the day's average
"""
from __future__ import annotations

import glob
import re
from datetime import date

import numpy as np
import pandas as pd

EXP = {"26NOV": date(2026, 11, 23), "26D01": date(2026, 12, 1), "26D08": date(2026, 12, 8)}
TP, SL, H = 0.30, -0.15, 60


def load_chain(tag: str) -> dict[tuple[float, str], pd.DataFrame]:
    out = {}
    for f in glob.glob(f"data/lake/kite/options/NIFTY{tag}*.parquet"):
        m = re.match(rf"NIFTY{tag}(\d+)(CE|PE)\.parquet", f.replace("\\", "/").split("/")[-1])
        if not m:
            continue
        d = pd.read_parquet(f).set_index("date")
        out[(float(m.group(1)), m.group(2))] = d
    return out


def main() -> None:
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet")
    nf = nf[nf["date"] >= "2026-08-01"].set_index("date")
    rows = []
    for tag, exp in EXP.items():
        ch = load_chain(tag)
        strikes = sorted({k for k, _ in ch})
        # per-type minute panels of close / oi / volume
        idx = nf.index
        close = {t: pd.DataFrame({k: ch[(k, t)]["close"] for k in strikes if (k, t) in ch}).reindex(idx).ffill()
                 for t in ("CE", "PE")}
        oi = {t: pd.DataFrame({k: ch[(k, t)]["oi"] for k in strikes if (k, t) in ch}).reindex(idx).ffill()
              for t in ("CE", "PE")}
        vol = {t: pd.DataFrame({k: ch[(k, t)]["volume"] for k in strikes if (k, t) in ch}).reindex(idx).fillna(0)
               for t in ("CE", "PE")}
        first = min(d.index.min() for d in ch.values())
        for d, g in nf[nf.index >= first].groupby(nf[nf.index >= first].index.normalize()):
            if d.date() > exp or len(g) < 300:
                continue
            c = g["close"].to_numpy()
            ts = g.index
            orb_h, orb_l = g["high"].iloc[:15].max(), g["low"].iloc[:15].min()
            hi, lo = g["high"].cummax().to_numpy(), g["low"].cummin().to_numpy()
            dte = int(np.busday_count(d.date(), exp))
            for j in range(30, len(g) - 1, 5):
                tm = ts[j].hour * 60 + ts[j].minute
                if tm > 14 * 60 + 30 or (d.date() == exp and tm > 14 * 60):
                    break
                k = min(strikes, key=lambda x: abs(x - c[j]))
                ki = strikes.index(k)
                near = strikes[max(0, ki - 2):ki + 3]
                end = min(j + H, len(g) - 1)
                for t, sgn in (("CE", 1), ("PE", -1)):
                    if k not in close[t].columns:
                        continue
                    px = close[t][k].loc[ts[j]:ts[end]].to_numpy()
                    if len(px) < 2 or not (px[0] > 0) or np.isnan(px).any():
                        continue
                    r = px / px[0] - 1
                    tp_i = np.argmax(r >= TP) if (r >= TP).any() else 10**6
                    sl_i = np.argmax(r <= SL) if (r <= SL).any() else 10**6
                    ret = TP if tp_i < sl_i else (SL if sl_i < tp_i else r[-1])
                    p30 = close[t][k].loc[ts[j - 30]]
                    o_now, o_30 = oi[t][k].loc[ts[j]], oi[t][k].loc[ts[j - 30]]
                    dpx = px[0] / p30 - 1 if p30 > 0 else 0.0
                    doi = (o_now - o_30) / o_30 if o_30 > 0 else 0.0
                    pe_w = sum(oi["PE"][x].loc[ts[j]] - oi["PE"][x].loc[ts[j - 30]] for x in near if x in oi["PE"])
                    ce_w = sum(oi["CE"][x].loc[ts[j]] - oi["CE"][x].loc[ts[j - 30]] for x in near if x in oi["CE"])
                    tot = sum(oi["PE"][x].loc[ts[j]] + oi["CE"][x].loc[ts[j]] for x in near if x in oi["CE"] and x in oi["PE"])
                    v = vol[t][k].loc[g.index[0]:ts[j]]
                    rows.append({
                        "exp": tag, "d": d, "ts": ts[j], "dte": dte, "tod": tm, "side": t,
                        "prem": px[0], "win": int(tp_i < sl_i), "loss": int(sl_i < tp_i),
                        "ret": ret - 92 / (px[0] * 65),
                        "mom15": sgn * (c[j] / c[j - 15] - 1),
                        "orb": sgn * (1 if c[j] > orb_h else (-1 if c[j] < orb_l else 0)),
                        "dayr": (hi[j] - lo[j]) / c[j],
                        "buildup": ("long_buildup" if dpx > 0 and doi > 0 else
                                    "short_covering" if dpx > 0 else
                                    "short_buildup" if doi > 0 else "long_unwinding"),
                        "doi": doi, "dpx": dpx,
                        "writing": sgn * (pe_w - ce_w) / tot if tot > 0 else 0.0,
                        "vsurge": v.iloc[-15:].mean() / max(v.mean(), 1e-9),
                    })
        print(tag, "rows so far", len(rows), flush=True)
    df = pd.DataFrame(rows)
    df.to_parquet("data/lake/derived/realopt_oi_labels.parquet")
    report(df)


def report(df: pd.DataFrame) -> None:
    df["half"] = np.where(df["d"] < df["d"].quantile(0.5), "early", "late")
    print(f"\nREAL options: {len(df):,} trades, {df.d.nunique()} days | win {df.win.mean():.1%} "
          f"loss {df.loss.mean():.1%} | mean ret {df.ret.mean():.2%}")
    df["dte_b"] = pd.cut(df["dte"], [-1, 0, 2, 5, 10, 99], labels=["0", "1-2", "3-5", "6-10", "11+"])
    df["tod_b"] = pd.cut(df["tod"], [0, 600, 780, 900], labels=["first 40m", "mid", "after 13"])
    df["wide"] = pd.qcut(df["dayr"], 3, labels=["narrow", "mid", "wide"])
    df["mom_b"] = pd.qcut(df["mom15"], 3, labels=["against", "flat", "with"])
    df["writing_b"] = pd.qcut(df["writing"].rank(method="first"), 3, labels=["writers against", "neutral", "writers support"])
    df["vsurge_b"] = pd.qcut(df["vsurge"].rank(method="first"), 3, labels=["low vol", "normal", "volume surge"])
    for k in ["dte_b", "tod_b", "wide", "mom_b", "orb", "buildup", "writing_b", "vsurge_b"]:
        g = df.groupby([k, "half"], observed=True)["ret"].mean().unstack() * 100
        g["n"] = df.groupby(k, observed=True).size()
        g["win%"] = df.groupby(k, observed=True)["win"].mean() * 100
        g["all"] = df.groupby(k, observed=True)["ret"].mean() * 100
        print(f"\n## {k}\n{g.round(2).to_string()}")
    print("\n## combos (n >= 150), sorted by mean return")
    out = []
    keys = ["tod_b", "wide", "mom_b", "orb", "buildup", "writing_b", "vsurge_b", "dte_b"]
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            for (va, vb), s in df.groupby([a, b], observed=True):
                if len(s) >= 150:
                    e, l_ = s[s.half == "early"].ret.mean(), s[s.half == "late"].ret.mean()
                    out.append({"setup": f"{a}={va} & {b}={vb}", "n": len(s), "win%": s.win.mean() * 100,
                                "mean%": s.ret.mean() * 100, "early%": e * 100, "late%": l_ * 100})
    o = pd.DataFrame(out).sort_values("mean%", ascending=False)
    print(o.head(25).round(2).to_string(index=False))
    print("both halves positive:", int(((o["early%"] > 0) & (o["late%"] > 0)).sum()), "of", len(o))


if __name__ == "__main__":
    main()
