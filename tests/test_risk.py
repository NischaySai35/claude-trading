# REUSE-CHECKED: test_risk|RiskKernel tests across repo -> none (new repo)
from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kitequant.backtest import make_cost_fn
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.types import OrderIntent, OrderType, RiskVerdict, Side
from kitequant.costs import CostModel
from kitequant.risk import MarketView, PortfolioView, RiskKernel
from tests.conftest import t


def pf(**kw: object) -> PortfolioView:
    base = dict(
        capital=250000.0,
        day_net_pnl=0.0,
        positions={},
        gross_notional=0.0,
        orders_last_minute=0,
        orders_today=0,
        consecutive_losses=0,
        last_loss_ts=None,
        halted=False,
        kill_switch=False,
    )
    base.update(kw)
    return PortfolioView(**base)  # type: ignore[arg-type]


def entry(
    qty: int = 65, stop: float = 25970.0, target: float = 26060.0, side: Side = Side.BUY
) -> OrderIntent:
    return OrderIntent(
        "I1",
        "s",
        "NIFTY-FUT",
        side,
        qty,
        OrderType.MARKET,
        t(10, 0),
        26000.0,
        stop_loss=stop,
        take_profit=target,
    )


@pytest.fixture
def kernel(limits: RiskLimits, costs: CostModel) -> RiskKernel:
    return RiskKernel(limits, make_cost_fn(costs, 0.5))


@pytest.fixture
def mkt(rules: MarketRules) -> MarketView:
    return MarketView(t(10, 0), 26000.0, rules.instrument("NIFTY-FUT"), rules.session)


def test_good_entry_approved(kernel: RiskKernel, mkt: MarketView) -> None:
    d = kernel.evaluate(entry(), pf(), mkt)
    assert d.verdict is RiskVerdict.APPROVE and d.approved_qty == 65


def test_kill_switch_blocks_entries(kernel: RiskKernel, mkt: MarketView) -> None:
    assert not kernel.evaluate(entry(), pf(kill_switch=True), mkt).allowed


def test_exits_allowed_even_with_kill_switch_and_halt(kernel: RiskKernel, mkt: MarketView) -> None:
    ex = OrderIntent(
        "X", "s", "NIFTY-FUT", Side.SELL, 65, OrderType.MARKET, t(10, 0), 26000.0, is_exit=True
    )
    d = kernel.evaluate(ex, pf(kill_switch=True, halted=True, positions={"NIFTY-FUT": 65}), mkt)
    assert d.allowed


def test_exit_cannot_flip_or_increase(kernel: RiskKernel, mkt: MarketView) -> None:
    ex = OrderIntent(
        "X", "s", "NIFTY-FUT", Side.BUY, 65, OrderType.MARKET, t(10, 0), 26000.0, is_exit=True
    )
    assert not kernel.evaluate(ex, pf(positions={"NIFTY-FUT": 65}), mkt).allowed
    ex2 = replace(ex, side=Side.SELL, qty=130)
    assert not kernel.evaluate(ex2, pf(positions={"NIFTY-FUT": 65}), mkt).allowed


def test_daily_loss_triggers_halt(kernel: RiskKernel, mkt: MarketView) -> None:
    d = kernel.evaluate(entry(), pf(day_net_pnl=-5000.0), mkt)
    assert d.verdict is RiskVerdict.HALT


def test_stop_required_and_on_correct_side(kernel: RiskKernel, mkt: MarketView) -> None:
    no_stop = replace(entry(), stop_loss=None)
    assert "stop loss required" in kernel.evaluate(no_stop, pf(), mkt).reasons
    wrong = entry(stop=26010.0)
    assert not kernel.evaluate(wrong, pf(), mkt).allowed


def test_outside_entry_window_rejected(kernel: RiskKernel, rules: MarketRules) -> None:
    early = MarketView(t(9, 20), 26000.0, rules.instrument("NIFTY-FUT"), rules.session)
    late = MarketView(t(14, 50), 26000.0, rules.instrument("NIFTY-FUT"), rules.session)
    assert not kernel.evaluate(entry(), pf(), early).allowed
    assert not kernel.evaluate(entry(), pf(), late).allowed


