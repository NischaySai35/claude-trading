"""Performance metrics, all net of costs. Expectancy is the primary metric, not win rate.

Includes the Probabilistic and Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2012/2014),
so that strategies chosen from many trials are judged with the number of trials in mind.
"""
# REUSE-CHECKED: metrics|sharpe|deflated|expectancy across repo -> no existing code (new repo)

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from statistics import NormalDist

from kitequant.core.types import Trade

_N = NormalDist()
EULER_GAMMA = 0.5772156649015329


@dataclass(frozen=True, slots=True)
class Metrics:
    n_trades: int
    n_days: int
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float  # Rs per trade, net
    expectancy_r: float  # in R multiples
    profit_factor: float
    gross_pnl: float
    total_costs: float
    net_pnl: float
    cost_share_of_gross_profit: float
    sharpe_annual: float
    max_drawdown: float
    max_drawdown_pct: float
    psr: float  # P(true Sharpe > 0)


def _moments(xs: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(xs)
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    if sd == 0:
        return mean, 0.0, 0.0, 3.0
    skew = sum(((x - mean) / sd) ** 3 for x in xs) / n
    kurt = sum(((x - mean) / sd) ** 4 for x in xs) / n
    return mean, sd, skew, kurt


def sharpe(returns: Sequence[float]) -> float:
    """Per-period Sharpe (no annualisation, zero risk-free rate)."""
    if len(returns) < 2:
        return 0.0
    mean, sd, _, _ = _moments(returns)
    return mean / sd if sd > 0 else 0.0


def probabilistic_sharpe(returns: Sequence[float], sr_benchmark: float = 0.0) -> float:
    """P(true per-period SR > sr_benchmark), adjusting for skew and fat tails."""
    n = len(returns)
    if n < 3:
        return 0.0
    _, sd, skew, kurt = _moments(returns)
    if sd == 0:
        return 0.0
    sr = sharpe(returns)
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        return 0.0
    return _N.cdf((sr - sr_benchmark) * math.sqrt(n - 1) / math.sqrt(denom))


def expected_max_sharpe(n_trials: int, trial_sr_std: float) -> float:
    """Expected maximum per-period SR among n_trials skill-less strategies."""
    if n_trials <= 1:
        return 0.0
    a = _N.inv_cdf(1 - 1 / n_trials)
    b = _N.inv_cdf(1 - 1 / (n_trials * math.e))
    return trial_sr_std * ((1 - EULER_GAMMA) * a + EULER_GAMMA * b)


def deflated_sharpe(returns: Sequence[float], n_trials: int, trial_sr_std: float) -> float:
    """DSR: PSR against the SR you'd expect from the best of n_trials by luck alone."""
    return probabilistic_sharpe(returns, expected_max_sharpe(n_trials, trial_sr_std))


def max_drawdown(equity: Sequence[float]) -> tuple[float, float]:
    peak = -math.inf
    mdd = 0.0
    mdd_pct = 0.0
    for e in equity:
        peak = max(peak, e)
        dd = peak - e
        mdd = max(mdd, dd)
        if peak > 0:
            mdd_pct = max(mdd_pct, dd / peak)
    return mdd, mdd_pct


def compute(trades: Sequence[Trade], daily_pnl: dict[date, float], capital: float) -> Metrics:
    nets = [t.net_pnl for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gross_profit = sum(wins)
    gross_loss = -sum(losses)
    days = sorted(daily_pnl)
    rets = [daily_pnl[d] / capital for d in days]
    equity = [capital]
    for d in days:
        equity.append(equity[-1] + daily_pnl[d])
    mdd, mdd_pct = max_drawdown(equity)
    rs = [t.r_multiple for t in trades if t.initial_risk > 0]
    gross_total = sum(t.gross_pnl for t in trades)
    costs_total = sum(t.costs for t in trades)
    gross_wins = sum(t.gross_pnl for t in trades if t.gross_pnl > 0)
    return Metrics(
        n_trades=len(trades),
        n_days=len(days),
        win_rate=len(wins) / len(nets) if nets else 0.0,
        avg_win=gross_profit / len(wins) if wins else 0.0,
        avg_loss=-gross_loss / len(losses) if losses else 0.0,
        expectancy=sum(nets) / len(nets) if nets else 0.0,
        expectancy_r=sum(rs) / len(rs) if rs else 0.0,
        profit_factor=gross_profit / gross_loss if gross_loss > 0 else math.inf,
        gross_pnl=round(gross_total, 2),
        total_costs=round(costs_total, 2),
        net_pnl=round(sum(nets), 2),
        cost_share_of_gross_profit=costs_total / gross_wins if gross_wins > 0 else math.inf,
        sharpe_annual=sharpe(rets) * math.sqrt(252),
        max_drawdown=round(mdd, 2),
        max_drawdown_pct=mdd_pct,
        psr=probabilistic_sharpe(rets),
    )
