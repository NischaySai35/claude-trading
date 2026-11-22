"""Opening Range Breakout (white-box, rule-based).

- Opening range = high/low of the first `range_minutes` after the open.
- First decision-bar CLOSE above the range high -> long; below the range low -> short.
- Stop = the other side of the range, but no wider than `max_stop_pct` of price.
- Target = entry + rr x risk. At most one trade per day. The engine flattens at the cutoff.

This is a baseline hypothesis to TEST, not a recommended strategy.
"""
# REUSE-CHECKED: OpeningRangeBreakout|orb across repo -> no existing code (new repo)

from __future__ import annotations

from datetime import date, timedelta

from kitequant.core.timeutil import at
from kitequant.core.types import Bar, Signal
from kitequant.strategies.base import StrategyContext


class OpeningRangeBreakout:
    def __init__(
        self, range_minutes: int = 15, rr: float = 2.0, max_stop_pct: float = 0.0012
    ) -> None:
        self.strategy_id = f"orb{range_minutes}_rr{rr:g}"
        self.range_minutes = range_minutes
        self.rr = rr
        self.max_stop_pct = max_stop_pct
        self._hi: float | None = None
        self._lo: float | None = None
        self._traded = False

    def on_session_start(self, day: date) -> None:
        self._hi = self._lo = None
        self._traded = False

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        range_end = at(bar.ts.date(), ctx.session.open) + timedelta(minutes=self.range_minutes)
        if bar.end <= range_end:
            self._hi = bar.high if self._hi is None else max(self._hi, bar.high)
            self._lo = bar.low if self._lo is None else min(self._lo, bar.low)
            return []
        if self._traded or ctx.position_qty != 0 or self._hi is None or self._lo is None:
            return []

        px = bar.close
        max_stop = px * self.max_stop_pct
        inst = ctx.instrument
        if px > self._hi:
            stop = inst.round_price(max(self._lo, px - max_stop))
            target = inst.round_price(px + self.rr * (px - stop))
            direction = 1
        elif px < self._lo:
            stop = inst.round_price(min(self._hi, px + max_stop))
            target = inst.round_price(px - self.rr * (stop - px))
            direction = -1
        else:
            return []
        self._traded = True
        return [
            Signal(
                strategy_id=self.strategy_id,
                symbol=bar.symbol,
                ts=bar.end,
                direction=direction,
                ref_price=px,
                stop=stop,
                target=target,
                reason=f"close {px} broke range [{self._lo}, {self._hi}]",
            )
        ]
