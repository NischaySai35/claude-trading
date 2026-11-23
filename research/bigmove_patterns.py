# REUSE-CHECKED: pattern tables over research/bigmove_study.py labels; no ML, just conditional
# win rates with a both-halves stability check.
"""Which conditions raise the chance that an ATM option hits +30% before -15% within 60 min?

CE and PE rows are stacked into one 'side-normalised' table: directional features (returns,
ORB state, position in day, BANKNIFTY lead) are sign-flipped for PE so '+' always means
'moving the option's way'. For every feature: win rate per quintile, in 2019-22 and 2023-26.
A pattern counts only if it holds in BOTH halves.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from kitequant.options.realbt import DERIVED

DIRECTIONAL = ["gap", "ret_day", "ret5", "ret15", "ret30", "orb_state", "bn_lead5", "dist_k",
               "ret20d"]
NEUTRAL = ["tod", "dte", "wd", "vix", "vix_chg_day", "rng30", "rng_day_sofar", "prev_rng",
           "rng20"]


def stacked() -> pd.DataFrame:
    df = pd.read_parquet(DERIVED / "bigmove_labels.parquet")
    parts = []
    for side, sgn in (("ce", 1), ("pe", -1)):
        p = df[["d", "ts", *NEUTRAL, *DIRECTIONAL]].copy()
        for f in DIRECTIONAL:
            p[f] = p[f] * sgn
        p["pos_in_day"] = df["pos_in_day"] if sgn > 0 else 1 - df["pos_in_day"]
        p["win"], p["loss"] = df[f"{side}_win"], df[f"{side}_loss"]
        p["maxg"], p["side"] = df[f"{side}_max"], side
        parts.append(p)
    s = pd.concat(parts, ignore_index=True)
    s["half"] = np.where(s["d"].dt.year <= 2022, "A", "B")
    s["rng30_rel"] = s["rng30"] / s["rng20"]  # last-30-min range vs normal daily range
    s["day_rng_rel"] = s["rng_day_sofar"] / s["rng20"]
    return s


def table(s: pd.DataFrame, f: str, q: int = 5) -> pd.DataFrame:
    if s[f].nunique() <= 8:
        b = s[f]
    else:
        b = pd.qcut(s[f], q, duplicates="drop")
    g = s.groupby([b, "half"], observed=True)["win"].mean().unstack() * 100
    g["n"] = s.groupby(b, observed=True).size()
    g["loss%"] = s.groupby(b, observed=True)["loss"].mean() * 100
    return g.round(1)


def main() -> None:
    s = stacked()
    print(f"rows {len(s):,} | base WIN {s.win.mean():.1%} LOSS {s.loss.mean():.1%} "
          f"| by half {s.groupby('half').win.mean().round(3).to_dict()}")
    for f in [*NEUTRAL, *DIRECTIONAL, "pos_in_day", "rng30_rel", "day_rng_rel"]:
        print(f"\n## {f}")
        print(table(s, f).to_string())


if __name__ == "__main__":
    main()
