"""Online volatility regime for the streaming brain (docs/23, owner LEARN).

0 calm, 1 normal, 2 wild. Inputs are the underlying price stream (any sampling: 1 s ticks or
1-minute replay) and optionally INDIA VIX. Computed online and causally:

- realised variance rate over ~5 min and ~1 h: exponentially-decayed sum of squared log
  returns divided by the decayed elapsed time (robust to irregular sampling), so values are
  comparable between second and minute replays;
- each is ranked against its own history (one sample per minute, last `hist_len` samples;
  seed it from the lake with `seed_from_minutes` so day one is not cold);
- VIX is ranked the same way;
- trend efficiency over 30 min (|net move| / path length) nudges the score up when a strong
  trend coincides with high volatility.

score = 0.4 pct(rv5m) + 0.4 pct(rv1h) + 0.2 pct(vix). Hysteresis: separate enter/exit
thresholds plus a minimum dwell time stop the label flapping.
"""
# REUSE-CHECKED: regime|realised vol|hysteresis across repo -> kitequant/regime.py is a daily
# trend/vol regime on daily bars; this is an intraday second-level online version.

from __future__ import annotations

import math
from collections import deque
from typing import Any

import numpy as np

CALM, NORMAL, WILD = 0, 1, 2
_PRICE_KEYS = ("price", "ltp", "nifty", "spot", "underlying", "idx_last", "last")
_VIX_KEYS = ("vix", "india_vix", "vix_last")


class _EwVar:
    """Decayed sum of squared log returns over decayed elapsed seconds."""

    def __init__(self, half_life: float) -> None:
        self.k = math.log(2) / half_life
        self.s2 = 0.0
        self.dt = 0.0

    def update(self, r: float, dt: float) -> None:
        a = math.exp(-self.k * dt)
        self.s2 = self.s2 * a + r * r
        self.dt = self.dt * a + dt

    def rate(self) -> float:
        """Variance per second (nan until some time has accumulated)."""
        return self.s2 / self.dt if self.dt > 0 else float("nan")


class _Ranker:
    """Percentile rank of a value against a rolling history (sorted copy rebuilt lazily)."""

    def __init__(self, maxlen: int) -> None:
        self.hist: deque[float] = deque(maxlen=maxlen)
        self._sorted: np.ndarray | None = None

    def add(self, v: float) -> None:
        if np.isfinite(v):
            self.hist.append(float(v))
            self._sorted = None

    def pct(self, v: float) -> float:
        if not np.isfinite(v) or len(self.hist) < 30:
            return 0.5
        if self._sorted is None:
            self._sorted = np.sort(np.fromiter(self.hist, float))
        lo = np.searchsorted(self._sorted, v, side="left")
        hi = np.searchsorted(self._sorted, v, side="right")
        return float((lo + hi) / 2 / len(self._sorted))  # mid-rank: ties give 0.5


