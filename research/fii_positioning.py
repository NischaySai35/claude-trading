# REUSE-CHECKED: daily participant-OI study; context_daily.fii_factor is a hand-weighted live
# factor; this measures whether FII/Pro/Client positioning predicts NIFTY's next move at all.
"""Does institutional positioning (NSE participant OI, 2015+) predict NIFTY's next move?

Per day and participant (FII, Pro, Client, DII): net index futures (long - short), net index
options (call long - call short - put long + put short = bullish exposure). Signals: level
z-score (60d) and 1-day change z-score. Targets: next-day open-to-close, close-to-close, and
next 5 days. Quintile tables, split 2015-2020 / 2021-2026; a signal counts only if the top vs
bottom quintile spread has the same sign in both halves.
"""
from __future__ import annotations

import glob

import numpy as np
import pandas as pd


def load() -> pd.DataFrame:
    rows = []
    for f in sorted(glob.glob("data/lake/nse/participant_oi/*.csv")):
        try:
            df = pd.read_csv(f, skiprows=1)
        except Exception:
            continue
        df.columns = [str(c).strip() for c in df.columns]
        if "Client Type" not in df.columns:
            continue
        d = pd.Timestamp(f.replace("\\", "/").split("/")[-1][:8])
        for _, r in df.iterrows():
            who = str(r["Client Type"]).strip()
            if who not in ("FII", "Pro", "Client", "DII"):
                continue
            num = lambda c: float(str(r[c]).replace(",", ""))  # noqa: E731
            try:
                num("Future Index Long")
            except (KeyError, ValueError):
                continue
            rows.append({
                "d": d, "who": who,
                "fut": num("Future Index Long") - num("Future Index Short"),
                "opt": (num("Option Index Call Long") - num("Option Index Call Short")
                        - num("Option Index Put Long") + num("Option Index Put Short")),
            })
    p = pd.DataFrame(rows).pivot_table(index="d", columns="who", values=["fut", "opt"])
    p.columns = [f"{a}_{b}" for a, b in p.columns]
    return p.sort_index()


def main() -> None:
    p = load()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet")
    nf["d"] = nf["date"].dt.normalize()
    dly = nf.groupby("d").agg(o=("open", "first"), c=("close", "last"))
    dly["next_oc"] = (dly["c"] / dly["o"]).shift(-1) - 1
    dly["next_cc"] = dly["c"].shift(-1) / dly["c"] - 1
    dly["next5"] = dly["c"].shift(-5) / dly["c"] - 1
    sig = pd.DataFrame(index=p.index)
    for c in p.columns:
        sig[f"{c}_lvl"] = (p[c] - p[c].rolling(60).mean()) / p[c].rolling(60).std()
        ch = p[c].diff()
        sig[f"{c}_chg"] = (ch - ch.rolling(60).mean()) / ch.rolling(60).std()
    df = sig.join(dly[["next_oc", "next_cc", "next5"]], how="inner").dropna()
    df["half"] = np.where(df.index.year <= 2020, "15-20", "21-26")
    out = []
    for s in sig.columns:
        for tgt in ("next_oc", "next_cc", "next5"):
            res = {"signal": s, "target": tgt}
            for h, g in df.groupby("half"):
                q = pd.qcut(g[s].rank(method="first"), 5, labels=False)
                top, bot = g[tgt][q == 4], g[tgt][q == 0]
                res[f"spread_{h}"] = (top.mean() - bot.mean()) * 100
                res[f"tophit_{h}"] = (top > 0).mean() * 100
                res[f"ic_{h}"] = g[s].corr(g[tgt], method="spearman")
            out.append(res)
    o = pd.DataFrame(out)
    o["stable"] = np.sign(o["spread_15-20"]) == np.sign(o["spread_21-26"])
    o["min_abs_ic"] = o[["ic_15-20", "ic_21-26"]].abs().min(axis=1) * np.where(o["stable"], 1, 0)
    o = o.sort_values("min_abs_ic", ascending=False)
    print(f"{len(df)} days with positioning + next-day NIFTY\n")
    print(o.head(15).round(3).to_string(index=False))


if __name__ == "__main__":
    main()
