"""Online learner for the streaming brain (docs/23, owner LEARN).

FTRL-Proximal logistic regression (McMahan et al. 2013) in plain numpy. One model per
horizon in HORIZONS and per regime (0 calm, 1 normal, 2 wild), plus a shared "all regimes"
model that every row trains. Each model is three-class via two binary heads:

    head 0: P(up)   = P(price(t+h) - price(t) >  cost_pts)
    head 1: P(down) = P(price(t+h) - price(t) < -cost_pts)

Labels arrive late. `observe(ts, x, price, regime)` stores the standardised row together
with the prediction made at that moment; `resolve(ts, price)` labels every row whose
horizon has elapsed by `ts` using the price seen at `ts` (never a later one) and learns.
Rows whose label would come more than `max_lag` seconds after the horizon (for example
overnight) are dropped instead of being labelled with a stale price.

Guards: online Welford standardisation (clipped to +-5 sigma), L1/L2, per-coordinate
adaptive learning rate (FTRL's n accumulator) and a hard cap on |dw| per update.
Prequential log-loss is tracked per horizon against a constant (running base rate) baseline.
"""
# REUSE-CHECKED: ftrl|online logistic|welford across repo -> none (ml/ is offline LightGBM)

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

HORIZONS: tuple[int, ...] = (30, 120, 300, 900)  # seconds
N_REGIMES = 3
_EPS = 1e-6


class Welford:
    """Online mean/variance per feature; NaNs are skipped per coordinate."""

    def __init__(self, d: int) -> None:
        self.n = np.zeros(d)
        self.mean = np.zeros(d)
        self.m2 = np.zeros(d)

    def update(self, x: np.ndarray) -> None:
        ok = np.isfinite(x)
        if not ok.any():
            return
        self.n[ok] += 1.0
        delta = x[ok] - self.mean[ok]
        self.mean[ok] += delta / self.n[ok]
        self.m2[ok] += delta * (x[ok] - self.mean[ok])

    def std(self) -> np.ndarray:
        var = np.where(self.n > 1, self.m2 / np.maximum(self.n - 1, 1), 1.0)
        return np.sqrt(np.maximum(var, 1e-16))

    def transform(self, x: np.ndarray, clip: float = 5.0) -> np.ndarray:
        z = (x - self.mean) / self.std()
        z = np.where(self.n > 1, z, 0.0)
        z = np.where(np.isfinite(z), z, 0.0)
        return np.clip(z, -clip, clip)


@dataclass(slots=True)
class _Pending:
    ts: float
    xs: np.ndarray  # standardised, with bias appended
    regime: int
    price: float
    pred: np.ndarray  # (n_h, 2) predictions made at observe time


@dataclass(slots=True)
class LossTracker:
    """Prequential log-loss of the model vs a constant running-base-rate baseline."""

    n: int = 0
    model: float = 0.0
    base: float = 0.0
    pos: np.ndarray = field(default_factory=lambda: np.ones(2))  # Laplace prior
    cnt: float = 2.0

    def add(self, p: np.ndarray, y: np.ndarray) -> None:
        b = self.pos / self.cnt
        self.model += float(_bce(p, y).sum())
        self.base += float(_bce(b, y).sum())
        self.pos += y
        self.cnt += 1.0
        self.n += 1

    def summary(self) -> dict[str, float]:
        if self.n == 0:
            return {"n": 0, "model": float("nan"), "base": float("nan"), "skill": float("nan")}
        m, b = self.model / (2 * self.n), self.base / (2 * self.n)
        return {"n": self.n, "model": m, "base": b, "skill": 1.0 - m / b if b > 0 else 0.0}


