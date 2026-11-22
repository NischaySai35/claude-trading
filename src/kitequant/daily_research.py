"""Daily/positional research harness: 10 years of NIFTY daily bars, today's charges applied
to every trade, full-period and half-period (stability) results, regime-gated variants,
and a random-entry baseline with identical exits.

Every rule is fixed IN ADVANCE (no parameter tuning on this data), so the results are a test
rather than a fit. The gate verdicts reuse backtest.gate_verdict thresholds.
"""
# REUSE-CHECKED: daily research harness across repo -> reuses backtest.run_backtest, regime.py,
# strategies/daily_trend.py; nothing similar existed

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from kitequant.backtest import BacktestResult, percentile_rank, run_backtest
from kitequant.config import MarketRules, RiskLimits, load_cost_versions
from kitequant.core.types import Bar
from kitequant.costs import CostModel
from kitequant.metrics import Metrics
from kitequant.regime import Regime, RegimeFilterStrategy, classify, regime_summary
from kitequant.strategies.base import Strategy
from kitequant.strategies.daily_trend import DailyTrend, RandomDaily


def todays_costs() -> CostModel:
    """Apply the CURRENT (post-Apr-2026) charges to every historical trade."""
    return CostModel([load_cost_versions()[-1]], backfill_earliest=True)


def research_limits(base: RiskLimits, capital: float) -> RiskLimits:
    return replace(
        base,
        capital=capital,
        max_total_drawdown_pct=99.0,
        max_weekly_loss_pct=99.0,
        max_daily_loss_pct=0.99,
        loss_streak_limit=10_000,
        max_risk_per_trade_pct=0.02,
        max_gross_notional=1e9,
        min_edge_to_cost=3.0,
        max_trades_per_day=1,
    )


@dataclass
class Row:
    name: str
    m: Metrics
    pct_vs_random: float | None = None


def _bt(
    bars: Sequence[Bar], s: Strategy, rules: MarketRules, lim: RiskLimits, costs: CostModel
) -> BacktestResult:
    return run_backtest(
        bars, s, rules, lim, costs, decision_minutes=375, slippage_bps=1.0, holding="positional"
    )


def run(
    daily: list[Bar],
    vix: list[Bar] | None,
    rules: MarketRules,
    base: RiskLimits,
    capital: float = 30_00_000.0,
    n_random: int = 200,
) -> tuple[list[Row], dict[str, int]]:
    costs = todays_costs()
    lim = research_limits(base, capital)
    regimes = classify(daily, vix)
    rows: list[Row] = []

    def strat(long_only: bool = False) -> DailyTrend:
        return DailyTrend(long_only=long_only)

    main = _bt(daily, strat(), rules, lim, costs)
    trades_per_day = main.metrics.n_trades / max(1, main.metrics.n_days)
    rand = [
        _bt(daily, RandomDaily(seed, p=trades_per_day * 1.6), rules, lim, costs).metrics
        for seed in range(n_random)
    ]
    rand_net = [r.net_pnl for r in rand]
    rows.append(
        Row(
            "DailyTrend 20/10, both sides (full 10y)",
            main.metrics,
            percentile_rank(main.metrics.net_pnl, rand_net),
        )
    )
    rows.append(
        Row(
            "  random entries, same exits (median of runs)",
            sorted(rand, key=lambda m: m.net_pnl)[len(rand) // 2],
        )
    )

    long_only = _bt(daily, strat(True), rules, lim, costs)
    rows.append(Row("DailyTrend long-only (full 10y)", long_only.metrics))

    half = len(daily) // 2
    for label, part in (("first half", daily[:half]), ("second half", daily[half:])):
        rows.append(
            Row(f"DailyTrend both sides ({label})", _bt(part, strat(), rules, lim, costs).metrics)
        )

    gated = RegimeFilterStrategy(
        strat(), regimes, {Regime.TREND_UP, Regime.TREND_DOWN, Regime.NEUTRAL}
    )
    rows.append(
        Row(
            "DailyTrend, regime gate: skip RANGE + HIGH_VOL",
            _bt(daily, gated, rules, lim, costs).metrics,
        )
    )
    return rows, regime_summary(regimes)


def format_rows(rows: list[Row], capital: float) -> str:
    head = (
        f"{'test':<48} {'trades':>6} {'win%':>6} {'avg R':>6} {'PF':>5} {'net Rs':>11} "
        f"{'costs':>9} {'maxDD':>6} {'vs rand':>7}"
    )
    lines = [head]
    for r in rows:
        m = r.m
        pct = f"{r.pct_vs_random:.0%}" if r.pct_vs_random is not None else ""
        pf = f"{m.profit_factor:.2f}" if m.profit_factor != float("inf") else "inf"
        lines.append(
            f"{r.name:<48} {m.n_trades:>6} {m.win_rate:>6.0%} {m.expectancy_r:>+6.2f} "
            f"{pf:>5} {m.net_pnl:>11,.0f} {m.total_costs:>9,.0f} "
            f"{m.max_drawdown / capital:>6.1%} {pct:>7}"
        )
    lines.append(
        f"(1 NIFTY lot = 65, capital Rs {capital:,.0f} for sizing, today's charges on "
        "every trade, fills at next day's open + 1bp slippage)"
    )
    return "\n".join(lines)