class Regime:
    def __init__(
        self,
        hl_short: float = 300.0,
        hl_long: float = 3600.0,
        hist_len: int = 375 * 40,
        enter_wild: float = 0.80,
        exit_wild: float = 0.70,
        enter_calm: float = 0.25,
        exit_calm: float = 0.35,
        min_dwell: float = 180.0,
        eff_window: float = 1800.0,
        price_key: str | None = None,
        vix_key: str | None = None,
    ) -> None:
        self.v5 = _EwVar(hl_short)
        self.v60 = _EwVar(hl_long)
        self.r5 = _Ranker(hist_len)
        self.r60 = _Ranker(hist_len)
        self.rvix = _Ranker(hist_len)
        self.enter_wild, self.exit_wild = enter_wild, exit_wild
        self.enter_calm, self.exit_calm = enter_calm, exit_calm
        self.min_dwell = min_dwell
        self.eff_window = eff_window
        self.price_key, self.vix_key = price_key, vix_key
        self.state = NORMAL
        self.since = -math.inf
        self.last_ts: float | None = None
        self.last_px: float | None = None
        self.vix = float("nan")
        self.score = 0.5
        self.trend_eff = 0.0
        self._path: deque[tuple[float, float, float]] = deque()  # (ts, price, |dprice|)
        self._path_len = 0.0
        self._last_min: int | None = None
        self.n_switches = 0

    # ---------------------------------------------------------------- inputs
    def _from_fv(self, fv: Any) -> tuple[float | None, float | None, float | None]:
        names = list(getattr(fv, "names", []))
        x = np.asarray(getattr(fv, "x", []), dtype=float)
        ts = getattr(fv, "ts", None)

        def pick(key: str | None, cands: tuple[str, ...]) -> float | None:
            for k in (key,) if key else cands:
                if k in names:
                    return float(x[names.index(k)])
            return None

        return ts, pick(self.price_key, _PRICE_KEYS), pick(self.vix_key, _VIX_KEYS)

    def update(
        self,
        fv: Any = None,
        *,
        ts: float | None = None,
        price: float | None = None,
        vix: float | None = None,
    ) -> int:
        """Feed one observation; returns the regime (0 calm, 1 normal, 2 wild).
        Pass either a FeatureVector-like `fv` (names, x, ts; the price is read from
        `price_key` or a standard name) or explicit ts/price/vix."""
        if fv is not None:
            fts, fpx, fvx = self._from_fv(fv)
            ts = fts if ts is None else ts
            price = fpx if price is None else price
            vix = fvx if vix is None else vix
        if ts is None or price is None or not np.isfinite(price) or price <= 0:
            return self.state
        ts = float(ts)
        if vix is not None and np.isfinite(vix) and vix > 0:
            self.vix = float(vix)
        if self.last_ts is not None and ts > self.last_ts and self.last_px:
            dt = ts - self.last_ts
            if dt > 3 * 3600:  # overnight / gap: restart the clocks without a giant return
                dt = 60.0
                r = 0.0
            else:
                r = math.log(price / self.last_px)
            self.v5.update(r, dt)
            self.v60.update(r, dt)
        elif self.last_ts is not None and ts < self.last_ts:
            return self.state  # out-of-order: ignore
        self.last_ts, self.last_px = ts, float(price)
        step = abs(float(price) - self._path[-1][1]) if self._path else 0.0
        self._path.append((ts, float(price), step))
        self._path_len += step
        while self._path and self._path[0][0] < ts - self.eff_window:
            self._path.popleft()
            if self._path:  # the new head's step now lies outside the window
                self._path_len -= self._path[0][2]
                self._path[0] = (self._path[0][0], self._path[0][1], 0.0)
        self._update_eff()
        rv5, rv60 = self.v5.rate(), self.v60.rate()
        minute = int(ts // 60)
        if minute != self._last_min:  # one history sample per minute keeps ranks comparable
            self._last_min = minute
            self.r5.add(rv5)
            self.r60.add(rv60)
            self.rvix.add(self.vix)
        s = 0.4 * self.r5.pct(rv5) + 0.4 * self.r60.pct(rv60)
        s += 0.2 * (self.rvix.pct(self.vix) if np.isfinite(self.vix) else 0.5)
        if self.trend_eff > 0.6 and s > 0.5:
            s = min(1.0, s + 0.1)
        self.score = s
        self._transition(ts, s)
        return self.state

    def _update_eff(self) -> None:
        if len(self._path) < 3 or self._path_len <= 1e-12:
            self.trend_eff = 0.0
            return
        net = abs(self._path[-1][1] - self._path[0][1])
        self.trend_eff = float(min(1.0, net / self._path_len))

    def _transition(self, ts: float, s: float) -> None:
        cur = self.state
        if cur == WILD:
            target = WILD if s >= self.exit_wild else (CALM if s <= self.enter_calm else NORMAL)
        elif cur == CALM:
            target = CALM if s <= self.exit_calm else (WILD if s >= self.enter_wild else NORMAL)
        else:
            target = WILD if s >= self.enter_wild else (CALM if s <= self.enter_calm else NORMAL)
        if target != cur and ts - self.since >= self.min_dwell:
            self.state, self.since = target, ts
            self.n_switches += 1

    # ---------------------------------------------------------------- seeding
    def seed_from_minutes(self, close: Any, vix: Any = None, ts: Any = None) -> None:
        """Warm the percentile history (and the EW variances) from 1-minute bars.
        close/vix: arrays or Series; ts: epoch seconds (defaults to Series DatetimeIndex)."""
        import pandas as pd

        if ts is None and isinstance(close, pd.Series):
            ts = close.index.view("int64") / 1e9 if close.index.dtype.kind == "M" else None
        c = np.asarray(close, dtype=float)
        t = np.asarray(ts, dtype=float) if ts is not None else np.arange(len(c)) * 60.0
        v = np.asarray(vix, dtype=float) if vix is not None else np.full(len(c), np.nan)
        state, since = self.state, self.since
        for i in range(len(c)):
            self.update(ts=t[i], price=c[i], vix=v[i])
        self.state, self.since = state, since  # seeding never decides the live label
        self.n_switches = 0

    def info(self) -> dict[str, float]:
        return {
            "regime": self.state,
            "score": self.score,
            "rv5m_ann": math.sqrt(max(self.v5.rate(), 0) * 6.25 * 3600 * 252)
            if np.isfinite(self.v5.rate())
            else float("nan"),
            "rv1h_ann": math.sqrt(max(self.v60.rate(), 0) * 6.25 * 3600 * 252)
            if np.isfinite(self.v60.rate())
            else float("nan"),
            "vix": self.vix,
            "trend_eff": self.trend_eff,
        }