def _bce(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    p = np.clip(p, _EPS, 1 - _EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


class OnlineModel:
    """FTRL-Proximal per (horizon, regime, head), with a shared all-regime model.

    Weight layout: (n_horizons, N_REGIMES + 1, 2 heads, d + 1); slot N_REGIMES is shared.
    """

    def __init__(
        self,
        names: list[str],
        horizons: tuple[int, ...] = HORIZONS,
        cost_pts: float = 4.0,
        alpha: float = 0.05,
        alpha_bias: float = 0.1,
        beta: float = 1.0,
        l1: float = 2.0,
        l2: float = 5.0,
        max_dw: float = 0.02,
        max_lag: float = 120.0,
        shrink_n: float = 500.0,
    ) -> None:
        self.names = list(names)
        self.horizons = tuple(int(h) for h in horizons)
        self.cost_pts = float(cost_pts)
        self.alpha, self.beta, self.l1, self.l2 = alpha, beta, l1, l2
        self.alpha_bias = alpha_bias
        # per-coordinate vectors: the bias learns faster and is not L1-penalised
        self._a = np.append(np.full(len(names), alpha), alpha_bias)
        self._l1 = np.append(np.full(len(names), l1), 0.0)
        self.max_dw = max_dw
        self.max_lag = max_lag
        self.shrink_n = shrink_n
        d = len(self.names) + 1
        shape = (len(self.horizons), N_REGIMES + 1, 2, d)
        self.z = np.zeros(shape)
        self.n = np.zeros(shape)
        self.w = np.zeros(shape)
        self.count = np.zeros((len(self.horizons), N_REGIMES + 1))
        self.scaler = Welford(len(self.names))
        self.loss = {h: LossTracker() for h in self.horizons}
        self._queues: list[deque[_Pending]] = [deque() for _ in self.horizons]
        self.dropped = 0
        self.last_resolve_ts = -math.inf

    # ---------------------------------------------------------------- prediction
    def _std(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=float).ravel()
        if x.shape[0] != len(self.names):
            raise ValueError(f"expected {len(self.names)} features, got {x.shape[0]}")
        return np.append(self.scaler.transform(x), 1.0)

    def _predict_std(self, xs: np.ndarray, regime: int) -> np.ndarray:
        """(n_h, 2) probabilities; regime head shrunk toward the shared head by sample count."""
        r = int(regime)
        logit_r = self.w[:, r] @ xs  # (n_h, 2)
        logit_g = self.w[:, N_REGIMES] @ xs
        lam = (self.count[:, r] / (self.count[:, r] + self.shrink_n))[:, None]
        return _sigmoid(lam * logit_r + (1 - lam) * logit_g)

    def predict(self, x: np.ndarray, regime: int = 1) -> dict[int, tuple[float, float]]:
        p = self._predict_std(self._std(x), regime)
        return {h: (float(p[i, 0]), float(p[i, 1])) for i, h in enumerate(self.horizons)}

    # ---------------------------------------------------------------- learning
    def _label_vec(self, label: int) -> np.ndarray:
        return np.array([1.0 if label > 0 else 0.0, 1.0 if label < 0 else 0.0])

    def _ftrl(self, hi: int, slot: int, xs: np.ndarray, y: np.ndarray) -> None:
        w, z, n = self.w[hi, slot], self.z[hi, slot], self.n[hi, slot]  # (2, d) views
        p = _sigmoid(w @ xs)
        g = (p - y)[:, None] * xs[None, :]
        a, l1 = self._a, self._l1
        sigma = (np.sqrt(n + g * g) - np.sqrt(n)) / a
        z += g - sigma * w
        n += g * g
        w_new = np.where(
            np.abs(z) <= l1,
            0.0,
            -(z - np.sign(z) * l1) / ((self.beta + np.sqrt(n)) / a + self.l2),
        )
        w[:] = np.clip(w_new, w - self.max_dw, w + self.max_dw)
        self.count[hi, slot] += 1

    def _learn_std(self, xs: np.ndarray, hi: int, label: int, regime: int) -> None:
        y = self._label_vec(label)
        self._ftrl(hi, int(regime), xs, y)
        self._ftrl(hi, N_REGIMES, xs, y)

    def learn(self, x: np.ndarray, horizon: int, label: int, regime: int = 1) -> None:
        """Direct supervised update. label: +1 up beyond cost, -1 down beyond cost, 0 flat."""
        self._learn_std(self._std(x), self.horizons.index(int(horizon)), int(label), regime)

    def label_for(self, p0: float, p1: float) -> int:
        move = p1 - p0
        return 1 if move > self.cost_pts else (-1 if move < -self.cost_pts else 0)

    # ---------------------------------------------------------------- delayed labels
    def observe(
        self, ts: float, x: np.ndarray, price: float, regime: int = 1
    ) -> dict[int, tuple[float, float]]:
        """Predict for x, queue it for delayed labelling, then update the scaler.
        Returns the prediction (same as `predict`, made before x enters the statistics)."""
        x = np.asarray(x, dtype=float).ravel()
        xs = self._std(x)
        pred = self._predict_std(xs, regime)
        if np.isfinite(price):
            row = _Pending(float(ts), xs, int(regime), float(price), pred)
            for q in self._queues:
                q.append(row)
        self.scaler.update(x)
        return {h: (float(pred[i, 0]), float(pred[i, 1])) for i, h in enumerate(self.horizons)}

    def resolve(self, ts: float, price: float) -> int:
        """Label and learn every queued row with row.ts + h <= ts, using `price` (seen at ts).
        Returns the number of (row, horizon) updates made."""
        if ts < self.last_resolve_ts:
            raise ValueError("resolve() timestamps must be non-decreasing")
        self.last_resolve_ts = ts
        done = 0
        if not np.isfinite(price):
            return 0
        for hi, h in enumerate(self.horizons):
            q = self._queues[hi]
            while q and q[0].ts + h <= ts:
                row = q.popleft()
                if ts - (row.ts + h) > self.max_lag:
                    self.dropped += 1
                    continue
                label = self.label_for(row.price, price)
                self.loss[h].add(row.pred[hi], self._label_vec(label))
                self._learn_std(row.xs, hi, label, row.regime)
                done += 1
        return done

    def pending(self) -> dict[int, int]:
        return {h: len(q) for h, q in zip(self.horizons, self._queues, strict=True)}

    def loss_report(self) -> dict[int, dict[str, float]]:
        return {h: t.summary() for h, t in self.loss.items()}

    def top_weights(self, horizon: int, head: int = 0, k: int = 10) -> list[tuple[str, float]]:
        w = self.w[self.horizons.index(horizon), N_REGIMES, head, :-1]
        idx = np.argsort(-np.abs(w))[:k]
        return [(self.names[i], float(w[i])) for i in idx if w[i] != 0]

    # ---------------------------------------------------------------- persistence
    def _config(self) -> dict[str, Any]:
        return {
            "names": self.names,
            "horizons": list(self.horizons),
            "cost_pts": self.cost_pts,
            "alpha": self.alpha,
            "alpha_bias": self.alpha_bias,
            "beta": self.beta,
            "l1": self.l1,
            "l2": self.l2,
            "max_dw": self.max_dw,
            "max_lag": self.max_lag,
            "shrink_n": self.shrink_n,
        }

    def save(self, path: str | Path) -> Path:
        """Weight snapshot: <path>.npz (arrays) + <path>.json (config). Pending rows not saved."""
        p = Path(path).with_suffix("")
        p.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            p.with_suffix(".npz"),
            z=self.z,
            n=self.n,
            w=self.w,
            count=self.count,
            sc_n=self.scaler.n,
            sc_mean=self.scaler.mean,
            sc_m2=self.scaler.m2,
        )
        loss = {
            str(h): {
                "n": t.n,
                "model": t.model,
                "base": t.base,
                "pos": t.pos.tolist(),
                "cnt": t.cnt,
            }
            for h, t in self.loss.items()
        }
        p.with_suffix(".json").write_text(json.dumps({**self._config(), "loss": loss}, indent=1))
        return p.with_suffix(".npz")

    @classmethod
    def load(cls, path: str | Path) -> OnlineModel:
        p = Path(path).with_suffix("")
        cfg = json.loads(p.with_suffix(".json").read_text())
        loss = cfg.pop("loss", {})
        cfg["horizons"] = tuple(cfg["horizons"])
        m = cls(**cfg)
        a = np.load(p.with_suffix(".npz"))
        m.z, m.n, m.w, m.count = a["z"], a["n"], a["w"], a["count"]
        m.scaler.n, m.scaler.mean, m.scaler.m2 = a["sc_n"], a["sc_mean"], a["sc_m2"]
        for h, d in loss.items():
            m.loss[int(h)] = LossTracker(
                d["n"], d["model"], d["base"], np.array(d["pos"]), d["cnt"]
            )
        return m
