"""Meta-labelling: estimate P(trade wins AFTER charges) and only take confident signals.

- `RecordingStrategy` wraps a primary strategy and records the features of every signal (research).
- `MetaFilterStrategy` wraps a primary strategy and drops signals below `min_confidence` (paper).
Both use the same FeatureTracker, so features in research and live are computed identically.
"""
# REUSE-CHECKED: meta-label|MetaFilter|lightgbm across repo -> none; wraps strategies.base

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np

from kitequant.core.types import Bar, Signal
from kitequant.ml.features import FEATURE_NAMES, FeatureTracker
from kitequant.strategies.base import Strategy, StrategyContext

LGB_PARAMS: dict[str, Any] = {
    "objective": "binary",
    "learning_rate": 0.05,
    "num_leaves": 7,  # small trees: little data, high noise
    "min_data_in_leaf": 20,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 5.0,
    "verbose": -1,
    "seed": 7,
    "deterministic": True,
    "num_threads": 1,
}
NUM_ROUNDS = 150


@dataclass
class RecordedSignal:
    ts: datetime
    signal: Signal
    features: list[float]


@dataclass
class RecordingStrategy:
    primary: Strategy
    tracker: FeatureTracker = field(default_factory=FeatureTracker)
    records: list[RecordedSignal] = field(default_factory=list)

    @property
    def strategy_id(self) -> str:
        return self.primary.strategy_id

    def on_session_start(self, day: date) -> None:
        self.primary.on_session_start(day)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self.tracker.update(bar)
        sigs = self.primary.on_bar(bar, ctx)
        for s in sigs:
            if s.direction != 0:
                self.records.append(RecordedSignal(s.ts, s, self.tracker.vector(s)))
        return sigs


class MetaModel:
    def __init__(self, booster: lgb.Booster, meta: dict[str, Any] | None = None) -> None:
        self.booster = booster
        self.meta = meta or {}

    @staticmethod
    def fit(x: np.ndarray, y: np.ndarray) -> MetaModel:
        ds = lgb.Dataset(x, label=y, feature_name=list(FEATURE_NAMES), free_raw_data=False)
        return MetaModel(lgb.train(LGB_PARAMS, ds, num_boost_round=NUM_ROUNDS))

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.asarray(self.booster.predict(x), dtype=float)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.booster.save_model(str(path))
        path.with_suffix(".meta.json").write_text(
            json.dumps(self.meta, indent=2, default=str), "utf-8"
        )

    @staticmethod
    def load(path: Path) -> MetaModel:
        booster = lgb.Booster(model_file=str(path))
        meta_path = path.with_suffix(".meta.json")
        meta = json.loads(meta_path.read_text("utf-8")) if meta_path.exists() else {}
        if meta.get("features") and tuple(meta["features"]) != FEATURE_NAMES:
            raise ValueError("model was trained with a different feature set; retrain it")
        return MetaModel(booster, meta)


class MetaFilterStrategy:
    """Passes a primary signal only if P(win after charges) >= min_confidence."""

    def __init__(self, primary: Strategy, model: MetaModel, min_confidence: float) -> None:
        self.primary = primary
        self.model = model
        self.min_confidence = min_confidence
        self.tracker = FeatureTracker()
        self.strategy_id = f"{primary.strategy_id}+meta{min_confidence:g}"
        self.last_scores: list[tuple[datetime, float]] = []

    def on_session_start(self, day: date) -> None:
        self.primary.on_session_start(day)

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]:
        self.tracker.update(bar)
        out = []
        for s in self.primary.on_bar(bar, ctx):
            if s.direction == 0:
                out.append(s)
                continue
            p = float(self.model.predict(np.array([self.tracker.vector(s)]))[0])
            self.last_scores.append((s.ts, p))
            if p >= self.min_confidence:
                out.append(
                    Signal(
                        self.strategy_id,
                        s.symbol,
                        s.ts,
                        s.direction,
                        s.ref_price,
                        s.stop,
                        s.target,
                        f"{s.reason} | P(win)={p:.2f}",
                    )
                )
        return out
