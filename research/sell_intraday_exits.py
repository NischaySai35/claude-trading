# REUSE-CHECKED: scratch experiment; reuses realbt.backtest, pricing.black76/implied_vol.
"""Intraday exit rules for the 1-DTE trend credit spread, replayed on NIFTY's real minute path.

Each leg is priced by Black-76 at ITS OWN implied vol, solved from the real NSE closing premium
at entry (no VIX model). Time is in trading-day units: 1/252 at entry, shrinking linearly over
expiry day's 375 minutes. `bump` scales every IV on expiry day (stress: vol rises when it moves).
"""
import ast
import sys
from datetime import date

import pandas as pd

from kitequant.costs import CostModel
from kitequant.core.types import Segment, Side
from kitequant.options.pricing import black76, implied_vol
from kitequant.options.realbt import QTY, SellCfg, backtest, build_eod

DAY = 1 / 252
SLIP = 0.5
costs = CostModel(backfill_earliest=True)
cfg = SellCfg("trend_vrp_d1", "trend_spread", 1, float(sys.argv[1]) if len(sys.argv) > 1 else 0.75,
              100.0, 1.2, 0.0, trend_n=20)
trades = backtest(cfg, costs, date(2019, 2, 1), date(2026, 11, 20))
eod = build_eod()
eod = eod[eod["date"].isin(pd.to_datetime([t.entry for t in trades]))]
m = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet")
m["d"] = m["date"].dt.normalize()
exp_days = set(pd.to_datetime([t.expiry for t in trades]))
paths = {d: g["close"].to_numpy() for d, g in m[m["d"].isin(exp_days)].groupby("d")}
daily_close = m.groupby("d")["close"].last()

RULES = {
    "hold": {},
    "stop2x": {"stop": 2.0},
    "stop3x": {"stop": 3.0},
    "idx_stop": {"idx": 0.0},
    "idx_stop_-25": {"idx": -25.0},  # exit when NIFTY gets within 25 pts of the short strike
    "tp50": {"tp": 0.5},
    "tp80": {"tp": 0.8},
    "tp80+stop2x": {"tp": 0.8, "stop": 2.0},
    "tp50+stop3x": {"tp": 0.5, "stop": 3.0},
}


def run(bump: float) -> pd.DataFrame:
    rows = []
    for t in trades:
        legs = ast.literal_eval(t.legs)
        ed, ex = pd.Timestamp(t.entry), pd.Timestamp(t.expiry)
        if ex not in paths or ed not in daily_close.index:
            continue
        f0 = float(daily_close[ed])
        ch = eod[(eod["date"] == ed) & (eod["expiry"] == ex)]
        ivs, ok = [], True
        for typ, ks, kl in legs:
            for k in (ks, kl):
                px = ch[(ch["type"] == typ) & (ch["strike"] == k)]["close"]
                iv = implied_vol(float(px.iloc[0]), f0, k, DAY, 0.0, typ == "CE") if len(px) else None
                if iv is None:
                    ok = False
                ivs.append(iv)
        if not ok:
            continue
        path = paths[ex]
        n = len(path)
        exp_close = float(daily_close[ex])
        base_exit = sum(
            (max(0, exp_close - ks) - max(0, exp_close - kl)) if typ == "CE"
            else (max(0, ks - exp_close) - max(0, kl - exp_close))
            for typ, ks, kl in legs
        )
        exit_charge = 2 * len(legs) * costs.leg(Segment.OPT, Side.BUY, QTY, 1.0, t.entry).total
        for name, r in RULES.items():
            ev, why = base_exit, "EXPIRY"
            for i, f in enumerate(path[:-1]):
                tt = DAY * (n - i) / n
                val = 0.0
                for j, (typ, ks, kl) in enumerate(legs):
                    c = typ == "CE"
                    val += black76(f, ks, tt, ivs[2 * j] * bump, 0.0, c).price
                    val -= black76(f, kl, tt, ivs[2 * j + 1] * bump, 0.0, c).price
                ks = legs[0][1]
                dist = (ks - f) if legs[0][0] == "CE" else (f - ks)  # >0 = still OTM
                if "stop" in r and val >= r["stop"] * t.credit:
                    ev, why = val + SLIP * len(legs), "STOP"
                elif "idx" in r and dist <= -r["idx"]:
                    ev, why = val + SLIP * len(legs), "IDX"
                elif "tp" in r and val <= (1 - r["tp"]) * t.credit:
                    ev, why = val + SLIP * len(legs), "TP"
                if why != "EXPIRY":
                    break
            net = (t.credit - ev) * QTY - t.charges - (exit_charge if why != "EXPIRY" else 0)
            rows.append({"rule": name, "entry": t.entry, "net": net, "why": why})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    for bump in (1.0, 1.3):
        df = run(bump)
        df["year"] = pd.to_datetime(df["entry"]).dt.year
        df["half"] = df["year"].map(lambda y: "19-22" if y <= 2022 else "23-26")
        g = df.groupby("rule")
        out = pd.DataFrame({
            "trades": g.size(),
            "win%": g["net"].apply(lambda s: round((s > 0).mean() * 100)),
            "net": g["net"].sum().round(),
            "19-22": df[df.half == "19-22"].groupby("rule")["net"].sum().round(),
            "23-26": df[df.half == "23-26"].groupby("rule")["net"].sum().round(),
            "worst": g["net"].min().round(),
            "early%": g["why"].apply(lambda s: round((s != "EXPIRY").mean() * 100)),
        }).loc[list(RULES)]
        print(f"\n=== IV bump x{bump}  (sd {cfg.sd}) ===")
        print(out.to_string())
