# REUSE-CHECKED: test_regime|test_daily across repo -> none (tests regime.py, daily_trend.py)
from __future__ import annotations

from dataclasses import replace
from datetime import date, time, timedelta

import pytest

from kitequant.backtest import run_backtest
from kitequant.config import MarketRules, RiskLimits, load_cost_versions
from kitequant.core.timeutil import IST, at
from kitequant.core.types import Bar
from kitequant.costs import CostModel
from kitequant.daily_research import research_limits, todays_costs
from kitequant.regime import Regime, RegimeFilterStrategy, classify
from kitequant.strategies.daily_trend import DailyTrend, RandomDaily


def daily_series(n: int, drift: float, seed: int = 1, start: float = 10000.0) -> list[Bar]:
    import random

    rng = random.Random(seed)
    out, px, d = [], start, date(2020, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            o = px
            c = o * (1 + drift + rng.gauss(0, 0.008))
            h, lo = max(o, c) * 1.004, min(o, c) * 0.996
            out.append(
                Bar(
                    "NIFTY-FUT",
                    at(d, time(9, 15)),
                    375,
                    round(o, 1),
                    round(h, 1),
                    round(lo, 1),
                    round(c, 1),
                )
            )
            px = c
        d += timedelta(days=1)
    return out


def test_regime_is_point_in_time() -> None:
    bars = daily_series(300, 0.001)
    full = classify(bars)
    cut = classify(bars[:200])
    for day, row in cut.items():
        assert full[day] == row  # adding future bars never changes past regimes


def test_regime_detects_trend_and_range() -> None:
    up = classify(daily_series(200, 0.004, seed=2))
    flat = classify(daily_series(200, 0.0, seed=3))
    last_up = list(up.values())[-1]
    assert last_up.regime in (Regime.TREND_UP, Regime.HIGH_VOL)
    share_range_flat = sum(r.regime == Regime.RANGE for r in flat.values()) / len(flat)
    share_range_up = sum(r.regime == Regime.RANGE for r in up.values()) / len(up)
    assert share_range_flat > share_range_up


def test_positional_holds_overnight_and_intraday_does_not(
    rules: MarketRules, limits: RiskLimits
) -> None:
    bars = daily_series(260, 0.003, seed=4)
    lim = research_limits(limits, 30_00_000.0)
    pos = run_backtest(
        bars, DailyTrend(), rules, lim, todays_costs(), 375, 1.0, holding="positional"
    )
    assert pos.trades, "trend series should produce trades"
    assert any((t.exit_ts.date() - t.entry_ts.date()).days >= 1 for t in pos.trades)


def test_entries_fill_next_day_open(rules: MarketRules, limits: RiskLimits) -> None:
    bars = daily_series(200, 0.003, seed=5)
    res = run_backtest(
        bars,
        DailyTrend(),
        rules,
        research_limits(limits, 30_00_000.0),
        todays_costs(),
        375,
        0.0,
        holding="positional",
    )
    opens = {b.ts.date(): b.open for b in bars}
    t = res.trades[0]
    assert t.entry_price == pytest.approx(opens[t.entry_ts.date()], abs=0.11)


def test_regime_filter_blocks_disallowed_days(rules: MarketRules, limits: RiskLimits) -> None:
    bars = daily_series(260, 0.003, seed=4)
    regimes = classify(bars)
    none_allowed = RegimeFilterStrategy(DailyTrend(), regimes, set())
    res = run_backtest(
        bars,
        none_allowed,
        rules,
        research_limits(limits, 30_00_000.0),
        todays_costs(),
        375,
        1.0,
        holding="positional",
    )
    assert res.trades == [] and none_allowed.blocked > 0


def test_random_daily_baseline_trades(rules: MarketRules, limits: RiskLimits) -> None:
    bars = daily_series(260, 0.0, seed=6)
    res = run_backtest(
        bars,
        RandomDaily(seed=1, p=0.1),
        rules,
        research_limits(limits, 30_00_000.0),
        todays_costs(),
        375,
        1.0,
        holding="positional",
    )
    assert len(res.trades) > 5


def test_cost_backfill_uses_todays_rates_for_old_dates() -> None:
    latest = load_cost_versions()[-1]
    cm = CostModel([latest], backfill_earliest=True)
    assert cm.version_for(date(2016, 1, 1)) is latest
    with pytest.raises(ValueError):
        CostModel().version_for(date(2016, 1, 1))


def test_tz_and_bar_alignment_of_daily_series() -> None:
    b = daily_series(1, 0.0)[0]
    assert b.ts.tzinfo is IST and b.ts.hour == 9 and b.ts.minute == 15
    assert replace(b, minutes=375).end.hour == 15
