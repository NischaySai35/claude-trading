# REUSE-CHECKED: test_bars|test_metrics|test_config across repo -> none (new repo)
from __future__ import annotations

from datetime import time, timedelta
from pathlib import Path

import pytest

from kitequant.config import RiskLimits
from kitequant.core.types import Tick
from kitequant.data.bars import TickBarBuilder, read_bars_csv, resample, write_bars_csv
from kitequant.data.synthetic import generate_intraday
from kitequant.metrics import deflated_sharpe, max_drawdown, probabilistic_sharpe
from tests.conftest import t


def test_resample_1m_to_15m() -> None:
    bars = generate_intraday(days=1, seed=1)
    out = resample(bars, 15, time(9, 15))
    assert len(out) == 25
    first = out[0]
    assert first.ts == bars[0].ts and first.end == bars[14].end
    assert first.open == bars[0].open and first.close == bars[14].close
    assert first.high == max(b.high for b in bars[:15])
    assert first.low == min(b.low for b in bars[:15])


def test_csv_round_trip(tmp_path: Path) -> None:
    bars = generate_intraday(days=2, seed=2)
    p = tmp_path / "b.csv"
    write_bars_csv(p, bars)
    assert read_bars_csv(p) == bars


def test_tick_bar_builder() -> None:
    tb = TickBarBuilder(1)
    s = "NIFTY-FUT"
    assert tb.update(Tick(s, t(10, 0), 100.0, 1000)) is None
    assert tb.update(Tick(s, t(10, 0) + timedelta(seconds=20), 102.0, 1010)) is None
    assert tb.update(Tick(s, t(10, 0) + timedelta(seconds=40), 99.0, 1030)) is None
    done = tb.update(Tick(s, t(10, 1), 101.0, 1040))
    assert done is not None
    assert (done.open, done.high, done.low, done.close, done.volume) == (100, 102, 99, 99, 30)


def test_max_drawdown() -> None:
    mdd, pct = max_drawdown([100, 120, 90, 130, 100])
    assert mdd == 30 and pct == pytest.approx(30 / 120)  # worst % is 120 -> 90


def test_psr_and_dsr() -> None:
    good = [0.002 + 0.001 * ((i % 5) - 2) for i in range(250)]
    noise = [0.001 * ((i * 7919) % 11 - 5) for i in range(250)]
    assert probabilistic_sharpe(good) > 0.99
    assert probabilistic_sharpe(noise) < probabilistic_sharpe(good)
    assert deflated_sharpe(good, 100, 0.05) <= probabilistic_sharpe(good)


def test_limits_can_only_tighten(limits: RiskLimits) -> None:
    assert limits.tightened(max_daily_loss_pct=0.01).max_daily_loss_pct == 0.01
    with pytest.raises(ValueError):
        limits.tightened(max_daily_loss_pct=0.5)
    with pytest.raises(ValueError):
        limits.tightened(require_stop_loss=False)
    with pytest.raises(ValueError):
        limits.tightened(min_edge_to_cost=1.0)
    assert limits.tightened(loss_streak_cooldown_min=120).loss_streak_cooldown_min == 120
