# REUSE-CHECKED: IV calibration from real bhavcopy closes; reuses realbt.build_eod/nifty_daily
# and pricing.implied_vol. No existing VIX-vs-real-ATM-IV-by-DTE calibration in the repo.
"""How rich are real NIFTY ATM options vs India VIX, by trading days to expiry?

For every day 2019+, nearest weekly expiry, ATM strike: solve the IV of the real closing CE and PE
(Black-76, forward ~ spot, t in trading days / 252) and compare with VIX. Output: the median
IV/VIX ratio by DTE, used to price ATM options in the big-move study instead of raw VIX.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from kitequant.options.pricing import implied_vol
from kitequant.options.realbt import DERIVED, build_eod, nifty_daily


def main() -> None:
    eod = build_eod()
    eod = eod[eod["date"] >= "2019-03-01"]
    daily = nifty_daily()
    days = sorted(eod["date"].unique())
    pos = {d: i for i, d in enumerate(days)}
    rows = []
    for d, g in eod.groupby("date"):
        if d not in daily.index:
            continue
        spot, vix = daily.loc[d, "nifty"], daily.loc[d, "vix"]
        exps = sorted(e for e in g["expiry"].unique() if e > d)
        if not exps or not (spot > 0 and vix > 0):
            continue
        e = exps[0]
        dte = sum(1 for x in days if d < x <= e) if e <= days[-1] else None
        if dte is None:
            continue
        c = g[g["expiry"] == e]
        k = c["strike"].iloc[(c["strike"] - spot).abs().argsort().iloc[0]]
        t = dte / 252
        ivs = []
        for typ in ("CE", "PE"):
            px = c[(c["strike"] == k) & (c["type"] == typ)]["close"]
            if len(px) and px.iloc[0] > 0:
                iv = implied_vol(float(px.iloc[0]), float(spot), float(k), t, 0.0, typ == "CE")
                if iv:
                    ivs.append(iv)
        if ivs:
            rows.append({"date": d, "dte": dte, "iv": np.mean(ivs) * 100, "vix": vix,
                         "ratio": np.mean(ivs) * 100 / vix})
    r = pd.DataFrame(rows)
    r.to_parquet(DERIVED / "atm_iv_vs_vix.parquet")
    r["dte_b"] = r["dte"].clip(upper=6)
    print(r.groupby("dte_b")["ratio"].describe()[["count", "25%", "50%", "75%"]].round(3))
    r["half"] = np.where(r["date"].dt.year <= 2022, "19-22", "23-26")
    print(r.pivot_table(index="dte_b", columns="half", values="ratio", aggfunc="median").round(3))
    _ = pos


if __name__ == "__main__":
    main()
