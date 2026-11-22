"""The trading engine. ONE class for backtest and paper (and later live); only the feed and the
broker change (principle P5).

Per base bar (or tick pseudo-bar):
  1. broker processes resting orders  -> fills -> portfolio
  2. mark-to-market
  3. safety: kill switch, daily-loss HALT (sticky), end-of-day flatten
  4. aggregate into decision bars -> strategy -> signals -> intents -> RiskKernel -> broker
"""
# REUSE-CHECKED: Engine|on_bar|flatten across repo -> no existing code (new repo)

from __future__ import annotations

import itertools
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta

from kitequant.config import MarketRules
from kitequant.core.eventlog import EventLog
from kitequant.core.types import (
    Bar,
    ContextGate,
    Fill,
    FillReason,
    Instrument,
    OrderIntent,
    OrderType,
    RiskVerdict,
    Segment,
    Side,
    Signal,
    Tick,
)
from kitequant.data.bars import BarAggregator
from kitequant.execution.sim_broker import SimBroker
from kitequant.portfolio import Portfolio
from kitequant.risk import MarketView, PortfolioView, RiskKernel
from kitequant.strategies.base import Strategy, StrategyContext


class Engine:
    def __init__(
        self,
        strategy: Strategy,
        broker: SimBroker,
        risk: RiskKernel,
        portfolio: Portfolio,
        rules: MarketRules,
        decision_minutes: int = 15,
        event_log: EventLog | None = None,
        kill_switch: Callable[[], bool] = lambda: False,
        gate: Callable[[], ContextGate | None] | None = None,
        holding: str = "intraday",
    ) -> None:
        if holding not in ("intraday", "positional"):
            raise ValueError("holding must be 'intraday' or 'positional'")
        self.holding = holding
        self.strategy = strategy
        self.broker = broker
        self.risk = risk
        self.portfolio = portfolio
        self.rules = rules
        self.log = event_log or EventLog(None)
        self.kill_switch = kill_switch
        self.gate = gate
        self.aggregator = BarAggregator(decision_minutes, rules.session.open)
        self.halted = False
        self.current_day: date | None = None
        self.last_price: dict[str, float] = {}
        self.order_times: deque[datetime] = deque()
        self.orders_today = 0
        self.entries_today = 0
        self.rejections: Counter[str] = Counter()
        self.signals_seen = 0
        self._intent_ids = itertools.count(1)
        self._stops: dict[str, float] = {}

    # ------------------------------------------------------------ day rollover
    def _roll_day(self, ts: datetime) -> None:
        day = ts.date()
        if self.current_day == day:
            return
        if self.portfolio.positions and self.holding == "intraday":
            # Should never happen for intraday (we flatten at cutoff); data-end safety net.
            self.log.write("warning", ts, {"msg": "positions open at day roll; flattening"})
            self.flatten_all(ts, FillReason.FLATTEN)
        self.current_day = day
        self.halted = False
        self.orders_today = 0
        self.entries_today = 0
        self.order_times.clear()
        self.portfolio.start_day(day)
        self.strategy.on_session_start(day)
        self.log.write("session_start", ts, {"day": day})

    # --------------------------------------------------------------- plumbing
    def _apply_fills(self, fills: list[Fill]) -> None:
        for f in fills:
            stop = self._stops.get(f.symbol) if f.reason is FillReason.ENTRY else None
            trade = self.portfolio.apply_fill(f, stop_loss=stop)
            self.log.write("fill", f.ts, f)
            if trade is not None:
                self._stops.pop(f.symbol, None)
                self.log.write("trade", f.ts, trade)

    def _count_order(self, now: datetime, n: int = 1) -> None:
        for _ in range(n):
            self.order_times.append(now)
        self.orders_today += n

    def _orders_last_minute(self, now: datetime) -> int:
        while self.order_times and now - self.order_times[0] > timedelta(minutes=1):
            self.order_times.popleft()
        return len(self.order_times)

    def portfolio_view(self, now: datetime) -> PortfolioView:
        return PortfolioView(
            capital=self.portfolio.capital,
            day_net_pnl=self.portfolio.day_net_pnl(),
            positions=self.portfolio.signed_positions(),
            gross_notional=self.portfolio.gross_notional(),
            orders_last_minute=self._orders_last_minute(now),
            orders_today=self.orders_today,
            consecutive_losses=self.portfolio.consecutive_losses,
            last_loss_ts=self.portfolio.last_loss_ts,
            halted=self.halted,
            kill_switch=self.kill_switch(),
            week_net_pnl=self.portfolio.week_net_pnl(),
            drawdown_pct=self.portfolio.drawdown_pct(),
            entries_today=self.entries_today,
        )

    def flatten_all(self, now: datetime, reason: FillReason) -> None:
        for sym, pos in list(self.portfolio.positions.items()):
            px = self.last_price.get(sym, pos.last_price)
            fill = self.broker.flatten(sym, pos.qty, px, now, pos.strategy_id, reason)
            if fill is not None:
                self._count_order(now)
                self._apply_fills([fill])
        self.broker.cancel_all()

    # ------------------------------------------------------------- main entry
    def on_tick(self, tick: Tick) -> None:
        """Paper/live: let resting orders react to every tick."""
        self._roll_day(tick.ts)
        pseudo = Bar(tick.symbol, tick.ts, 0, tick.ltp, tick.ltp, tick.ltp, tick.ltp)
        self._apply_fills(self.broker.on_bar(pseudo))
        self.last_price[tick.symbol] = tick.ltp
        self.portfolio.mark(tick.symbol, tick.ltp)
        self._safety(tick.ts)

    def on_bar(self, bar: Bar, *, broker_fills: bool = True) -> None:
        """Backtest: broker_fills=True. Paper: ticks already hit the broker -> False."""
        self._roll_day(bar.ts)
        if broker_fills:
            self._apply_fills(self.broker.on_bar(bar))
        self.last_price[bar.symbol] = bar.close
        self.portfolio.mark(bar.symbol, bar.close)
        now = bar.end
        if not self._safety(now):
            return
        for dbar in self.aggregator.update(bar):
            self._on_decision_bar(dbar)

    def _safety(self, now: datetime) -> bool:
        """Returns False if no new decisions may be taken."""
        if self.kill_switch():
            if self.portfolio.positions:
                self.log.write("kill_switch", now, {"action": "flatten_all"})
                self.flatten_all(now, FillReason.FLATTEN)
            return False
        if not self.halted and self.risk.daily_loss_breached(self.portfolio_view(now)):
            self.halted = True
            self.log.write(
                "halt", now, {"reason": "daily loss limit", "day_pnl": self.portfolio.day_net_pnl()}
            )
            self.flatten_all(now, FillReason.FLATTEN)
        if self.holding == "intraday" and now.time() >= self.rules.session.flatten_at:
            if self.portfolio.positions:
                self.flatten_all(now, FillReason.FLATTEN)
            return False
        return not self.halted

    # --------------------------------------------------------------- decisions
    def _initial_qty(self, inst: Instrument, price: float) -> int:
        """Starting size before the risk kernel resizes it down.
        Derivatives: max lots. Cash equity: as many shares as capital allows (no leverage)."""
        lim = self.risk.limits
        if inst.segment in (Segment.FUT, Segment.OPT):
            return inst.lot_size * lim.max_position_lots
        budget = min(lim.capital, lim.max_gross_notional)
        return max(inst.lot_size, int(budget // price) // inst.lot_size * inst.lot_size)

    def _on_decision_bar(self, bar: Bar) -> None:
        inst = self.rules.instrument(bar.symbol)
        pos_qty = self.portfolio.signed_positions().get(bar.symbol, 0)
        ctx = StrategyContext(bar.end, pos_qty, inst, self.rules.session)
        for sig in self.strategy.on_bar(bar, ctx):
            self.signals_seen += 1
            self.log.write("signal", bar.end, sig)
            self._handle_signal(sig, bar.end, pos_qty)

    def _handle_signal(self, sig: Signal, now: datetime, pos_qty: int) -> None:
        inst = self.rules.instrument(sig.symbol)
        if self.broker.has_pending(sig.symbol):
            return
        if sig.direction == 0 or (pos_qty != 0 and (pos_qty > 0) != (sig.direction > 0)):
            if pos_qty == 0:
                return
            intent = OrderIntent(
                intent_id=f"I{next(self._intent_ids)}",
                strategy_id=sig.strategy_id,
                symbol=sig.symbol,
                side=Side.from_sign(-pos_qty),
                qty=abs(pos_qty),
                order_type=OrderType.MARKET,
                ts=now,
                ref_price=sig.ref_price,
                is_exit=True,
                reason=sig.reason,
            )
        elif pos_qty != 0:
            return  # already positioned in the signal direction
        else:
            intent = OrderIntent(
                intent_id=f"I{next(self._intent_ids)}",
                strategy_id=sig.strategy_id,
                symbol=sig.symbol,
                side=Side.from_sign(sig.direction),
                qty=self._initial_qty(inst, sig.ref_price),
                order_type=OrderType.MARKET,
                ts=now,
                ref_price=sig.ref_price,
                stop_loss=sig.stop,
                take_profit=sig.target,
                reason=sig.reason,
            )

        if not intent.is_exit and self.gate is not None:
            g = self.gate()
            if g is not None:
                if g.do_not_trade:
                    self.rejections[f"{g.source or 'context'}: do not trade"] += 1
                    self.log.write("gate", now, {"intent": intent, "gate": g})
                    return
                mult = max(0.0, min(1.0, g.size_multiplier))
                scaled = int(intent.qty * mult) // inst.lot_size * inst.lot_size
                if scaled <= 0:
                    self.rejections[f"{g.source or 'context'}: size reduced to zero"] += 1
                    self.log.write("gate", now, {"intent": intent, "gate": g})
                    return
                intent = replace(intent, qty=scaled)

        mkt = MarketView(
            now,
            self.last_price.get(sig.symbol, sig.ref_price),
            inst,
            self.rules.session,
            enforce_entry_window=self.holding == "intraday",
        )
        decision = self.risk.evaluate(intent, self.portfolio_view(now), mkt)
        self.log.write("risk", now, {"intent": intent, "decision": decision})
        if decision.verdict is RiskVerdict.HALT:
            self.halted = True
            self.flatten_all(now, FillReason.FLATTEN)
            return
        if not decision.allowed:
            self.rejections[decision.reasons[-1] if decision.reasons else "rejected"] += 1
            return
        approved = replace(intent, qty=decision.approved_qty)
        if not approved.is_exit and approved.stop_loss is not None:
            self._stops[approved.symbol] = approved.stop_loss
        self.broker.submit(approved, now)
        self._count_order(now, 1 if approved.is_exit else 2)  # entry + resting SL
        if not approved.is_exit:
            self.entries_today += 1