def test_wide_stop_rejected_by_risk_per_trade(kernel: RiskKernel, mkt: MarketView) -> None:
    # 100-pt stop * 65 = Rs 6,500 > 1% of 2.5L -> can't even do 1 lot
    d = kernel.evaluate(entry(stop=25900.0, target=26300.0), pf(), mkt)
    assert not d.allowed
    assert "size rounds to zero lots under limits" in d.reasons


def test_edge_to_cost_rejects_tiny_targets(kernel: RiskKernel, mkt: MarketView) -> None:
    # 10-point target on NIFTY futures: Rs 650 expected vs ~Rs 1,170 cost -> reject
    d = kernel.evaluate(entry(stop=25990.0, target=26010.0), pf(), mkt)
    assert not d.allowed and "edge-to-cost" in d.reasons[-1]


def test_no_pyramiding(kernel: RiskKernel, mkt: MarketView) -> None:
    assert not kernel.evaluate(entry(), pf(positions={"NIFTY-FUT": 65}), mkt).allowed


def test_lot_multiple_and_freeze(kernel: RiskKernel, mkt: MarketView) -> None:
    assert not kernel.evaluate(entry(qty=64), pf(), mkt).allowed
    assert not kernel.evaluate(entry(qty=65 * 40), pf(), mkt).allowed


def test_fat_finger_limit_price(kernel: RiskKernel, mkt: MarketView) -> None:
    lim = replace(entry(), order_type=OrderType.LIMIT, limit_price=27000.0)
    assert not kernel.evaluate(lim, pf(), mkt).allowed


@settings(max_examples=300, deadline=None)
@given(
    lots=st.integers(1, 30),
    stop_dist=st.floats(1.0, 400.0),
    rr=st.floats(0.5, 6.0),
    day_pnl=st.floats(-20000.0, 20000.0),
    notional=st.floats(0.0, 5_000_000.0),
    short=st.booleans(),
)
def test_property_approved_never_breaks_limits(
    lots: int,
    stop_dist: float,
    rr: float,
    day_pnl: float,
    notional: float,
    short: bool,
    limits: RiskLimits,
    costs: CostModel,
    rules: MarketRules,
) -> None:
    kernel = RiskKernel(limits, make_cost_fn(costs, 0.5))
    inst = rules.instrument("NIFTY-FUT")
    mkt = MarketView(t(11, 0), 26000.0, inst, rules.session)
    sign = -1 if short else 1
    intent = OrderIntent(
        "P",
        "s",
        inst.symbol,
        Side.from_sign(sign),
        lots * inst.lot_size,
        OrderType.MARKET,
        t(11, 0),
        26000.0,
        stop_loss=26000.0 - sign * stop_dist,
        take_profit=26000.0 + sign * stop_dist * rr,
    )
    view = pf(day_net_pnl=day_pnl, gross_notional=notional)
    d = kernel.evaluate(intent, view, mkt)
    if d.allowed:
        q = d.approved_qty
        assert q % inst.lot_size == 0 and q > 0
        assert q <= limits.max_position_lots * inst.lot_size
        assert q * stop_dist <= limits.max_risk_per_trade_pct * limits.capital + 1e-6
        assert notional + q * 26000.0 <= limits.max_gross_notional + 1e-6
        assert day_pnl > -limits.max_daily_loss_pct * limits.capital


def test_weekly_loss_limit_blocks_entries(kernel: RiskKernel, mkt: MarketView) -> None:
    d = kernel.evaluate(entry(), pf(week_net_pnl=-12600.0), mkt)  # > 5% of 2.5L
    assert not d.allowed and "weekly loss limit reached" in d.reasons


def test_max_drawdown_retires_strategy(kernel: RiskKernel, mkt: MarketView) -> None:
    d = kernel.evaluate(entry(), pf(drawdown_pct=0.16), mkt)
    assert not d.allowed and "retired" in d.reasons[0]
