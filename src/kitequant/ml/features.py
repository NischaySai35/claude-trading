"""Point-in-time features for meta-labelling. ONE implementation is used in research AND live.

`FeatureTracker.update(bar)` must be called with every completed decision bar, in order.
`features(signal)` uses only data up to and including that bar, so nothing from the future
leaks in. Every feature is signed by the trade direction where that makes sense, so "positive"
means "in favour of the trade".
"""
# REUSE-CHECKED: features|FeatureTracker across repo -> none (VWAP logic in strategies/vwap.py
# is strategy-internal; this tracker is the shared ML feature source)

from __future__ import annotations

import math
from collections import deque
from datetime import date, datetime

from kitequant.core.types import Bar, Signal

FEATURE_NAMES = (
    "dir",
    "tod",
    "dow",
    "gap",
    "or_width",
    "break_strength",
    "day_move",
    "vwap_dev",
    "bar_range",
    "prev_ret",
    "prev_range",
    "vol5",
    "trend20",
    "stop_dist",
    "target_dist",
)


class FeatureTracker:
    def __init__(self, range_bars: int = 1) -> None:
        self.range_bars = range_bars
        self._day: date | None = None
        self._daily: deque[tuple[float, float, float]] = deque(maxlen=30)  # (high, low, close)
        self._reset_day()

    def _reset_day(self) -> None:
        self._open = math.nan
        self._hi = -math.inf
        self._lo = math.inf
        self._close = math.nan
        self._or_hi = -math.inf
        self._or_lo = math.inf
        self._n = 0
        self._pv = 0.0
        self._v = 0.0
        self._first_ts: datetime | None = None
        self._minutes_since_open = 0.0

    def update(self, bar: Bar) -> None:
        d = bar.ts.date()
        if d != self._day:
            if self._day is not None and self._n > 0:
                self._daily.append((self._hi, self._lo, self._close))
            self._day = d
            self._reset_day()
            self._open = bar.open
            self._first_ts = bar.ts
        self._n += 1
        self._hi = max(self._hi, bar.high)
        self._lo = min(self._lo, bar.low)
        self._close = bar.close
        if self._n <= self.range_bars:
            self._or_hi = max(self._or_hi, bar.high)
            self._or_lo = min(self._or_lo, bar.low)
        w = bar.volume if bar.volume > 0 else 1.0
        self._pv += (bar.high + bar.low + bar.close) / 3 * w
        self._v += w
        self._last_bar = bar
        assert self._first_ts is not None
        self._minutes_since_open = (bar.end - self._first_ts).total_seconds() / 60

    def features(self, sig: Signal) -> dict[str, float]:
        bar = self._last_bar
        px = bar.close
        s = 1.0 if sig.direction > 0 else -1.0
        closes = [c for _, _, c in self._daily]
        prev_close = closes[-1] if closes else math.nan
        rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        last5 = rets[-5:]
        vol5 = (
            math.sqrt(sum((r - sum(last5) / len(last5)) ** 2 for r in last5) / (len(last5) - 1))
            if len(last5) >= 2
            else math.nan
        )
        ma20 = sum(closes[-20:]) / len(closes[-20:]) if len(closes) >= 5 else math.nan
        or_w = self._or_hi - self._or_lo
        if s > 0:
            brk = (px - self._or_hi) / or_w if or_w > 0 else 0.0
        else:
            brk = (self._or_lo - px) / or_w if or_w > 0 else 0.0
        prev = self._daily[-1] if self._daily else None
        vwap = self._pv / self._v if self._v else px
        return {
            "dir": s,
            "tod": self._minutes_since_open / 375.0,
            "dow": float(bar.ts.weekday()),
            "gap": (self._open / prev_close - 1) * s if prev_close == prev_close else math.nan,
            "or_width": or_w / px,
            "break_strength": brk,
            "day_move": (px / self._open - 1) * s,
            "vwap_dev": (px / vwap - 1) * s,
            "bar_range": (bar.high - bar.low) / px,
            "prev_ret": (rets[-1] * s) if rets else math.nan,
            "prev_range": ((prev[0] - prev[1]) / prev[2]) if prev else math.nan,
            "vol5": vol5,
            "trend20": (px / ma20 - 1) * s if ma20 == ma20 else math.nan,
            "stop_dist": abs(px - sig.stop) / px if sig.stop is not None else math.nan,
            "target_dist": abs(sig.target - px) / px if sig.target is not None else math.nan,
        }

    def vector(self, sig: Signal) -> list[float]:
        f = self.features(sig)
        return [f[n] for n in FEATURE_NAMES]
