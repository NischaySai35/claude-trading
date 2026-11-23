# REUSE-CHECKED: combination EV tables over the big-move labels (bigmove_patterns.stacked).
"""Expected return per trade (after Rs 92 friction) for combinations of conditions.

Return per trade = +30% (hit target first), -15% (hit stop first) or the 60-min end return
(timeout), minus friction 92 / (premium x 65). A setup is interesting only if its mean return is
positive in BOTH 2019-22 and 2023-26 with enough trades.
"""
from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

from kitequant.options.realbt import DERIVED

from bigmove_patterns import DIRECTIONAL  # noqa: E402  (run from research/)


def stacked() -> pd.DataFrame:
    df = pd.read_parquet(DERIVED / "bigmove_labels.parquet")
    parts = []
    for side, sgn in (("ce", 1), ("pe", -1)):
        p = df.drop(columns=[c for c in df.columns if c[:3] in ("ce_", "pe_")]).copy()
        for f in DIRECTIONAL:
            p[f] = p[f] * sgn
        p["pos_in_day"] = df["pos_in_day"] if sgn > 0 else 1 - df["pos_in_day"]
        p["ret"] = df[f"{side}_ret"] - 92 / (df[f"{side}_prem"] * 65)
        p["win"] = df[f"{side}_win"]
        p["side"] = side
        parts.append(p)
    s = pd.concat(parts, ignore_index=True)
    s["half"] = np.where(s["d"].dt.year <= 2022, "A", "B")
    s["sq"] = s["rng30"] / s["rng20"]  # last 30 min range vs typical daily range
    s["dayr"] = s["rng_day_sofar"] / s["rng20"]
    s["dte_b"] = s["dte"].clip(upper=3).map({0: "0DTE", 1: "1DTE", 2: "2DTE", 3: "3+DTE"})
    s["tod_b"] = pd.cut(s["tod"], [0, 600, 660, 780, 840, 900],
                        labels=["09:20-10", "10-11", "11-13", "13-14", "14-14:30"])
    s["mom"] = pd.cut(s["ret15"], [-1, -0.001, -0.0003, 0.0003, 0.001, 1],
                      labels=["strong against", "against", "flat", "with", "strong with"])
    s["sq_b"] = pd.qcut(s["sq"], 3, labels=["quiet", "normal", "active"])
    s["dayr_b"] = pd.qcut(s["dayr"], 3, labels=["narrow day", "mid day", "wide day"])
    s["vix_b"] = pd.qcut(s["vix"], 3, labels=["low vix", "mid vix", "high vix"])
    s["orb"] = s["orb_state"].map({-1: "ORB against", 0: "inside ORB", 1: "ORB with"})
    s["trend"] = np.where(s["ret20d"] > 0, "20d with", "20d against")
    return s


def ev(s: pd.DataFrame, keys: list[str], min_n: int = 400) -> pd.DataFrame:
    g = s.groupby(keys + ["half"], observed=True)["ret"].agg(["mean", "size"]).unstack()
    g.columns = [f"{a}_{b}" for a, b in g.columns]
    g = g.dropna()
    g = g[(g["size_A"] >= min_n) & (g["size_B"] >= min_n)]
    g["both"] = g[["mean_A", "mean_B"]].min(axis=1)
    win = s.groupby(keys, observed=True)["win"].mean()
    g["win%"] = (win.reindex(g.index) * 100).round(1)
    g[["mean_A", "mean_B", "both"]] = (g[["mean_A", "mean_B", "both"]] * 100).round(2)
    return g.sort_values("both", ascending=False)


def main() -> None:
    s = stacked()
    print(f"rows {len(s):,} | mean return/trade after costs: "
          f"{s.ret.mean():.2%} (A {s[s.half == 'A'].ret.mean():.2%}, B {s[s.half == 'B'].ret.mean():.2%})")
    singles = ["dte_b", "tod_b", "mom", "sq_b", "dayr_b", "vix_b", "orb", "trend"]
    for k in singles:
        print(f"\n## {k}\n" + ev(s, [k]).to_string())
    best = []
    for a, b, c in itertools.combinations(singles, 3):
        t = ev(s, [a, b, c])
        for idx, row in t.iterrows():
            best.append({"setup": " | ".join(map(str, idx)), "keys": f"{a},{b},{c}", **row})
    b = pd.DataFrame(best).sort_values("both", ascending=False)
    print(f"\n## 3-way setups positive in BOTH halves: {len(b)} "
          f"(of {sum(1 for _ in itertools.combinations(singles, 3))} key triples)")
    print(b.head(40).to_string(index=False))
    b.to_csv("runs/today/bigmove_setups.csv", index=False)


if __name__ == "__main__":
    main()
