"""Daily trend following (positional, white-box). Holds for days, not minutes.

Why: NIFTY's typical daily range is 150-300 points. Against a ~15-point round-trip cost, a
multi-day trend trade's charges are a small fraction of the expected move. Intraday they were
70-80% of gross wins (docs/07 section 7).

Rules (Donchian / turtle-style, fixed in advance, NOT tuned on the test data):
- Entry: daily close above the highest high of the last `entry_n` days -> long; below the
  lowest low -> short (unless long_only).
- Stop: `stop_atr` x ATR(14) from entry. Target: `rr` x stop distance.
- Exit early: close crosses the `exit_n`-day channel the other way, or after `max_hold` days.
Decisions use the daily close; orders fill at the NEXT day's open (no look-ahead).
"""
# REUSE-CHECKED: daily trend|donchian|atr across repo -> none (orb/vwap/macross are intraday)

from __future__ import annotations

from collections import deque
from datetime import date

from kitequant.core.types import Bar, Signal
from kitequant.strategies.base import StrategyContext


class DailyTrend:
    def __init__(
        self,
        entry_n: int = 20,
        exit_n: int = 10,
        stop_atr: float = 2.0,
        rr: float = 3.0,
        max_hold: int = 30,
        long_only: bool = False,
    ) -> None:
        self.strategy_id = f"dtrend{entry_n}_{exit_n}_a{stop_atr:g}_rr{rr:g}" + (
            "_long" if long_only else ""
        )
        self.entry_n, self.exit_n = entry_n, exit_n
        self.stop_atr, self.rr, self.max_hold = stop_atr, rr, max_hold
        self.long_only = long_only
        n = max(entry_n, exit_n, 15) + 1
        self._bars: deque[Bar] = deque(maxlen=n)
        self._held = 0

    def on_session_start(self, day: date) -> None:
        pass

    def _atr(self, bars: list[Bar], n: int = 14) -> float:
        trs = []
        for i in range(len(bars) - n, len(bars)):
            prev = bars[i - 1].close
            b = bars[i]
            trs.append(max(b.high - b.low, abs(b.high - prev), abs(b.low - prev)))
        return sum(trs) / len(trs)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        hist = list(self._bars)  # strictly before this bar
        self._bars.append(bar)
        if len(hist) < max(self.entry_n, self.exit_n, 15):
            return []
        px = bar.close
        inst = ctx.instrument
        if ctx.position_qty != 0:
            self._held += 1
            exit_hi = max(b.high for b in hist[-self.exit_n :])
            exit_lo = min(b.low for b in hist[-self.exit_n :])
            long_pos = ctx.position_qty > 0
            if (
                (long_pos and px < exit_lo)
                or (not long_pos and px > exit_hi)
                or self._held >= self.max_hold
            ):
                return [
                    Signal(
                        self.strategy_id,
                        bar.symbol,
                        bar.end,
                        0,
                        px,
                        reason="channel exit / max hold",
                    )
                ]
            return []
        self._held = 0
        hi = max(b.high for b in hist[-self.entry_n :])
        lo = min(b.low for b in hist[-self.entry_n :])
        atr = self._atr([*hist, bar])
        if px > hi:
            d = 1
        elif px < lo and not self.long_only:
            d = -1
        else:
            return []
        stop = px - d * self.stop_atr * atr
        target = px + d * self.rr * self.stop_atr * atr
        return [
            Signal(
                self.strategy_id,
                bar.symbol,
                bar.end,
                d,
                px,
                inst.round_price(stop),
                inst.round_price(target),
                f"{self.entry_n}d breakout, ATR {atr:.0f}",
            )
        ]


class RandomDaily(DailyTrend):
    """Baseline: same stops/targets/exits as DailyTrend, but entries on random days in a
    random direction, with probability `p` per flat day. Tests whether the *entry* has an edge."""

    def __init__(self, seed: int, p: float, **kw: object) -> None:
        import random

        super().__init__(**kw)  # type: ignore[arg-type]
        self.strategy_id = f"random_daily_s{seed}"
        self._rng = random.Random(seed)
        self._p = p

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        hist = list(self._bars)
        if ctx.position_qty != 0 or len(hist) < max(self.entry_n, self.exit_n, 15):
            return super().on_bar(bar, ctx)
        self._bars.append(bar)
        self._held = 0
        if self._rng.random() >= self._p:
            return []
        d = -1 if (self._rng.random() < 0.5 and not self.long_only) else 1
        atr = self._atr([*hist, bar])
        px = bar.close
        inst = ctx.instrument
        stop = px - d * self.stop_atr * atr
        target = px + d * self.rr * self.stop_atr * atr
        return [
            Signal(
                self.strategy_id,
                bar.symbol,
                bar.end,
                d,
                px,
                inst.round_price(stop),
                inst.round_price(target),
                "random",
            )
        ]
