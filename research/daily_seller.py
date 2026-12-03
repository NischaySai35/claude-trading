"""Daily premium-selling test on REAL NSE closing premiums (user decision 2 Dec 2026: replace the
seconds brain with a seller brain; the user wants profit on most DAYS, not once a week).

REUSE-CHECKED: realbt|credit spread|daily seller -> options/realbt.py backtest() opens ONE
position per expiry and holds to expiry (the weekly seller, docs/17). This needs a position
EVERY trading day held overnight (enter close d, exit close d+1), so it reuses realbt's data
(build_eod, nifty_daily), _pick and CostModel, and only adds the daily loop.

Rule tested: at the close of every trading day, sell a defined-risk spread on the nearest
expiry at least `dte_min` trading days away; buy it back at the NEXT day's close (or settle at
intrinsic if that next day is the expiry). Theta of one night is the edge being tested.

Run:  uv run --no-sync python research/daily_seller.py   (log: logs/research_daily_seller.log)
"""

from __future__ import annotations

import itertools
import math
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd  # noqa: E402

from kitequant.core.types import Segment, Side  # noqa: E402
from kitequant.costs import CostModel  # noqa: E402
from kitequant.options.realbt import QTY, _pick, build_eod, nifty_daily  # noqa: E402

SLIP = 0.5  # points per leg per side, same as docs/17
COST_DAY = date(2026, 12, 1)  # price all years at today's charges (docs/17 convention)


@dataclass(frozen=True)
class Cfg:
    structure: str  # trend_spread | condor
    sd: float
    wing: float
    dte_min: int
    vrp_min: float

    @property
    def name(self) -> str:
        v = f" vrp{self.vrp_min}" if self.vrp_min else ""
        return f"{self.structure[:5]} sd{self.sd} w{int(self.wing)} d{self.dte_min}{v}"


def _value(ch: pd.DataFrame, legs: list[tuple[str, float, float]]) -> float | None:
    v = 0.0
    for typ, ks, kl in legs:
        a = ch.get((typ, ks))
        b = ch.get((typ, kl))
        if a is None or b is None:
            return None
        v += a - b
    return v


