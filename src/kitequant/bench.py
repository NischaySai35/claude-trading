"""Pipeline speed benchmark: how fast each stage runs on this machine.

Measures the hot path a live price update travels: tick -> bar builder -> broker/stops ->
risk check -> ML inference. Plus whole-engine throughput on historical bars.
"""
# REUSE-CHECKED: bench|latency|throughput across repo -> none; times existing components

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

import numpy as np

from kitequant.backtest import make_cost_fn, run_backtest
from kitequant.config import load_market_rules, load_risk_limits
from kitequant.core.types import OrderIntent, OrderType, Side, Tick
from kitequant.costs import CostModel
from kitequant.data.bars import TickBarBuilder
from kitequant.data.synthetic import generate_intraday
from kitequant.ml.features import FEATURE_NAMES
from kitequant.ml.meta import MetaModel
from kitequant.risk import MarketView, PortfolioView, RiskKernel
from kitequant.strategies.orb import OpeningRangeBreakout


@dataclass
class Stat:
    name: str
    per_op_us: float  # median microseconds per operation
    ops_per_sec: float


def _time(name: str, fn: Callable[[], object], n: int) -> Stat:
    samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        for _ in range(n):
            fn()
        samples.append((time.perf_counter() - t0) / n)
    med = statistics.median(samples)
    return Stat(name, med * 1e6, 1 / med if med > 0 else float("inf"))


def run() -> list[Stat]:
    rules, costs, limits = load_market_rules(), CostModel(), load_risk_limits()
    inst = rules.instrument("NIFTY-FUT")
    out: list[Stat] = []

    # tick -> 1-minute bar
    tb = TickBarBuilder(1)
    base = generate_intraday(days=1, seed=1)[0].ts
    ticks = [
        Tick("NIFTY-FUT", base + timedelta(milliseconds=250 * i), 26000 + (i % 7))
        for i in range(20000)
    ]
    it = iter(ticks * 50)
    out.append(_time("tick -> bar builder", lambda: tb.update(next(it)), 20000))

    # risk kernel decision
    kernel = RiskKernel(limits, make_cost_fn(costs, 0.5))
    intent = OrderIntent(
        "I",
        "s",
        "NIFTY-FUT",
        Side.BUY,
        65,
        OrderType.MARKET,
        base.replace(hour=11),
        26000.0,
        stop_loss=25970.0,
        take_profit=26070.0,
    )
    pf = PortfolioView(limits.capital, 0.0, {}, 0.0, 0, 0, 0, None, False, False)
    mkt = MarketView(base.replace(hour=11), 26000.0, inst, rules.session)
    out.append(
        _time(
            "risk kernel check (11 rules + costs)", lambda: kernel.evaluate(intent, pf, mkt), 5000
        )
    )

    # cost model
    out.append(
        _time(
            "cost model (one leg)",
            lambda: costs.leg(inst.segment, Side.SELL, 65, 26000.0, base.date()),
            20000,
        )
    )

    # ML inference
    rng = np.random.default_rng(0)
    x = rng.normal(size=(400, len(FEATURE_NAMES)))
    model = MetaModel.fit(x, (x[:, 0] > 0).astype(int))
    row = x[:1]
    out.append(_time("LightGBM meta-filter inference (1 signal)", lambda: model.predict(row), 2000))

    # whole engine on 1-minute bars
    bars = generate_intraday(days=60, seed=3)
    t0 = time.perf_counter()
    run_backtest(bars, OpeningRangeBreakout(), rules, limits, costs)
    dt = time.perf_counter() - t0
    out.append(
        Stat(f"full engine, {len(bars):,} 1m bars (backtest)", dt / len(bars) * 1e6, len(bars) / dt)
    )
    return out


def format_stats(stats: list[Stat]) -> str:
    lines = [f"{'stage':<46} {'per op':>12} {'ops/second':>14}"]
    for s in stats:
        per = f"{s.per_op_us:,.1f} us" if s.per_op_us < 1000 else f"{s.per_op_us / 1000:,.2f} ms"
        lines.append(f"{s.name:<46} {per:>12} {s.ops_per_sec:>14,.0f}")
    lines += [
        "",
        "For scale: Kite sends ~1 snapshot/sec per instrument; decisions happen every 15 min;",
        "the broker round trip is ~50-300 ms. Our code is not the bottleneck - the network is.",
    ]
    return "\n".join(lines)
