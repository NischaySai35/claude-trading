"""Defined-risk option structures: payoff, max loss/gain, breakeven, and the honest math
behind "2000% returns": how far the market must move and how likely that is.

Only DEFINED-RISK structures are supported (long options and debit spreads). Naked option
selling is deliberately absent (ADR-0010).
"""
# REUSE-CHECKED: payoff|spread|breakeven across repo -> none; uses options/pricing.py

from __future__ import annotations

from dataclasses import dataclass

from kitequant.options.pricing import black76, prob_above

STRUCTURES = ("long_call", "long_put", "bull_call_spread", "bear_put_spread")


@dataclass(frozen=True, slots=True)
class Leg:
    strike: float
    call: bool
    qty: int  # +1 long, -1 short (per lot unit)


@dataclass(frozen=True)
class Structure:
    name: str
    legs: tuple[Leg, ...]

    def payoff_at_expiry(self, s: float) -> float:
        """Per unit, excluding premium."""
        total = 0.0
        for leg in self.legs:
            intrinsic = max(0.0, s - leg.strike) if leg.call else max(0.0, leg.strike - s)
            total += leg.qty * intrinsic
        return total

    def value(self, f: float, t: float, vol: float, r: float) -> float:
        return sum(leg.qty * black76(f, leg.strike, t, vol, r, leg.call).price for leg in self.legs)


def build(name: str, atm: float, width: float, step: float = 50.0, otm: float = 0.0) -> Structure:
    """`otm` = points out of the money for the long leg; `width` = spread width in points."""

    def rnd(x: float) -> float:
        return float(round(x / step) * step)

    if name == "long_call":
        return Structure(name, (Leg(rnd(atm + otm), True, 1),))
    if name == "long_put":
        return Structure(name, (Leg(rnd(atm - otm), False, 1),))
    if name == "bull_call_spread":
        k1 = rnd(atm + otm)
        return Structure(name, (Leg(k1, True, 1), Leg(k1 + width, True, -1)))
    if name == "bear_put_spread":
        k1 = rnd(atm - otm)
        return Structure(name, (Leg(k1, False, 1), Leg(k1 - width, False, -1)))
    raise ValueError(f"unsupported structure {name!r}; allowed: {STRUCTURES}")


@dataclass(frozen=True)
class Scenario:
    move_pct: float
    level: float
    value_at_expiry: float
    return_pct: float  # on premium paid
    prob_reach: float  # risk-neutral P(finish beyond this level)


@dataclass(frozen=True)
class Analysis:
    structure: Structure
    premium: float  # per unit
    max_loss: float
    max_gain: float | None  # None = unlimited (long option)
    breakeven: float
    prob_profit: float
    scenarios: list[Scenario]


def analyse(
    st: Structure,
    f: float,
    t: float,
    vol: float,
    r: float = 0.065,
    moves: tuple[float, ...] = (-3, -2, -1, 0, 1, 2, 3, 4, 5),
) -> Analysis:
    premium = st.value(f, t, vol, r)
    bullish = st.legs[0].call
    # breakeven by scan
    lo, hi = f * 0.7, f * 1.3
    grid = [lo + (hi - lo) * i / 6000 for i in range(6001)]
    be = next(
        (s for s in (grid if bullish else reversed(grid)) if st.payoff_at_expiry(s) - premium >= 0),
        f,
    )
    widths = [abs(st.legs[0].strike - leg.strike) for leg in st.legs[1:]]
    max_gain = (widths[0] - premium) if widths else None
    p_profit = prob_above(f, be, t, vol) if bullish else 1 - prob_above(f, be, t, vol)
    scen = []
    for m in moves:
        lvl = f * (1 + m / 100)
        v = st.payoff_at_expiry(lvl)
        p = prob_above(f, lvl, t, vol) if m >= 0 else 1 - prob_above(f, lvl, t, vol)
        scen.append(Scenario(m, lvl, v, (v - premium) / premium * 100 if premium > 0 else 0.0, p))
    return Analysis(st, premium, premium, max_gain, be, p_profit, scen)


def format_analysis(a: Analysis, lot: int, capital: float) -> str:
    legs = " / ".join(
        f"{'+' if lg.qty > 0 else '-'}{lg.strike:.0f}{'CE' if lg.call else 'PE'}"
        for lg in a.structure.legs
    )
    cost = a.premium * lot
    lines = [
        f"{a.structure.name}: {legs}",
        f"Premium {a.premium:.1f} pts x {lot} = Rs {cost:,.0f}  ({cost / capital:.1%} of capital)"
        f"  <- this is the MAXIMUM you can lose",
        f"Max gain: {'unlimited' if a.max_gain is None else f'Rs {a.max_gain * lot:,.0f}'}"
        f"   Breakeven at expiry: {a.breakeven:,.0f}   P(profit) ~ {a.prob_profit:.0%}",
        f"{'NIFTY move':>10} {'level':>9} {'return on premium':>18} {'P(reach)':>9}",
    ]
    for s in a.scenarios:
        lines.append(
            f"{s.move_pct:>+9.0f}% {s.level:>9,.0f} {s.return_pct:>+17.0f}% {s.prob_reach:>8.1%}"
        )
    lines.append(
        "Probabilities are market-implied (from IV), not predictions. Big % returns "
        "need big, unlikely moves; most such bets expire worthless."
    )
    return "\n".join(lines)
