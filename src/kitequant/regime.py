"""Market regime detector: a free, deterministic "market mood" reader.

For each trading day it uses ONLY data up to the previous close (known before the open):
- trend efficiency (Kaufman ER, 20d): 1 = straight-line trend, 0 = pure chop
- direction: close vs its 50-day average
- volatility: India VIX percentile over the last ~1 year (fallback: realised-vol percentile)

Labels: TREND_UP, TREND_DOWN, RANGE, HIGH_VOL, NEUTRAL.
Strategies declare which regimes they are allowed in (RegimeFilterStrategy). A regime gate is a
hypothesis: it must improve out-of-sample results or it gets removed (docs/03, decision 2).
"""
# REUSE-CHECKED: regime|efficiency ratio|vix percentile across repo -> none (ml/features has
# per-signal vol; this is the daily regime classifier + strategy gate)

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from kitequant.core.types import Bar, Signal
from kitequant.strategies.base import Strategy, StrategyContext


class Regime(StrEnum):
    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGE = "RANGE"
    HIGH_VOL = "HIGH_VOL"
    NEUTRAL = "NEUTRAL"


@dataclass(frozen=True, slots=True)
class RegimeRow:
    day: date
    regime: Regime
    efficiency: float
    vol_pct: float  # percentile 0..1 of VIX (or realised vol)
    above_ma50: bool


def _pct_rank(window: Sequence[float], x: float) -> float:
    return sum(1 for v in window if v <= x) / len(window) if window else 0.5


def classify(
    daily: Sequence[Bar],
    vix: Sequence[Bar] | None = None,
    er_len: int = 20,
    ma_len: int = 50,
    vol_window: int = 250,
    trend_er: float = 0.30,
    range_er: float = 0.15,
    high_vol_pct: float = 0.85,
) -> dict[date, RegimeRow]:
    """Regime for day i is computed from bars [0..i-1] only (point in time)."""
    closes = [b.close for b in daily]
    vix_by_day = {b.ts.date(): b.close for b in (vix or [])}
    out: dict[date, RegimeRow] = {}
    rv_hist: list[float] = []
    vix_hist: list[float] = []
    for i in range(len(daily)):
        day = daily[i].ts.date()
        if i < max(er_len, ma_len) + 1:
            continue
        past = closes[:i]  # up to yesterday's close
        change = abs(past[-1] - past[-1 - er_len])
        path = sum(abs(past[j] - past[j - 1]) for j in range(len(past) - er_len, len(past)))
        er = change / path if path > 0 else 0.0
        ma = sum(past[-ma_len:]) / ma_len
        rets = [past[j] / past[j - 1] - 1 for j in range(len(past) - 20, len(past))]
        mean = sum(rets) / len(rets)
        rv = (sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5
        rv_hist.append(rv)
        prev_day = daily[i - 1].ts.date()
        if prev_day in vix_by_day:
            vix_hist.append(vix_by_day[prev_day])
            vol_pct = _pct_rank(vix_hist[-vol_window:], vix_hist[-1])
        else:
            vol_pct = _pct_rank(rv_hist[-vol_window:], rv)
        up = past[-1] > ma
        if vol_pct >= high_vol_pct:
            reg = Regime.HIGH_VOL
        elif er >= trend_er:
            reg = Regime.TREND_UP if up else Regime.TREND_DOWN
        elif er <= range_er:
            reg = Regime.RANGE
        else:
            reg = Regime.NEUTRAL
        out[day] = RegimeRow(day, reg, er, vol_pct, up)
    return out


class RegimeFilterStrategy:
    """Lets entry signals through only on days whose (pre-open) regime is allowed."""

    def __init__(
        self, primary: Strategy, regimes: dict[date, RegimeRow], allowed: set[Regime]
    ) -> None:
        self.primary = primary
        self.regimes = regimes
        self.allowed = allowed
        self.strategy_id = f"{primary.strategy_id}+regime[{','.join(sorted(allowed))}]"
        self.blocked = 0

    def on_session_start(self, day: date) -> None:
        self.primary.on_session_start(day)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        sigs = self.primary.on_bar(bar, ctx)
        row = self.regimes.get(bar.ts.date())
        ok = row is not None and row.regime in self.allowed
        out = []
        for s in sigs:
            if s.direction == 0 or ok:
                out.append(s)
            else:
                self.blocked += 1
        return out


def regime_summary(rows: dict[date, RegimeRow]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows.values():
        counts[r.regime.value] = counts.get(r.regime.value, 0) + 1
    return counts
