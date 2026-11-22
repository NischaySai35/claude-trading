"""Simulated broker, used for backtests (fed bars) and paper trading (fed tick pseudo-bars).

Fill rules (deliberately conservative):
- Orders submitted at time T fill on the FIRST price update with ts >= T, at its open,
  plus slippage. A signal never fills at the close of the bar that produced it.
- Every entry immediately gets a resting stop-loss (and optional target): the
  "resting-SL invariant" (ADR-0008).
- If stop and target are both touched inside one bar, the STOP is assumed to fill first.
- A stop that gaps fills at the (worse) open, not at the stop price.
- LIMIT entries fill only if price trades through the limit within the first bar; else cancel.
"""
# REUSE-CHECKED: SimBroker|bracket|slippage across repo -> no existing code (new repo)

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime

from kitequant.config import MarketRules
from kitequant.core.types import (
    Bar,
    Fill,
    FillReason,
    Instrument,
    OrderIntent,
    OrderType,
    Side,
)
from kitequant.costs import CostModel


@dataclass(slots=True)
class _Pending:
    intent: OrderIntent
    submitted: datetime


@dataclass(slots=True)
class Bracket:
    symbol: str
    strategy_id: str
    intent_id: str
    direction: int
    qty: int
    stop: float
    target: float | None


class SimBroker:
    def __init__(
        self, costs: CostModel, rules: MarketRules, slippage_bps: float = 0.5, prefix: str = "SIM"
    ) -> None:
        self.costs = costs
        self.rules = rules
        self.slippage_bps = slippage_bps
        self._pending: list[_Pending] = []
        self.brackets: dict[str, Bracket] = {}
        self._ids = itertools.count(1)
        self._prefix = prefix

    # ----------------------------------------------------------------- orders
    def submit(self, intent: OrderIntent, now: datetime) -> None:
        self._pending.append(_Pending(intent, now))

    def has_pending(self, symbol: str) -> bool:
        return any(p.intent.symbol == symbol for p in self._pending)

    def cancel_all(self, symbol: str | None = None) -> None:
        self._pending = [
            p for p in self._pending if symbol is not None and p.intent.symbol != symbol
        ]

    def _slip(self, inst: Instrument, price: float, side: Side) -> float:
        adj = price * self.slippage_bps / 10_000 * side.sign
        return inst.round_price(price + adj)

    def _fill(
        self,
        inst: Instrument,
        intent_id: str,
        strategy_id: str,
        side: Side,
        qty: int,
        price: float,
        ts: datetime,
        reason: FillReason,
    ) -> Fill:
        cost = self.costs.leg(inst.segment, side, qty, price, ts.date())
        return Fill(
            fill_id=f"{self._prefix}-{next(self._ids)}",
            intent_id=intent_id,
            strategy_id=strategy_id,
            symbol=inst.symbol,
            side=side,
            qty=qty,
            price=price,
            ts=ts,
            costs=cost,
            reason=reason,
        )

    # ----------------------------------------------------------- price updates
    def on_bar(self, bar: Bar) -> list[Fill]:
        inst = self.rules.instrument(bar.symbol)
        fills: list[Fill] = []

        # 1) pending orders for this symbol
        still: list[_Pending] = []
        for p in self._pending:
            it = p.intent
            if it.symbol != bar.symbol or bar.ts < p.submitted:
                still.append(p)
                continue
            if it.order_type is OrderType.MARKET:
                px = self._slip(inst, bar.open, it.side)
            else:
                assert it.limit_price is not None
                touched = (
                    bar.low <= it.limit_price
                    if it.side is Side.BUY
                    else (bar.high >= it.limit_price)
                )
                if not touched:
                    continue  # unfilled limit: cancelled (IOC-like within one bar)
                better = min if it.side is Side.BUY else max
                px = inst.round_price(better(it.limit_price, bar.open))
            reason = FillReason.EXIT if it.is_exit else FillReason.ENTRY
            fills.append(
                self._fill(inst, it.intent_id, it.strategy_id, it.side, it.qty, px, bar.ts, reason)
            )
            if it.is_exit:
                self.brackets.pop(it.symbol, None)
            else:
                if it.stop_loss is None:
                    raise RuntimeError("entry without stop loss reached the broker")
                self.brackets[it.symbol] = Bracket(
                    it.symbol,
                    it.strategy_id,
                    it.intent_id,
                    it.side.sign,
                    it.qty,
                    it.stop_loss,
                    it.take_profit,
                )
        self._pending = still

        # 2) resting stop / target for this symbol
        br = self.brackets.get(bar.symbol)
        if br is not None:
            exit_side = Side.from_sign(-br.direction)
            if br.direction > 0:
                stop_hit = bar.low <= br.stop
                tgt_hit = br.target is not None and bar.high >= br.target
            else:
                stop_hit = bar.high >= br.stop
                tgt_hit = br.target is not None and bar.low <= br.target
            if stop_hit:
                gap_px = min(br.stop, bar.open) if br.direction > 0 else max(br.stop, bar.open)
                px = self._slip(inst, gap_px, exit_side)
                fills.append(
                    self._fill(
                        inst,
                        br.intent_id,
                        br.strategy_id,
                        exit_side,
                        br.qty,
                        px,
                        bar.ts,
                        FillReason.STOP,
                    )
                )
                del self.brackets[bar.symbol]
            elif tgt_hit:
                assert br.target is not None
                better = max if br.direction > 0 else min
                px = inst.round_price(better(br.target, bar.open))
                fills.append(
                    self._fill(
                        inst,
                        br.intent_id,
                        br.strategy_id,
                        exit_side,
                        br.qty,
                        px,
                        bar.ts,
                        FillReason.TARGET,
                    )
                )
                del self.brackets[bar.symbol]
        return fills

    def flatten(
        self,
        symbol: str,
        qty_signed: int,
        price: float,
        ts: datetime,
        strategy_id: str,
        reason: FillReason = FillReason.FLATTEN,
    ) -> Fill | None:
        """Immediately close a position at `price` (+ slippage). Cancels pending + bracket."""
        self.cancel_all(symbol)
        self.brackets.pop(symbol, None)
        if qty_signed == 0:
            return None
        inst = self.rules.instrument(symbol)
        side = Side.from_sign(-qty_signed)
        px = self._slip(inst, price, side)
        return self._fill(
            inst, f"flatten-{symbol}", strategy_id, side, abs(qty_signed), px, ts, reason
        )
