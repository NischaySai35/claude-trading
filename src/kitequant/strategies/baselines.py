"""Baselines every strategy must beat (decision 8 in docs/03).

- RandomEntry: one trade per day at a random entry-window bar in a random direction, with the
  same stop/target geometry as the strategy under test. Run it many times with different
  seeds; the strategy must beat the 95th percentile.
- MovingAverageCross: a simple rule baseline that any ML model must beat.
"""
# REUSE-CHECKED: RandomEntry|MovingAverageCross|baseline across repo -> none (new repo)

from __future__ import annotations

import random
from collections import deque
from datetime import date

from kitequant.core.types import Bar, Signal
from kitequant.strategies.base import StrategyContext


def _bracket(px: float, direction: int, stop_pct: float, rr: float) -> tuple[float, float]:
    risk = px * stop_pct
    return px - direction * risk, px + direction * rr * risk


class RandomEntry:
    def __init__(
        self, seed: int, stop_pct: float = 0.0012, rr: float = 2.0, trade_prob: float = 1.0
    ) -> None:
        self.strategy_id = f"random_s{seed}"
        self._rng = random.Random(seed)
        self.stop_pct = stop_pct
        self.rr = rr
        self.trade_prob = trade_prob
        self._entry_index = -1
        self._bar_index = 0
        self._traded = False

    def on_session_start(self, day: date) -> None:
        self._traded = False
        self._bar_index = 0
        # Pick the entry bar among the first 20 eligible decision bars.
        self._entry_index = (
            self._rng.randrange(0, 20) if self._rng.random() < self.trade_prob else -1
        )

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        t = bar.end.time()
        if t < ctx.session.no_entry_before or t >= ctx.session.no_entry_after:
            return []
        idx = self._bar_index
        self._bar_index += 1
        if self._traded or ctx.position_qty != 0 or idx != self._entry_index:
            return []
        self._traded = True
        direction = self._rng.choice((1, -1))
        stop, target = _bracket(bar.close, direction, self.stop_pct, self.rr)
        inst = ctx.instrument
        return [
            Signal(
                self.strategy_id,
                bar.symbol,
                bar.end,
                direction,
                bar.close,
                inst.round_price(stop),
                inst.round_price(target),
                "random",
            )
        ]


class MovingAverageCross:
    def __init__(
        self, fast: int = 5, slow: int = 20, stop_pct: float = 0.0012, rr: float = 2.0
    ) -> None:
        if fast >= slow:
            raise ValueError("fast must be < slow")
        self.strategy_id = f"macross_{fast}_{slow}"
        self.fast, self.slow = fast, slow
        self.stop_pct, self.rr = stop_pct, rr
        self._closes: deque[float] = deque(maxlen=slow)
        self._prev_diff: float | None = None

    def on_session_start(self, day: date) -> None:
        pass  # MAs carry across days on purpose

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self._closes.append(bar.close)
        if len(self._closes) < self.slow:
            return []
        closes = list(self._closes)
        diff = sum(closes[-self.fast :]) / self.fast - sum(closes) / self.slow
        prev, self._prev_diff = self._prev_diff, diff
        if prev is None or ctx.position_qty != 0:
            return []
        if prev <= 0 < diff:
            direction = 1
        elif prev >= 0 > diff:
            direction = -1
        else:
            return []
        stop, target = _bracket(bar.close, direction, self.stop_pct, self.rr)
        inst = ctx.instrument
        return [
            Signal(
                self.strategy_id,
                bar.symbol,
                bar.end,
                direction,
                bar.close,
                inst.round_price(stop),
                inst.round_price(target),
                "ma cross",
            )
        ]
