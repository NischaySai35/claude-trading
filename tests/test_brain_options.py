# REUSE-CHECKED: test_brain|test_options across repo -> none (new tests for brain/ and options/)
from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kitequant.backtest import make_cost_fn
from kitequant.brain.agents import (
    NEUTRAL,
    AnalystReport,
    Argument,
    Brain,
    Budget,
    OptionsIdea,
    RiskView,
    TradePlan,
    clamp,
)
from kitequant.brain.context import build_context
from kitequant.brain.runner import BrainRunner
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.timeutil import IST
from kitequant.core.types import ContextGate
from kitequant.costs import CostModel
from kitequant.data.synthetic import generate_intraday
from kitequant.engine import Engine
from kitequant.execution.sim_broker import SimBroker
from kitequant.options.chain import OptionQuote, summarise
from kitequant.options.payoff import analyse, build
from kitequant.options.pricing import black76, implied_vol, prob_above
from kitequant.portfolio import Portfolio
from kitequant.risk import RiskKernel
from kitequant.strategies.orb import OpeningRangeBreakout

# ----------------------------------------------------------------- options maths


def test_put_call_parity_black76() -> None:
    f, k, t, v, r = 25750.0, 25800.0, 7 / 365, 0.13, 0.065
    c = black76(f, k, t, v, r, True).price
    p = black76(f, k, t, v, r, False).price
    assert c - p == pytest.approx(math.exp(-r * t) * (f - k), abs=1e-6)


def test_implied_vol_round_trip() -> None:
    f, k, t, r = 25750.0, 26000.0, 5 / 365, 0.065
    for v in (0.08, 0.12, 0.25):
        price = black76(f, k, t, v, r, True).price
        iv = implied_vol(price, f, k, t, r, True)
        assert iv is not None and iv == pytest.approx(v, abs=1e-4)
    assert implied_vol(0.0, f, k, t, r, True) is None


def test_prob_above_sane() -> None:
    assert prob_above(100, 100, 0.1, 0.2) == pytest.approx(0.5, abs=0.02)
    assert prob_above(100, 120, 0.01, 0.2) < 0.01


def test_long_option_max_loss_is_premium_and_big_returns_need_big_moves() -> None:
    a = analyse(build("long_call", 25750, 0, otm=300), 25750, 3 / 365, 0.12)
    assert a.max_loss == pytest.approx(a.premium) and a.max_gain is None
    big = [s for s in a.scenarios if s.return_pct >= 1000]
    assert big and all(s.prob_reach < 0.05 for s in big)  # 1000%+ requires unlikely moves


def test_debit_spread_bounded() -> None:
    a = analyse(build("bull_call_spread", 25750, 200), 25750, 3 / 365, 0.12)
    assert a.max_gain is not None and 0 < a.max_gain < 200
    assert all(s.value_at_expiry <= 200 + 1e-9 for s in a.scenarios)


def test_naked_selling_not_supported() -> None:
    with pytest.raises(ValueError):
        build("short_put", 25750, 200)


def test_chain_summary_pcr_maxpain_walls() -> None:
    q = [
        OptionQuote(25600, True, 200, 1000, 0, 0.12),
        OptionQuote(25600, False, 30, 9000, 0, 0.13),
        OptionQuote(25700, True, 120, 3000, 0, 0.12),
        OptionQuote(25700, False, 60, 6000, 0, 0.13),
        OptionQuote(25800, True, 60, 8000, 0, 0.12),
        OptionQuote(25800, False, 120, 2000, 0, 0.13),
    ]
    s = summarise("NIFTY", date(2026, 11, 24), 25710, q)
    assert s.atm_strike == 25700 and s.call_wall == 25800 and s.put_wall == 25600
    assert s.pcr_oi == pytest.approx(17000 / 12000)
    assert s.max_pain in (25600, 25700, 25800)


# ----------------------------------------------------------------- brain


def _ctx() -> Any:
    bars = generate_intraday(days=25, seed=5)
    as_of = bars[-200].end
    return build_context(bars, as_of, "NIFTY-FUT")


def test_context_is_point_in_time_and_honest_about_missing_data() -> None:
    bars = generate_intraday(days=25, seed=5)
    as_of = bars[-200].end
    a = build_context(bars, as_of, "NIFTY-FUT")
    b = build_context(bars[:-199], as_of, "NIFTY-FUT")  # future bars removed
    assert a.text == b.text
    assert "NOT AVAILABLE" in a.text and "do not invent news" in a.text


def _plan(**kw: Any) -> TradePlan:
    base = NEUTRAL.model_dump()
    base.update(bias="long", conviction=0.7, size_multiplier=1.0, do_not_trade=False)
    base.update(kw)
    return TradePlan(**base)


