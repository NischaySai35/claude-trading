"""VWAP mean-reversion (white-box). Fades a stretched intraday move back toward VWAP.

- Session VWAP is built from decision bars (typical price x volume). If the feed has no volume
  (index proxy), it falls back to an equal-weighted average (TWAP).
- Entry: after `start_after_min` minutes, if the close is more than `k` x (average bar range
  today) away from VWAP, fade it.
- Stop: `stop_pct` of price beyond entry. Target: VWAP. The trade is skipped unless the target is
  at least `min_rr` x the stop distance.
- At most `max_trades` per day.

A hypothesis to TEST, not a recommendation.
"""
# REUSE-CHECKED: vwap|mean reversion across repo -> none; uses the same Strategy protocol as ORB

from __future__ import annotations

from datetime import date, timedelta

from kitequant.core.timeutil import at
from kitequant.core.types import Bar, Signal
from kitequant.strategies.base import StrategyContext


class VwapReversion:
    def __init__(
        self,
        k: float = 2.0,
        stop_pct: float = 0.0012,
        min_rr: float = 1.5,
        start_after_min: int = 45,
        max_trades: int = 2,
    ) -> None:
        self.strategy_id = f"vwap_k{k:g}"
        self.k, self.stop_pct, self.min_rr = k, stop_pct, min_rr
        self.start_after_min, self.max_trades = start_after_min, max_trades
        self._pv = self._v = 0.0
        self._ranges: list[float] = []
        self._trades = 0

    def on_session_start(self, day: date) -> None:
        self._pv = self._v = 0.0
        self._ranges = []
        self._trades = 0

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        typical = (bar.high + bar.low + bar.close) / 3
        w = bar.volume if bar.volume > 0 else 1.0
        self._pv += typical * w
        self._v += w
        self._ranges.append(bar.high - bar.low)
        start = at(bar.ts.date(), ctx.session.open) + timedelta(minutes=self.start_after_min)
        if bar.end < start or ctx.position_qty != 0 or self._trades >= self.max_trades:
            return []
        vwap = self._pv / self._v
        avg_range = sum(self._ranges) / len(self._ranges)
        dev = bar.close - vwap
        if avg_range <= 0 or abs(dev) < self.k * avg_range:
            return []
        px = bar.close
        direction = -1 if dev > 0 else 1
        stop = px - direction * px * self.stop_pct
        if abs(vwap - px) < self.min_rr * abs(px - stop):
            return []
        self._trades += 1
        inst = ctx.instrument
        return [
            Signal(
                self.strategy_id,
                bar.symbol,
                bar.end,
                direction,
                px,
                inst.round_price(stop),
                inst.round_price(vwap),
                f"close {px:.1f} is {dev:+.1f} from VWAP {vwap:.1f}",
            )
        ]
