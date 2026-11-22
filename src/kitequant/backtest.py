"""Backtest runner, random-entry baseline test, and text report."""
# REUSE-CHECKED: run_backtest|baseline|report across repo -> no existing code (new repo)

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from kitequant.config import MarketRules, RiskLimits
from kitequant.core.eventlog import EventLog
from kitequant.core.types import Bar, FillReason, Instrument, OrderIntent, Trade
from kitequant.costs import CostModel
from kitequant.engine import Engine
from kitequant.execution.sim_broker import SimBroker
from kitequant.metrics import Metrics, compute, deflated_sharpe, sharpe
from kitequant.portfolio import Portfolio
from kitequant.risk import CostFn, RiskKernel
from kitequant.strategies.base import Strategy
from kitequant.strategies.baselines import RandomEntry


def make_cost_fn(costs: CostModel, slippage_bps: float) -> CostFn:
    """Estimated all-in round trip: charges + slippage on both legs."""

    def fn(intent: OrderIntent, inst: Instrument) -> float:
        exit_px = intent.take_profit or intent.ref_price
        charges = costs.round_trip(
            inst, intent.qty, intent.ref_price, exit_px, intent.ts.date(), intent.side.sign
        ).total
        slip = 2 * intent.ref_price * intent.qty * slippage_bps / 10_000
        return charges + slip

    return fn


@dataclass
class BacktestResult:
    strategy_id: str
    trades: list[Trade]
    daily_pnl: dict[date, float]
    metrics: Metrics
    rejections: Counter[str]
    signals: int
    capital: float
    baseline_net: list[float] = field(default_factory=list)

    @property
    def daily_returns(self) -> list[float]:
        return [self.daily_pnl[d] / self.capital for d in sorted(self.daily_pnl)]


def run_backtest(
    bars: Sequence[Bar],
    strategy: Strategy,
    rules: MarketRules,
    limits: RiskLimits,
    costs: CostModel,
    decision_minutes: int = 15,
    slippage_bps: float = 0.5,
    log_path: Path | None = None,
    kill_switch: Callable[[], bool] = lambda: False,
    holding: str = "intraday",
) -> BacktestResult:
    portfolio = Portfolio(limits.capital)
    broker = SimBroker(costs, rules, slippage_bps=slippage_bps)
    risk = RiskKernel(limits, make_cost_fn(costs, slippage_bps))
    log = EventLog(log_path)
    engine = Engine(
        strategy,
        broker,
        risk,
        portfolio,
        rules,
        decision_minutes,
        log,
        kill_switch,
        holding=holding,
    )
    try:
        for bar in bars:
            engine.on_bar(bar)
        if portfolio.positions and bars:
            engine.flatten_all(bars[-1].end, FillReason.FLATTEN)
    finally:
        log.close()
    metrics = compute(portfolio.trades, portfolio.daily_realized, limits.capital)
    return BacktestResult(
        strategy.strategy_id,
        portfolio.trades,
        dict(portfolio.daily_realized),
        metrics,
        engine.rejections,
        engine.signals_seen,
        limits.capital,
    )


def random_baseline(
    bars: Sequence[Bar],
    rules: MarketRules,
    limits: RiskLimits,
    costs: CostModel,
    runs: int = 200,
    stop_pct: float = 0.0012,
    rr: float = 2.0,
    decision_minutes: int = 15,
    slippage_bps: float = 0.5,
) -> list[BacktestResult]:
    return [
        run_backtest(
            bars,
            RandomEntry(seed, stop_pct, rr),
            rules,
            limits,
            costs,
            decision_minutes,
            slippage_bps,
        )
        for seed in range(runs)
    ]


def percentile_rank(value: float, dist: Sequence[float]) -> float:
    if not dist:
        return float("nan")
    return sum(1 for x in dist if x < value) / len(dist)


def format_report(res: BacktestResult, baselines: Sequence[BacktestResult] = ()) -> str:
    m = res.metrics
    lines = [
        f"=== Backtest: {res.strategy_id} ===",
        f"Days: {m.n_days}   Signals: {res.signals}   Trades: {m.n_trades}",
        f"Net PnL: Rs {m.net_pnl:,.0f}   "
        f"(gross Rs {m.gross_pnl:,.0f}, costs Rs {m.total_costs:,.0f})",
        f"Expectancy: Rs {m.expectancy:,.0f}/trade  ({m.expectancy_r:+.2f} R)",
        f"Win rate: {m.win_rate:.1%}   Avg win Rs {m.avg_win:,.0f}   "
        f"Avg loss Rs {abs(m.avg_loss):,.0f}",
        f"Profit factor: {m.profit_factor:.2f}   "
        f"Costs / gross wins: {m.cost_share_of_gross_profit:.0%}",
        f"Sharpe (ann.): {m.sharpe_annual:.2f}   PSR(SR>0): {m.psr:.2f}",
        f"Max drawdown: Rs {m.max_drawdown:,.0f} ({m.max_drawdown_pct:.1%})",
    ]
    if res.rejections:
        top = ", ".join(f"{k} x{v}" for k, v in res.rejections.most_common(4))
        lines.append(f"Risk rejections: {top}")
    if baselines:
        nets = [b.metrics.net_pnl for b in baselines]
        pct = percentile_rank(m.net_pnl, nets)
        srs = [sharpe(b.daily_returns) for b in baselines]
        mean_sr = sum(srs) / len(srs)
        sr_std = (sum((s - mean_sr) ** 2 for s in srs) / max(1, len(srs) - 1)) ** 0.5
        dsr = deflated_sharpe(res.daily_returns, n_trials=len(baselines), trial_sr_std=sr_std)
        nets_sorted = sorted(nets)
        p95 = nets_sorted[int(0.95 * (len(nets_sorted) - 1))]
        lines += [
            f"--- Random-entry baseline ({len(baselines)} runs) ---",
            f"Baseline net PnL: median Rs {nets_sorted[len(nets_sorted) // 2]:,.0f}, "
            f"95th pct Rs {p95:,.0f}",
            f"Strategy percentile vs random: {pct:.0%}  (gate: >= 95%)",
            f"Deflated Sharpe (vs best-of-{len(baselines)} luck): {dsr:.2f}  (gate: >= 0.95)",
        ]
    verdict = gate_verdict(res, baselines)
    lines.append(f"VERDICT: {verdict}")
    return "\n".join(lines)


def gate_verdict(res: BacktestResult, baselines: Sequence[BacktestResult] = ()) -> str:
    m = res.metrics
    problems = []
    if m.n_trades < 300:
        problems.append(f"only {m.n_trades} trades (< 300 needed for significance)")
    if m.expectancy <= 0:
        problems.append("expectancy <= 0 after costs")
    if m.profit_factor < 1.2:
        problems.append(f"profit factor {m.profit_factor:.2f} < 1.2")
    if baselines:
        pct = percentile_rank(m.net_pnl, [b.metrics.net_pnl for b in baselines])
        if pct < 0.95:
            problems.append(f"does not beat 95% of random entries ({pct:.0%})")
    if not problems:
        return "PASSES research gate -> eligible for PAPER trading (not live)"
    return "FAILS research gate: " + "; ".join(problems)
