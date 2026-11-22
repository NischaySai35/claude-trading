# REUSE-CHECKED: test_broker|test_engine across repo -> none (new repo)
from __future__ import annotations

from datetime import date

from kitequant.backtest import make_cost_fn, run_backtest
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.types import Bar, FillReason, OrderIntent, OrderType, Side, Signal
from kitequant.costs import CostModel
from kitequant.data.synthetic import generate_intraday
from kitequant.engine import Engine
from kitequant.execution.sim_broker import SimBroker
from kitequant.portfolio import Portfolio
from kitequant.risk import RiskKernel
from kitequant.strategies.base import StrategyContext
from kitequant.strategies.orb import OpeningRangeBreakout
from tests.conftest import bar, t


def _entry(stop: float = 25970.0, target: float = 26060.0) -> OrderIntent:
    return OrderIntent(
        "I1",
        "s",
        "NIFTY-FUT",
        Side.BUY,
        65,
        OrderType.MARKET,
        t(10, 0),
        26000.0,
        stop_loss=stop,
        take_profit=target,
    )


def test_market_order_fills_next_bar_open_with_slippage(
    costs: CostModel, rules: MarketRules
) -> None:
    b = SimBroker(costs, rules, slippage_bps=1.0)
    b.submit(_entry(), t(10, 0))
    assert b.on_bar(bar(9, 59, 26000, 26001, 25999, 26000)) == []  # before submit time
    fills = b.on_bar(bar(10, 0, 26010, 26012, 26005, 26008))
    assert len(fills) == 1 and fills[0].reason is FillReason.ENTRY
    assert fills[0].price == 26012.6  # 26010 + 1bp, rounded to 0.1 tick
    assert "NIFTY-FUT" in b.brackets  # resting SL placed immediately


def test_stop_assumed_first_when_both_hit(costs: CostModel, rules: MarketRules) -> None:
    b = SimBroker(costs, rules, slippage_bps=0.0)
    b.submit(_entry(), t(10, 0))
    b.on_bar(bar(10, 0, 26000, 26001, 25999, 26000))
    fills = b.on_bar(bar(10, 1, 26000, 26100, 25900, 26000))  # touches both
    assert fills[0].reason is FillReason.STOP and fills[0].price == 25970.0


def test_stop_gap_fills_at_worse_open(costs: CostModel, rules: MarketRules) -> None:
    b = SimBroker(costs, rules, slippage_bps=0.0)
    b.submit(_entry(), t(10, 0))
    b.on_bar(bar(10, 0, 26000, 26001, 25999, 26000))
    fills = b.on_bar(bar(10, 1, 25940, 25945, 25930, 25940))
    assert fills[0].reason is FillReason.STOP and fills[0].price == 25940.0


def _engine(
    strategy: object,
    costs: CostModel,
    rules: MarketRules,
    limits: RiskLimits,
    kill: list[bool] | None = None,
) -> Engine:
    kill = kill if kill is not None else [False]
    return Engine(
        strategy,
        SimBroker(costs, rules),
        RiskKernel(limits, make_cost_fn(costs, 0.5)),  # type: ignore[arg-type]
        Portfolio(limits.capital),
        rules,
        15,
        kill_switch=lambda: kill[0],
    )


class _AlwaysLong:
    strategy_id = "always_long"

    def on_session_start(self, day: date) -> None:
        self.done = False

    def on_bar(self, b: Bar, ctx: StrategyContext) -> list[Signal]:
        if self.done or ctx.position_qty or b.end < t(9, 45, b.ts.date()):
            return []
        self.done = True
        return [Signal(self.strategy_id, b.symbol, b.end, 1, b.close, b.close - 30, b.close + 1000)]


def test_no_positions_left_after_flatten_time(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    eng = _engine(_AlwaysLong(), costs, rules, limits)
    bars = generate_intraday(days=3, daily_vol=0.0005, seed=1)
    for b in bars:
        eng.on_bar(b)
        if b.end.time() >= rules.session.flatten_at:
            assert not eng.portfolio.positions
    assert eng.portfolio.trades  # it did trade


def test_kill_switch_flattens_and_blocks(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    kill = [False]
    eng = _engine(_AlwaysLong(), costs, rules, limits, kill)
    bars = generate_intraday(days=1, daily_vol=0.0005, seed=2)
    for b in bars:
        eng.on_bar(b)
        if eng.portfolio.positions:
            kill[0] = True
    assert not eng.portfolio.positions
    assert eng.portfolio.trades[-1].exit_reason == "FLATTEN"


def test_signal_never_fills_at_its_own_bar_close(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    eng = _engine(_AlwaysLong(), costs, rules, limits)
    for b in generate_intraday(days=1, daily_vol=0.0005, seed=3):
        eng.on_bar(b)
    tr = eng.portfolio.trades[0]
    assert tr.entry_ts >= t(9, 45, tr.entry_ts.date())  # filled on a bar starting at/after signal


def test_backtest_is_deterministic(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    bars = generate_intraday(days=40, seed=11)
    a = run_backtest(bars, OpeningRangeBreakout(), rules, limits, costs)
    b = run_backtest(bars, OpeningRangeBreakout(), rules, limits, costs)
    assert a.metrics == b.metrics and a.trades == b.trades


def test_realized_pnl_reconciles_with_trades(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    res = run_backtest(
        generate_intraday(days=60, seed=5), OpeningRangeBreakout(), rules, limits, costs
    )
    assert round(sum(res.daily_pnl.values()), 0) == round(sum(x.net_pnl for x in res.trades), 0)


def test_daily_loss_halt_is_sticky(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    tight = limits.tightened(max_daily_loss_pct=0.001)  # Rs 250
    eng = _engine(_AlwaysLong(), costs, rules, tight)
    for b in generate_intraday(days=1, daily_vol=0.01, seed=4):
        eng.on_bar(b)
    assert eng.halted
    assert len(eng.portfolio.trades) == 1


def test_total_drawdown_limit_caps_losses(
    costs: CostModel, rules: MarketRules, limits: RiskLimits
) -> None:
    """On no-edge data costs bleed the account; the 15% drawdown rule must stop it."""
    res = run_backtest(
        generate_intraday(days=250, seed=7), OpeningRangeBreakout(), rules, limits, costs
    )
    worst_single_day = limits.max_daily_loss_pct + 0.02  # one day can overshoot by a stop/gap
    assert res.metrics.max_drawdown_pct <= limits.max_total_drawdown_pct + worst_single_day
    assert any("retired" in k for k in res.rejections)