def test_clamp_can_only_reduce_risk() -> None:
    risk = RiskView(risk_level="high", size_multiplier_cap=0.5, do_not_trade=False, reasons=[])
    assert clamp(_plan(size_multiplier=1.0), risk).size_multiplier == 0.5
    stand_aside = replace_risk(risk, do_not_trade=True)
    out = clamp(_plan(), stand_aside)
    assert out.do_not_trade and out.size_multiplier == 0.0


def replace_risk(r: RiskView, **kw: Any) -> RiskView:
    return r.model_copy(update=kw)


class FakeClaude:
    """Returns schema-valid objects per requested schema and records calls."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def __call__(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("API down")
        schema = kw["output_format"]
        obj: Any
        if schema is AnalystReport:
            obj = AnalystReport(stance="bullish", confidence=0.6, key_points=["x"], risks=["y"])
        elif schema is Argument:
            obj = Argument(thesis="t", evidence=["e"], invalidation="i")
        elif schema is RiskView:
            obj = RiskView(
                risk_level="medium", size_multiplier_cap=0.5, do_not_trade=False, reasons=["r"]
            )
        else:
            obj = _plan(
                size_multiplier=0.9,
                options_idea=OptionsIdea(
                    structure="bull_call_spread", rationale="r", max_loss_pct_of_capital=0.5
                ),
            )
        usage = SimpleNamespace(
            input_tokens=1000,
            output_tokens=300,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
        return SimpleNamespace(parsed_output=obj, usage=usage, stop_reason="end_turn")


def test_debate_runs_seven_calls_shares_cached_prefix_and_clamps(tmp_path: Path) -> None:
    fake = FakeClaude()
    brain = Brain(parse_fn=fake, budget=Budget(5.0, tmp_path / "b.json"))
    res = brain.debate(_ctx())
    assert res.error is None and len(fake.calls) == 7
    systems = {c["system"][0]["text"] for c in fake.calls}
    assert len(systems) == 1  # identical cached prefix for every agent
    assert all(c["system"][0]["cache_control"] == {"type": "ephemeral"} for c in fake.calls)
    assert all(c["model"] == "claude-opus-5-5" for c in fake.calls)
    assert res.plan.size_multiplier == 0.5  # judge said 0.9, risk cap 0.5
    assert res.usage.cost_usd > 0 and Budget(5.0, tmp_path / "b.json").spent_today() > 0


def test_debate_failure_falls_back_to_neutral(tmp_path: Path) -> None:
    res = Brain(parse_fn=FakeClaude(fail=True), budget=Budget(5.0, tmp_path / "b.json")).debate(
        _ctx()
    )
    assert res.plan == NEUTRAL and res.error is not None


def test_budget_blocks_calls(tmp_path: Path) -> None:
    b = Budget(1.0, tmp_path / "b.json")
    b.record(0.9)
    fake = FakeClaude()
    res = Brain(parse_fn=fake, budget=b, est_cost_usd=0.6).debate(_ctx())
    assert fake.calls == [] and res.error == "daily budget reached"


def test_runner_shadow_never_gates_apply_gates_when_fresh(tmp_path: Path) -> None:
    bars = generate_intraday(days=25, seed=5)
    hist = [b for b in bars if b.ts.date() < bars[-1].ts.date()]
    day = bars[-1].ts.date()
    now = datetime(day.year, day.month, day.day, 11, 0, tzinfo=IST)
    for mode in ("shadow", "apply"):
        r = BrainRunner(
            Brain(parse_fn=FakeClaude(), budget=Budget(5.0, tmp_path / "b.json")),
            "NIFTY-FUT",
            mode,
            60,
            hist + [b for b in bars if b.end <= now],
            tmp_path / f"{mode}.jsonl",
        )
        r.maybe_run(now, wait=True)
        assert r.runs == 1 and (tmp_path / f"{mode}.jsonl").exists()
        g = r.gate(now + timedelta(minutes=5))
        if mode == "shadow":
            assert g is None
        else:
            assert g is not None and g.size_multiplier == 0.5
            assert r.gate(now + timedelta(hours=3)) is None  # stale plan ignored


def test_engine_gate_blocks_and_shrinks(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    bars = generate_intraday(days=20, seed=8)

    def run(g: ContextGate | None) -> int:
        lim = replace(
            limits, max_position_lots=2, max_risk_per_trade_pct=0.02, max_gross_notional=1e8
        )
        eng = Engine(
            OpeningRangeBreakout(),
            SimBroker(costs, rules),
            RiskKernel(lim, make_cost_fn(costs, 0.5)),
            Portfolio(lim.capital),
            rules,
            15,
            gate=lambda: g,
        )
        for b in bars:
            eng.on_bar(b)
        return max((t.qty for t in eng.portfolio.trades), default=0)

    full = run(None)
    assert run(ContextGate(1.0, True, "brain")) == 0  # do_not_trade blocks everything
    half = run(ContextGate(0.5, False, "brain"))
    assert full == 130 and half == 65  # 2 lots -> 1 lot per trade
