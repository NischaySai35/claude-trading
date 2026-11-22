# REUSE-CHECKED: test_profile|test_ml across repo -> none (new tests for profile/ml/vwap)
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from kitequant.backtest import run_backtest
from kitequant.config import MarketRules, RiskLimits
from kitequant.costs import CostModel
from kitequant.data.synthetic import generate_intraday
from kitequant.ml.features import FEATURE_NAMES, FeatureTracker
from kitequant.ml.meta import MetaFilterStrategy, MetaModel, RecordingStrategy
from kitequant.ml.winrate import collect, threshold_table, walk_forward
from kitequant.profile import (
    Profile,
    ProfileError,
    load_profile,
    profile_from_dict,
    save_profile,
)
from kitequant.strategies.orb import OpeningRangeBreakout
from kitequant.strategies.vwap import VwapReversion


def test_profile_requires_compulsory_fields() -> None:
    with pytest.raises(ProfileError, match="compulsory"):
        profile_from_dict({"capital": 100000})


def test_profile_guardrails(rules: MarketRules) -> None:
    ok = Profile(instrument="NIFTY-FUT", capital=250000)
    assert ok.validate(rules) == []
    for bad in (
        {"risk_per_trade_pct": 50.0},  # the "50% risk" case
        {"daily_loss_pct": 20.0},
        {"timeframe_min": 2},
        {"mode": "live"},
        {"instrument": "NOPE"},
        {"min_edge_to_cost": 1.0},
    ):
        with pytest.raises(ProfileError):
            replace(ok, **bad).validate(rules)  # type: ignore[arg-type]


def test_profile_warns_on_fast_timeframe(rules: MarketRules) -> None:
    w = Profile(instrument="NIFTY-FUT", capital=250000, timeframe_min=1).validate(rules)
    assert any("charges" in x for x in w)


def test_profile_round_trip_and_never_saves_invalid(tmp_path: Path, rules: MarketRules) -> None:
    p = Profile(instrument="NIFTY-FUT", capital=300000, risk_per_trade_pct=0.5)
    f = tmp_path / "profile.yaml"
    save_profile(p, f, rules)
    assert load_profile(f, rules) == p
    with pytest.raises(ProfileError):
        save_profile(replace(p, risk_per_trade_pct=10.0), f, rules)
    assert load_profile(f, rules) == p  # file unchanged


def test_profile_applies_to_risk_limits(limits: RiskLimits) -> None:
    lim = Profile(
        instrument="NIFTY-FUT", capital=500000, risk_per_trade_pct=0.5, max_trades_per_day=2
    ).risk_limits(limits)
    assert lim.capital == 500000 and lim.max_risk_per_trade_pct == 0.005
    assert lim.max_trades_per_day == 2


def test_max_trades_per_day_enforced(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    lim = replace(limits, max_trades_per_day=1, loss_streak_limit=10_000)
    res = run_backtest(
        generate_intraday(days=30, seed=9), VwapReversion(k=1.0, max_trades=5), rules, lim, costs
    )
    per_day: dict[object, int] = {}
    for t in res.trades:
        per_day[t.entry_ts.date()] = per_day.get(t.entry_ts.date(), 0) + 1
    assert per_day and max(per_day.values()) == 1


def test_feature_tracker_has_no_lookahead() -> None:
    """Features at a signal must not change if FUTURE bars are different."""
    from datetime import time

    from kitequant.core.types import Signal
    from kitequant.data.bars import resample

    bars = resample(generate_intraday(days=8, seed=4), 15, time(9, 15))
    cut = len(bars) - 10
    tr1, tr2 = FeatureTracker(), FeatureTracker()
    for b in bars[:cut]:
        tr1.update(b)
        tr2.update(b)
    sig = Signal(
        "s",
        bars[cut - 1].symbol,
        bars[cut - 1].end,
        1,
        bars[cut - 1].close,
        bars[cut - 1].close * 0.999,
        bars[cut - 1].close * 1.002,
    )
    f1 = tr1.vector(sig)
    for b in bars[cut:]:  # tr1 sees more future; tr2 doesn't. Snapshot taken before.
        tr1.update(b)
    assert f1 == tr2.vector(sig)
    assert len(f1) == len(FEATURE_NAMES)


def test_walk_forward_pipeline_runs_and_is_out_of_sample(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    lim = replace(
        limits, max_total_drawdown_pct=99.0, max_weekly_loss_pct=99.0, loss_streak_limit=10_000
    )
    samples = collect(
        generate_intraday(days=200, seed=12),
        OpeningRangeBreakout(rr=2.0),
        rules,
        lim,
        costs,
        15,
        0.5,
    )
    assert len(samples) > 100
    oos, probs = walk_forward(samples, min_train=60)
    first_oos_month = min(s.month for s in oos)
    assert sum(1 for s in samples if s.month < first_oos_month) >= 60  # trained on past only
    rows = threshold_table(oos, probs)
    assert rows[0].trades == len(oos)
    assert all(r.trades <= rows[0].trades for r in rows)


def test_meta_filter_blocks_low_confidence(
    costs: CostModel, rules: MarketRules, limits: RiskLimits, tmp_path: Path
) -> None:
    x = np.random.default_rng(0).normal(size=(200, len(FEATURE_NAMES)))
    y = (x[:, 0] > 0).astype(int)
    model = MetaModel.fit(x, y)
    model.save(tmp_path / "m.txt")
    loaded = MetaModel.load(tmp_path / "m.txt")
    bars = generate_intraday(days=40, seed=3)
    base = run_backtest(bars, RecordingStrategy(OpeningRangeBreakout()), rules, limits, costs)
    strict = run_backtest(
        bars, MetaFilterStrategy(OpeningRangeBreakout(), loaded, 0.95), rules, limits, costs
    )
    assert len(strict.trades) <= len(base.trades)
