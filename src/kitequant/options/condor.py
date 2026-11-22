"""VRP iron condor: the one high-win-rate setup that survived research (docs/12).

Rules (fixed from the 10-year study, not re-tuned):
- Weekly NIFTY options, enter 1-5 calendar days before the nearest expiry, near the close.
- Trade ONLY when India VIX / 20-day realised vol > 1.2 (options priced rich = fear premium).
- Sell the call and put ~1 standard deviation OTM (SD from IV and days to expiry); buy wings
  300 points further out. Max loss is capped by the wings. Hold to expiry.
- Size: max loss per condor <= the profile's risk budget. Never naked.

This module plans the trade on the LIVE chain (real premiums) and keeps a PAPER ledger, so
the model-based backtest is validated forward with real prices before any real money is used.
"""
# REUSE-CHECKED: condor plan|paper ledger across repo -> sim.py has the model backtest;
# this is the live planner + paper ledger on real chain prices

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from kitequant.options.chain import ChainSummary, OptionQuote, years_to_expiry

LEDGER = Path("runs") / "condor" / "ledger.jsonl"


def realised_vol(closes: list[float], n: int = 20) -> float:
    """Annualised close-to-close volatility of the last n returns."""
    r = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes))]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252)


@dataclass(frozen=True)
class CondorLeg:
    strike: float
    call: bool
    qty: int  # -1 short, +1 long
    ltp: float


@dataclass(frozen=True)
class CondorPlan:
    decision: str  # TRADE | SKIP
    reason: str
    expiry: date
    forward: float
    vix: float
    rv20: float
    vrp_ratio: float
    legs: tuple[CondorLeg, ...]
    credit_pts: float
    max_loss_pts: float
    lot: int
    lots: int
    breakeven_low: float
    breakeven_high: float

    @property
    def credit_rs(self) -> float:
        return self.credit_pts * self.lot * self.lots

    @property
    def max_loss_rs(self) -> float:
        return self.max_loss_pts * self.lot * self.lots


def _quote(chain: ChainSummary, strike: float, call: bool) -> OptionQuote | None:
    for q in chain.quotes:
        if q.strike == strike and q.call == call:
            return q
    return None


def plan_condor(
    chain: ChainSummary,
    vix: float,
    rv20: float,
    now: datetime,
    lot: int,
    risk_budget_rs: float,
    short_sd: float = 1.0,
    wing_pts: float = 300.0,
    min_ratio: float = 1.2,
    step: float = 50.0,
    max_dte: int = 5,
    spread_pts: float = 1.0,
) -> CondorPlan:
    f = chain.spot_or_fwd
    ratio = vix / rv20 if rv20 > 0 else 0.0
    dte = (chain.expiry - now.date()).days
    t = years_to_expiry(chain.expiry, now)
    iv = chain.atm_iv or vix
    sd = f * iv * math.sqrt(t)
    kc = math.ceil((f + short_sd * sd) / step) * step
    kp = math.floor((f - short_sd * sd) / step) * step
    specs = [(kc, True, -1), (kc + wing_pts, True, 1), (kp, False, -1), (kp - wing_pts, False, 1)]
    legs = []
    missing = []
    for k, c, q in specs:
        qt = _quote(chain, k, c)
        if qt is None or qt.ltp <= 0:
            missing.append(f"{k:.0f}{'CE' if c else 'PE'}")
            legs.append(CondorLeg(k, c, q, 0.0))
        else:
            legs.append(CondorLeg(k, c, q, qt.ltp))
    credit = sum(-lg.qty * lg.ltp for lg in legs) - 4 * spread_pts
    max_loss = wing_pts - credit
    lots = max(0, int(risk_budget_rs // (max_loss * lot))) if max_loss > 0 else 0
    reasons = []
    if not (0 < dte <= max_dte):
        reasons.append(f"{dte} days to expiry (enter only 1-{max_dte})")
    if ratio <= min_ratio:
        reasons.append(f"VIX/RV {ratio:.2f} <= {min_ratio} (options not rich)")
    if missing:
        reasons.append(f"no live quote for {', '.join(missing)}")
    if credit <= 2:
        reasons.append(f"credit {credit:.1f} pts too small")
    if lots < 1:
        reasons.append(
            f"max loss Rs {max_loss * lot:,.0f}/lot exceeds risk budget Rs {risk_budget_rs:,.0f}"
        )
    decision = "SKIP" if reasons else "TRADE"
    reason = "; ".join(reasons) or (f"VIX/RV {ratio:.2f} > {min_ratio}, {dte}d to expiry")
    return CondorPlan(
        decision,
        reason,
        chain.expiry,
        f,
        vix,
        rv20,
        ratio,
        tuple(legs),
        credit,
        max_loss,
        lot,
        max(lots, 0),
        kp - credit,
        kc + credit,
    )


def format_plan(p: CondorPlan) -> str:
    legs = "  ".join(
        f"{'SELL' if lg.qty < 0 else 'BUY '} {lg.strike:.0f}{'CE' if lg.call else 'PE'}"
        f" @ {lg.ltp:.1f}"
        for lg in p.legs
    )
    return "\n".join(
        [
            f"VRP iron condor, NIFTY expiry {p.expiry}: decision = {p.decision}",
            f"  why: {p.reason}",
            f"  forward {p.forward:,.0f} | India VIX {p.vix:.1%} | 20d realised vol {p.rv20:.1%} | "
            f"ratio {p.vrp_ratio:.2f}",
            f"  legs: {legs}",
            f"  credit {p.credit_pts:.1f} pts (Rs {p.credit_pts * p.lot:,.0f}/lot) | max loss "
            f"{p.max_loss_pts:.1f} pts (Rs {p.max_loss_pts * p.lot:,.0f}/lot) | lots {p.lots}",
            f"  profit zone at expiry: {p.breakeven_low:,.0f} - {p.breakeven_high:,.0f}",
            "  backtest (model, 10y): ~83% of weeks win, but one loss can erase ~9 wins.",
        ]
    )


# ------------------------------------------------------------------ paper ledger
def ledger_add(p: CondorPlan, now: datetime, path: Path = LEDGER) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"opened": now.isoformat(), "status": "OPEN", **asdict(p)}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str) + "\n")


def ledger_read(path: Path = LEDGER) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def settle_value(legs: list[dict[str, Any]], spot: float) -> float:
    """Points owed at expiry (intrinsic) for the condor legs."""
    total = 0.0
    for lg in legs:
        k = float(lg["strike"])
        intrinsic = max(0.0, spot - k) if lg["call"] else max(0.0, k - spot)
        total += -int(lg["qty"]) * intrinsic
    return total


def ledger_settle(
    spot_on_expiry: dict[str, float], path: Path = LEDGER, charges_per_lot: float = 200.0
) -> list[dict[str, Any]]:
    """Settle OPEN entries whose expiry has a known closing spot. Returns all entries."""
    rows = ledger_read(path)
    for r in rows:
        exp = str(r["expiry"])
        if r["status"] == "OPEN" and exp in spot_on_expiry:
            owed = settle_value(r["legs"], spot_on_expiry[exp])
            lots = int(r["lots"]) or 1
            lot = int(r["lot"])
            pnl = (float(r["credit_pts"]) - owed) * lot * lots - charges_per_lot * lots
            r.update(status="SETTLED", settle_spot=spot_on_expiry[exp], net_rs=round(pnl, 2))
    if rows:
        path.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows), "utf-8")
    return rows
