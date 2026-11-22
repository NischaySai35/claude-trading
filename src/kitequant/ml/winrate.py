"""Walk-forward win-rate study: "if I only take trades the model is >= X% sure about, what
win rate and profit do I get on data the model has NEVER seen?"

Method:
1. Run the real backtest engine (same costs, fills, risk) with a RecordingStrategy, which
   gives every executed trade (net of charges) plus the features at its signal.
2. Label = 1 if the trade's NET PnL > 0.
3. Expanding-window walk-forward by calendar month: train on all earlier months (at least
   `min_train` trades), predict the next month. Only these out-of-sample predictions count.
4. Report a threshold table, then fit a final model on everything for paper use.
"""
# REUSE-CHECKED: walk-forward|winrate across repo -> none; reuses backtest.run_backtest

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from kitequant.backtest import run_backtest
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.types import Bar, Trade
from kitequant.costs import CostModel
from kitequant.ml.features import FEATURE_NAMES
from kitequant.ml.meta import MetaModel, RecordedSignal, RecordingStrategy
from kitequant.strategies.base import Strategy

THRESHOLDS = (0.0, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9)


@dataclass
class Sample:
    trade: Trade
    x: list[float]

    @property
    def y(self) -> int:
        return 1 if self.trade.net_pnl > 0 else 0

    @property
    def month(self) -> str:
        return self.trade.entry_ts.strftime("%Y-%m")


@dataclass
class Row:
    threshold: float
    trades: int
    win_rate: float
    expectancy: float
    total: float
    per_month: float


def join(trades: Sequence[Trade], records: Sequence[RecordedSignal]) -> list[Sample]:
    """Attach to each trade the features of the latest signal at or before its entry."""
    out: list[Sample] = []
    recs = sorted(records, key=lambda r: r.ts)
    j = 0
    for t in sorted(trades, key=lambda t: t.entry_ts):
        while j + 1 < len(recs) and recs[j + 1].ts <= t.entry_ts:
            j += 1
        if recs and recs[j].ts <= t.entry_ts and recs[j].ts.date() == t.entry_ts.date():
            out.append(Sample(t, recs[j].features))
    return out


def collect(
    bars: Sequence[Bar],
    primary: Strategy,
    rules: MarketRules,
    limits: RiskLimits,
    costs: CostModel,
    decision_minutes: int,
    slippage_bps: float,
) -> list[Sample]:
    rec = RecordingStrategy(primary)
    res = run_backtest(bars, rec, rules, limits, costs, decision_minutes, slippage_bps)
    return join(res.trades, rec.records)


def walk_forward(samples: list[Sample], min_train: int = 120) -> tuple[list[Sample], np.ndarray]:
    months = sorted({s.month for s in samples})
    oos: list[Sample] = []
    probs: list[float] = []
    for m in months:
        train = [s for s in samples if s.month < m]
        test = [s for s in samples if s.month == m]
        if len(train) < min_train or not test or len({s.y for s in train}) < 2:
            continue
        model = MetaModel.fit(np.array([s.x for s in train]), np.array([s.y for s in train]))
        p = model.predict(np.array([s.x for s in test]))
        oos.extend(test)
        probs.extend(p.tolist())
    return oos, np.array(probs)


def threshold_table(oos: list[Sample], probs: np.ndarray) -> list[Row]:
    n_months = max(1, len({s.month for s in oos}))
    rows = []
    for th in THRESHOLDS:
        taken = [s for s, p in zip(oos, probs, strict=True) if p >= th]
        nets = [s.trade.net_pnl for s in taken]
        rows.append(
            Row(
                threshold=th,
                trades=len(taken),
                win_rate=sum(1 for x in nets if x > 0) / len(nets) if nets else 0.0,
                expectancy=sum(nets) / len(nets) if nets else 0.0,
                total=sum(nets),
                per_month=len(taken) / n_months,
            )
        )
    return rows


def format_table(rows: list[Row], oos_months: int) -> str:
    lines = [
        f"OUT-OF-SAMPLE results ({oos_months} months the model never trained on)",
        f"{'min P(win)':>10} {'trades':>7} {'per month':>9} {'WIN RATE':>9} "
        f"{'Rs/trade':>9} {'total Rs':>10}",
    ]
    for r in rows:
        label = "all" if r.threshold == 0 else f">= {r.threshold:.2f}"
        flag = ""
        if r.trades and r.trades < 30:
            flag = "  (too few trades to trust)"
        lines.append(
            f"{label:>10} {r.trades:>7} {r.per_month:>9.1f} {r.win_rate:>8.1%} "
            f"{r.expectancy:>9,.0f} {r.total:>10,.0f}{flag}"
        )
    return "\n".join(lines)


def fit_final(samples: list[Sample], path: Path, info: dict[str, object]) -> MetaModel:
    model = MetaModel.fit(np.array([s.x for s in samples]), np.array([s.y for s in samples]))
    model.meta = {
        "features": list(FEATURE_NAMES),
        "n_samples": len(samples),
        "first": samples[0].trade.entry_ts,
        "last": samples[-1].trade.entry_ts,
        **info,
    }
    model.save(path)
    return model