def run(cfg: Cfg, eod: pd.DataFrame, daily: pd.DataFrame, costs: CostModel) -> pd.DataFrame:
    days = sorted(eod["date"].unique())
    # price lookup: (day, expiry) -> {(type, strike): close}; liquid rows only for entry picks
    px = {k: dict(zip(zip(g["type"], g["strike"]), g["close"]))
          for k, g in eod.groupby(["date", "expiry"])}
    chains = {k: g for k, g in eod.groupby(["date", "expiry"])}
    exps_by_day = eod.groupby("date")["expiry"].unique().to_dict()
    rows = []
    for i, d in enumerate(days[:-1]):
        nxt = days[i + 1]
        if d not in daily.index:
            continue
        spot, vix, rv = daily.loc[d, ["nifty", "vix", "rv20"]]
        if not (spot > 0 and vix > 0):
            continue
        if cfg.vrp_min and (not rv or vix / rv < cfg.vrp_min):
            continue
        future = sorted(e for e in exps_by_day[d] if e > d)
        exp = next((e for e in future if sum(1 for x in days if d < x <= e) >= cfg.dte_min), None)
        if exp is None or (d, exp) not in chains:
            continue
        chain = chains[(d, exp)]
        em = spot * vix / 100 * math.sqrt(max((exp - d).days, 1) / 365)
        st = cfg.structure
        if st == "trend_spread":
            hist = daily.loc[:d, "nifty"].tail(21)
            st = "put_spread" if hist.iloc[-1] > hist.iloc[0] else "call_spread"
        sides = ([("PE", -1)] if st in ("condor", "put_spread") else []) + (
            [("CE", 1)] if st in ("condor", "call_spread") else [])
        legs, credit = [], 0.0
        for typ, sgn in sides:
            s = _pick(chain, typ, spot + sgn * cfg.sd * em)
            if s is None or s["close"] < 0.5:
                legs = []
                break
            kl = float(s["strike"]) + sgn * cfg.wing
            lp = px[(d, exp)].get((typ, kl))
            if lp is None:
                legs = []
                break
            credit += float(s["close"]) - lp
            legs.append((typ, float(s["strike"]), kl))
        if not legs or credit <= 2 * len(legs) * SLIP:
            continue
        credit -= len(legs) * SLIP  # entry: half a spread per leg pair
        if nxt == exp or nxt >= exp:
            s_exp = daily.loc[exp, "nifty"] if exp in daily.index else None
            if s_exp is None:
                continue
            exit_v = sum((max(0.0, s_exp - ks) - max(0.0, s_exp - kl)) if t == "CE" else
                         (max(0.0, ks - s_exp) - max(0.0, kl - s_exp)) for t, ks, kl in legs)
            why = "SETTLE"
        else:
            v = _value(px.get((nxt, exp), {}), legs)
            if v is None:
                continue
            exit_v, why = v + len(legs) * SLIP, "CLOSE"
        n = 2 * len(legs)
        dd = pd.Timestamp(d).date()
        ch = n * costs.leg(Segment.OPT, Side.SELL, QTY, max(credit / len(legs), 0.05), COST_DAY).total
        if why == "CLOSE":
            ch += n * costs.leg(Segment.OPT, Side.BUY, QTY, max(exit_v / len(legs), 0.05), COST_DAY).total
        worst = (cfg.wing * len(legs) - credit) * QTY if st != "condor" else (cfg.wing - credit) * QTY
        rows.append({"day": dd, "expiry": pd.Timestamp(exp).date(), "credit": credit,
                     "exit": exit_v, "why": why, "charges": ch,
                     "net": (credit - exit_v) * QTY - ch, "max_loss": worst})
    return pd.DataFrame(rows)


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0}
    eq = t["net"].cumsum()
    return {"n": len(t), "win": (t["net"] > 0).mean(), "net": t["net"].sum(),
            "per": t["net"].mean(), "worst": t["net"].min(), "dd": (eq - eq.cummax()).min(),
            "bad500": (t["net"] < -500).mean(), "maxloss": t["max_loss"].median()}


def main() -> None:
    costs = CostModel()
    eod = build_eod()
    eod = eod[eod["date"] >= pd.Timestamp(date(2019, 2, 1))]
    daily = nifty_daily()
    grid = [Cfg(*g) for g in itertools.product(
        ["trend_spread", "condor"], [0.5, 0.75, 1.0], [50.0, 100.0], [1, 2, 3], [0.0, 1.2])]
    split = pd.Timestamp(date(2023, 1, 1)).date()
    out = []
    print(f"{'variant':<30}{'n':>5}{'win':>6}{'net':>10}{'/trd':>7}{'worst':>8}{'maxDD':>9}"
          f"{'<-500':>7}{'maxloss':>8}{'H1 net':>9}{'H2 net':>9}", flush=True)
    for c in grid:
        t = run(c, eod, daily, costs)
        s = stats(t)
        if not s["n"]:
            continue
        h1 = t[t["day"] < split]["net"].sum()
        h2 = t[t["day"] >= split]["net"].sum()
        out.append({"variant": c.name, **s, "h1": h1, "h2": h2})
        print(f"{c.name:<30}{s['n']:>5}{s['win']:>6.0%}{s['net']:>10,.0f}{s['per']:>7,.0f}"
              f"{s['worst']:>8,.0f}{s['dd']:>9,.0f}{s['bad500']:>7.1%}{s['maxloss']:>8,.0f}"
              f"{h1:>9,.0f}{h2:>9,.0f}", flush=True)
    res = pd.DataFrame(out)
    Path("runs/today").mkdir(parents=True, exist_ok=True)
    res.to_csv("runs/today/daily_seller.csv", index=False)
    both = res[(res["h1"] > 0) & (res["h2"] > 0)].sort_values("net", ascending=False)
    print(f"\nPositive in BOTH halves: {len(both)}/{len(res)}")
    print(both.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
