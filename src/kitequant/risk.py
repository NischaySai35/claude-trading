"""Deterministic risk kernel with final veto (ADR-0005).

Rules:
- Pure functions over (intent, portfolio view, market view, limits). No I/O, no ML, no LLM.
- Exits that reduce an existing position are never blocked by risk limits (blocking an exit
  would increase risk). They are still sanity-checked.
- Entries pass every check or are rejected/resized.
"""
# REUSE-CHECKED: RiskKernel|risk check|kill switch across repo -> no existing code (new repo)

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from kitequant.config import RiskLimits, SessionRules
from kitequant.core.types import (
    Instrument,
    OrderIntent,
    OrderType,
    RiskDecision,
    RiskVerdict,
    Segment,
)

CostFn = Callable[[OrderIntent, Instrument], float]
"""Returns the estimated all-in round-trip cost (Rs) of an intent at its qty."""


@dataclass(frozen=True, slots=True)
class PortfolioView:
    capital: float
    day_net_pnl: float  # realized (net of costs) + unrealized, for the current session
    positions: Mapping[str, int]  # symbol -> signed qty
    gross_notional: float
    orders_last_minute: int
    orders_today: int
    consecutive_losses: int
    last_loss_ts: datetime | None
    halted: bool
    kill_switch: bool
    week_net_pnl: float = 0.0  # realized net PnL in the current ISO week (incl. today)
    drawdown_pct: float = 0.0  # current equity drawdown from peak, as a fraction
    entries_today: int = 0  # new positions opened this session


@dataclass(frozen=True, slots=True)
class MarketView:
    now: datetime
    last_price: float
    instrument: Instrument
    session: SessionRules
    enforce_entry_window: bool = True  # False for positional (daily) decisions


class RiskKernel:
    def __init__(self, limits: RiskLimits, cost_fn: CostFn) -> None:
        self.limits = limits
        self._cost_fn = cost_fn

    # ------------------------------------------------------------------ public
    def daily_loss_breached(self, pf: PortfolioView) -> bool:
        return pf.day_net_pnl <= -self.limits.max_daily_loss_pct * pf.capital

    def evaluate(self, intent: OrderIntent, pf: PortfolioView, mkt: MarketView) -> RiskDecision:
        sanity = self._sanity(intent, mkt)
        if sanity is not None:
            return self._reject(intent, sanity)
        if intent.is_exit:
            return self._evaluate_exit(intent, pf)
        return self._evaluate_entry(intent, pf, mkt)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _reject(intent: OrderIntent, *reasons: str) -> RiskDecision:
        return RiskDecision(intent.intent_id, RiskVerdict.REJECT, 0, tuple(reasons))

    def _sanity(self, intent: OrderIntent, mkt: MarketView) -> str | None:
        inst = mkt.instrument
        if intent.symbol != inst.symbol:
            return "instrument mismatch"
        if intent.qty <= 0:
            return "qty must be positive"
        if intent.qty % inst.lot_size != 0:
            return f"qty {intent.qty} not a multiple of lot size {inst.lot_size}"
        if intent.qty > inst.freeze_qty:
            return f"qty {intent.qty} exceeds freeze qty {inst.freeze_qty}"
        if mkt.last_price <= 0:
            return "no valid last price"
        if intent.order_type is OrderType.LIMIT:
            if intent.limit_price is None:
                return "limit order without limit price"
            dev = abs(intent.limit_price - mkt.last_price) / mkt.last_price
            if dev > self.limits.max_price_deviation_pct:
                return f"limit price deviates {dev:.2%} from last price (fat-finger guard)"
        return None

    def _evaluate_exit(self, intent: OrderIntent, pf: PortfolioView) -> RiskDecision:
        pos = pf.positions.get(intent.symbol, 0)
        if pos == 0:
            return self._reject(intent, "exit with no open position")
        if intent.side.sign == (1 if pos > 0 else -1):
            return self._reject(intent, "exit order would increase the position")
        if intent.qty > abs(pos):
            return self._reject(intent, "exit qty larger than position (would flip)")
        return RiskDecision(intent.intent_id, RiskVerdict.APPROVE, intent.qty, ("exit",))

    def _evaluate_entry(
        self, intent: OrderIntent, pf: PortfolioView, mkt: MarketView
    ) -> RiskDecision:
        lim = self.limits
        inst = mkt.instrument
        now = mkt.now

        if pf.kill_switch:
            return self._reject(intent, "kill switch active")
        if pf.drawdown_pct >= lim.max_total_drawdown_pct:
            return self._reject(intent, "max drawdown reached: strategy retired to research")
        if pf.week_net_pnl <= -lim.max_weekly_loss_pct * pf.capital:
            return self._reject(intent, "weekly loss limit reached")
        if pf.halted:
            return self._reject(intent, "trading halted for the session")
        if self.daily_loss_breached(pf):
            return RiskDecision(intent.intent_id, RiskVerdict.HALT, 0, ("daily loss limit hit",))

        t = now.time()
        if mkt.enforce_entry_window and (
            t < mkt.session.no_entry_before or t >= mkt.session.no_entry_after
        ):
            return self._reject(intent, f"outside entry window ({t:%H:%M})")

        if pf.positions.get(intent.symbol, 0) != 0:
            return self._reject(intent, "position already open in symbol (no pyramiding)")
        open_count = sum(1 for q in pf.positions.values() if q != 0)
        if open_count >= lim.max_open_positions:
            return self._reject(intent, "max open positions reached")

        if intent.stop_loss is None:
            if lim.require_stop_loss:
                return self._reject(intent, "stop loss required")
        else:
            wrong_side = (intent.side.sign > 0 and intent.stop_loss >= intent.ref_price) or (
                intent.side.sign < 0 and intent.stop_loss <= intent.ref_price
            )
            if wrong_side:
                return self._reject(intent, "stop loss on wrong side of entry")

        if pf.orders_last_minute >= lim.max_orders_per_minute:
            return self._reject(intent, "orders-per-minute cap")
        if pf.orders_today >= lim.max_orders_per_day:
            return self._reject(intent, "orders-per-day cap")
        if pf.entries_today >= lim.max_trades_per_day:
            return self._reject(intent, "max trades per day reached")

        if (
            pf.consecutive_losses >= lim.loss_streak_limit
            and pf.last_loss_ts is not None
            and now - pf.last_loss_ts < timedelta(minutes=lim.loss_streak_cooldown_min)
        ):
            return self._reject(intent, "loss-streak cooldown")

        # ---- sizing: cap by lots, risk per trade, gross exposure
        reasons: list[str] = []
        qty = intent.qty
        if inst.segment in (Segment.FUT, Segment.OPT):
            qty = min(qty, lim.max_position_lots * inst.lot_size)
            if qty < intent.qty:
                reasons.append("capped by max_position_lots")

        risk_unit = intent.risk_per_unit
        if math.isfinite(risk_unit) and risk_unit > 0:
            max_units = math.floor(lim.max_risk_per_trade_pct * pf.capital / risk_unit)
            max_qty = (max_units // inst.lot_size) * inst.lot_size
            if max_qty < qty:
                qty = max_qty
                reasons.append("resized by max_risk_per_trade")

        notional_room = lim.max_gross_notional - pf.gross_notional
        max_qty_notional = int(notional_room // (mkt.last_price * inst.lot_size)) * inst.lot_size
        if max_qty_notional < qty:
            qty = max(0, max_qty_notional)
            reasons.append("resized by max_gross_notional")

        if qty <= 0:
            return self._reject(intent, *reasons, "size rounds to zero lots under limits")

        # ---- edge must pay for costs several times over (ADR-0007)
        sized = replace(intent, qty=qty)
        cost = self._cost_fn(sized, inst)
        expected_gross = intent.expected_move * qty
        if expected_gross < lim.min_edge_to_cost * cost:
            return self._reject(
                intent,
                f"edge-to-cost {expected_gross:.0f} < {lim.min_edge_to_cost}x cost {cost:.0f}",
            )

        verdict = RiskVerdict.APPROVE if qty == intent.qty else RiskVerdict.RESIZE
        return RiskDecision(intent.intent_id, verdict, qty, tuple(reasons))
