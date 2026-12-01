"""Replays of the streaming brain (docs/23, owner RUN). PAPER only.

`kq stream-replay --day D`                       recorded ticks (real quotes, latency fills)
`kq stream-replay --minute-from A --minute-to B` years of 1-min lake data, MODEL-PRICED options
`--policy random`                                 random entries at the brain's trade frequency
Outputs runs/stream-replay/<label>/{trades.csv, metrics.json}.
"""
# REUSE-CHECKED: replay|metrics|max drawdown across repo -> lab.replay / labsynth replay the
# minute brain; backtest.metrics works on the bar engine's Trade objects. This drives Engine.

from __future__ import annotations

import csv
import hashlib
import json
import math
import time as _time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from kitequant.core.timeutil import IST
from kitequant.costs import CostModel
from kitequant.stream.book import SecondBook, Universe
from kitequant.stream.engine import Engine, EngineConfig, run
from kitequant.stream.ticks import IST_OFFSET_S, MinuteReplaySource, ReplaySource

OUT = Path("runs") / "stream-replay"


# ------------------------------------------------------------------ Pro bias (causal)
@lru_cache(maxsize=1)
def _positions() -> tuple[tuple[date, float, float], ...]:
    from kitequant.options.proswing import load_positions

    return tuple(load_positions())


def pro_bias_for(day: date) -> int:
    """Pro-positioning bias known BEFORE `day` opens (participant files dated < day)."""
    from kitequant.options.proswing import active_bias

    rows = [r for r in _positions() if r[0] < day]
    try:
        return int(active_bias(rows)[0])
    except Exception:
        return 0


# ------------------------------------------------------------------ priors
class MinutePrior:
    """Precomputed prior scores for minute replay (vectorised, causal: row t uses rows <= t)."""

    def __init__(
        self, start: date, end: date, oos: bool = True, cache: Path = OUT / "prior_wf"
    ) -> None:
        """oos=True (default): each calendar year is scored by a fold model trained only on
        data before that year (1-day embargo, same recipe as prior.train_prior) - the shipped
        models/stream_prior_h*.txt were fitted on ALL years, so using them on 2024-26 would be
        in-sample. Fold models are cached under `cache`."""
        from kitequant.stream.prior import (
            PriorModel,
            features_from_minutes,
            load_fut_daily,
            load_lake_minutes,
        )

        pm = PriorModel()
        fut = load_fut_daily()
        if oos:
            raw = load_lake_minutes(None, str(end + timedelta(days=1)))
        else:
            raw = load_lake_minutes(str(start - timedelta(days=15)), str(end + timedelta(days=1)))
        X = features_from_minutes(raw, fut)
        keys = (X.index.to_numpy("datetime64[s]").astype(np.int64) - IST_OFFSET_S + 60).astype(
            np.int64
        )
        lo = pd.Timestamp(start - timedelta(days=15))
        use = X.index >= lo
        self.scores: dict[int, np.ndarray] = {}
        self.oos = oos
        for h, b in pm.boosters.items():
            names = pm.meta[h]["features"]
            out = np.full(int(use.sum()), np.nan, dtype=np.float32)
            if not oos:
                p = b.predict(X.loc[use, names])
                out[:] = np.clip(p[:, 2] - p[:, 0], -1, 1)
            else:
                yrs = X.index[use].year.to_numpy()
                for y in sorted(set(yrs.tolist())):
                    mdl = self._fold(h, int(y), X, raw, names, cache)
                    sel = yrs == y
                    p = mdl.predict(X.loc[use, names][sel])
                    out[sel] = np.clip(p[:, 2] - p[:, 0], -1, 1)
            self.scores[h] = out
        self.keys = keys[use]
        self.pos = {int(k): i for i, k in enumerate(self.keys)}

    @staticmethod
    def _fold(
        h: int, year: int, X: pd.DataFrame, raw: pd.DataFrame, names: list[str], cache: Path
    ) -> Any:
        import lightgbm as lgb

        from kitequant.stream.prior import LGB_PARAMS, N_ROUNDS, make_labels

        f = cache / f"h{h}_y{year}.txt"
        if f.exists():
            return lgb.Booster(model_file=str(f))
        lab = make_labels(raw, h)
        mins = X["tod"].to_numpy()
        keep = (mins >= 5) & (mins % 5 == 0) & np.isfinite(lab["label"].to_numpy())
        keep &= np.isfinite(X["rv_60"].to_numpy())
        keep &= X.index < pd.Timestamp(f"{year}-01-01") - pd.Timedelta(days=1)
        mdl = lgb.train(
            LGB_PARAMS,
            lgb.Dataset(X.loc[keep, names], lab["label"][keep]),
            num_boost_round=N_ROUNDS,
        )
        cache.mkdir(parents=True, exist_ok=True)
        mdl.save_model(str(f))
        return mdl

    def __call__(self, ts: float) -> dict[int, float] | None:
        i = self.pos.get(int(ts))
        if i is None:
            return None
        return {h: float(s[i]) for h, s in self.scores.items()}


class LivePrior:
    """Prior on the live / recorded stream: minute OHLC from the book's 1-s ring, seeded with
    lake minutes before the day; scores the last closed minute once a minute."""

    def __init__(
        self, book: SecondBook, day: date, keep: int = 1600, hist: pd.DataFrame | None = None
    ) -> None:
        """hist: optional seed frame (naive-IST DatetimeIndex; open/high/low/close/bank_close/
        vix_close) of minutes strictly before the stream starts; default = lake before `day`."""
        from kitequant.stream.prior import PriorModel, load_fut_daily, load_lake_minutes

        self.pm = PriorModel()
        self.book = book
        self.keep = keep
        if hist is None:
            try:
                hist = load_lake_minutes(str(day - timedelta(days=12)), None)
                hist = hist[hist.index < pd.Timestamp(day)]
            except Exception:
                hist = pd.DataFrame()
        self.rows: list[tuple[pd.Timestamp, float, float, float, float, float, float]] = [
            (ix, r.open, r.high, r.low, r.close, r.bank_close, r.vix_close)
            for ix, r in hist.tail(keep).iterrows()
        ]
        try:
            self.fut = load_fut_daily()
        except Exception:
            self.fut = None
        self.last_ms = 0.0

    def _bar(self, ts: float) -> None:
        b, uni = self.book, self.book.uni
        m_end = (int(ts) // 60) * 60
        sel = (b.s_ts > m_end - 60) & (b.s_ts <= m_end)
        if not sel.any() or uni.nifty < 0:
            return
        order = np.argsort(b.s_ts[sel])
        px = b.s_last[sel][order, uni.nifty]
        px = px[np.isfinite(px) & (px > 0)]
        if not len(px):
            return
        bank = b.s_last[sel][order, uni.bank][-1] if uni.bank >= 0 else math.nan
        vix = b.s_last[sel][order, uni.vix][-1] if uni.vix >= 0 else math.nan
        stamp = pd.Timestamp(datetime.fromtimestamp(m_end - 60, IST).replace(tzinfo=None))
        if self.rows and self.rows[-1][0] >= stamp:
            return
        self.rows.append((stamp, px[0], px.max(), px.min(), px[-1], bank, vix))
        if len(self.rows) > self.keep:
            self.rows = self.rows[-self.keep :]

    def job(self, ts: float) -> Any:
        """Build the just-closed minute bar now (main thread, cheap) and return a closure that
        scores a frozen copy of the buffer (safe to run on a worker thread)."""
        self._bar(ts)
        if len(self.rows) < 60:
            return None
        rows = list(self.rows)
        return lambda: self._score(rows)

    def _score(self, rows: list[Any]) -> dict[int, float]:
        from kitequant.stream.prior import features_from_minutes

        t0 = _time.perf_counter()
        df = pd.DataFrame(
            rows, columns=["date", "open", "high", "low", "close", "bank_close", "vix_close"]
        ).set_index("date")
        df[["bank_close", "vix_close"]] = df[["bank_close", "vix_close"]].ffill()
        feats = features_from_minutes(df, self.fut)
        out = self.pm.scores(feats.iloc[-1])
        self.last_ms = (_time.perf_counter() - t0) * 1e3
        return out

    def __call__(self, ts: float) -> dict[int, float] | None:
        fn = self.job(ts)
        return fn() if fn is not None else None


# ------------------------------------------------------------------ metrics
def metrics(trades: list[dict[str, Any]], capital: float = 20_000.0) -> dict[str, Any]:
    n = len(trades)
    if not n:
        return {
            "trades": 0,
            "wins": 0,
            "win_rate": None,
            "net": 0.0,
            "per_trade": None,
            "max_dd": 0.0,
            "per_year": {},
        }
    net = np.array([t["net"] for t in trades])
    eq = np.cumsum(net)
    dd = float((np.maximum.accumulate(np.r_[0.0, eq]) - np.r_[0.0, eq]).max())
    per_year: dict[str, dict[str, float]] = {}
    for t in trades:
        y = t["day"][:4]
        d = per_year.setdefault(y, {"trades": 0, "wins": 0, "net": 0.0})
        d["trades"] += 1
        d["wins"] += int(t["net"] > 0)
        d["net"] += t["net"]
    for d in per_year.values():
        d["net"] = round(float(d["net"]), 2)
        d["per_trade"] = round(d["net"] / d["trades"], 2)
        d["win_rate"] = round(d["wins"] / d["trades"], 3)
    days = sorted({t["day"] for t in trades})
    return {
        "trades": n,
        "wins": int((net > 0).sum()),
        "win_rate": round(float((net > 0).mean()), 3),
        "net": round(float(net.sum()), 2),
        "per_trade": round(float(net.mean()), 2),
        "gross": round(float(sum(t["gross"] for t in trades)), 2),
        "charges": round(float(sum(t["charges"] for t in trades)), 2),
        "max_dd": round(dd, 2),
        "days_traded": len(days),
        "worst_trade": round(float(net.min()), 2),
        "best_trade": round(float(net.max()), 2),
        "max_worst_case_rs": round(max(t["worst_case_rs"] for t in trades), 2),
        "reasons": dict(pd.Series([t["reason"] for t in trades]).value_counts().items()),
        "per_year": per_year,
        "capital": capital,
    }


def trades_hash(trades: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(trades, sort_keys=True).encode()).hexdigest()[:16]


def save(label: str, eng: Engine, extra: dict[str, Any], root: Path = OUT) -> dict[str, Any]:
    d = root / label
    d.mkdir(parents=True, exist_ok=True)
    tr = eng.all_trades
    with (d / "trades.csv").open("w", newline="", encoding="utf-8") as fh:
        if tr:
            w = csv.DictWriter(fh, fieldnames=list(tr[0]))
            w.writeheader()
            w.writerows(tr)
    m = metrics(tr, eng.cfg.risk.capital)
    lat = np.array(eng.lat_ms) if eng.lat_ms else np.zeros(1)
    m.update(extra)
    m.update(
        {
            "hash": trades_hash(tr),
            "eligible_s": eng.eligible,
            "entries": eng.entries,
            "rejects": eng.rejects,
            "latency_ms": {
                "p50": round(float(np.percentile(lat, 50)), 3),
                "p99": round(float(np.percentile(lat, 99)), 3),
                "max": round(float(lat.max()), 2),
            },
            "online_loss": {str(h): r for h, r in eng.model.loss_report().items()},
            "calibration_ic": {str(h): r for h, r in eng.policy.cal.report().items()},
        }
    )
    (d / "metrics.json").write_text(json.dumps(m, indent=1, default=str), "utf-8")
    return m


# ------------------------------------------------------------------ drivers
def tick_engine(
    day: date,
    costs: CostModel,
    cfg: EngineConfig,
    *,
    prior: bool = True,
    root: Path = Path("data") / "raw",
    out_dir: Path | None = None,
) -> tuple[Engine, ReplaySource]:
    src = ReplaySource(day, root)
    uni = Universe.from_instruments(src.instruments)
    eng = Engine(uni, costs, cfg, pro_bias=pro_bias_for, out_dir=out_dir)
    if prior:
        try:
            eng.prior_fn = LivePrior(eng.book, day)
        except FileNotFoundError:
            eng.prior_fn = None
    _seed_regime(eng, day)
    first = _first_ts(src)
    if first is not None:
        seed_rules_from_lake(eng, day, first)
    return eng, src


def _first_ts(src: ReplaySource) -> float | None:
    for b in src:
        return min(t.ts for t in b)
    return None


def lake_bars_before(day: date, before_ts: float, days: int = 5) -> list[tuple[float, ...]]:
    """NIFTY 1-min bars from the lake that CLOSED before `before_ts` (causal seed)."""
    from kitequant.stream.prior import load_lake_minutes

    try:
        h = load_lake_minutes(str(day - timedelta(days=days)), None)
    except Exception:
        return []
    t0 = h.index.to_numpy("datetime64[s]").astype(np.int64) - IST_OFFSET_S
    keep = t0 + 60 <= before_ts
    h, t0 = h[keep].tail(400), t0[keep][-400:]
    return [
        (float(a), float(o), float(hi), float(lo), float(c))
        for a, o, hi, lo, c in zip(
            t0,
            h["open"].to_numpy(),
            h["high"].to_numpy(),
            h["low"].to_numpy(),
            h["close"].to_numpy(),
            strict=True,
        )
    ]


def seed_rules_from_lake(eng: Engine, day: date, before_ts: float) -> int:
    return eng.rules.seed(lake_bars_before(day, before_ts))


def _seed_regime(eng: Engine, day: date) -> None:
    try:
        from kitequant.stream.prior import load_lake_minutes

        h = load_lake_minutes(str(day - timedelta(days=45)), None)
        h = h[h.index < pd.Timestamp(day)]
        ts = h.index.to_numpy("datetime64[s]").astype(np.int64) - IST_OFFSET_S + 60
        eng.regime.seed_from_minutes(h["close"].to_numpy(), h["vix_close"].to_numpy(), ts)
    except Exception:
        pass


def replay_day(
    day: date,
    costs: CostModel,
    *,
    policy: str = "brain",
    random_p: float = 0.0,
    seed: int = 7,
    label: str | None = None,
    cfg: EngineConfig | None = None,
    root: Path = Path("data") / "raw",
    save_out: bool = True,
) -> dict[str, Any]:
    cfg = cfg or EngineConfig(mode="tick", status_every_s=None, decisions_log=False)
    cfg.seed = seed
    cfg.random_p = random_p if policy == "random" else 0.0
    eng, src = tick_engine(day, costs, cfg, root=root)
    t0 = _time.time()
    run(eng, src)
    extra = {
        "source": f"recorded ticks {day}",
        "policy": policy,
        "random_p": cfg.random_p,
        "wall_s": round(time_since(t0), 1),
        "model_priced": False,
    }
    lab = label or f"{day}-{policy}"
    return save(lab, eng, extra) if save_out else {"trades": eng.all_trades, "engine": eng}


def time_since(t0: float) -> float:
    return _time.time() - t0


def replay_minutes(
    start: date,
    end: date,
    costs: CostModel,
    *,
    policy: str = "brain",
    random_p: float = 0.0,
    seed: int = 7,
    label: str | None = None,
    warmup_days: int = 30,
    prior: MinutePrior | None = None,
    cfg: EngineConfig | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    cfg = cfg or EngineConfig(mode="minute", status_every_s=None, decisions_log=False)
    cfg.mode = "minute"
    cfg.seed = seed
    cfg.random_p = random_p if policy == "random" else 0.0
    w0 = start - timedelta(days=warmup_days)
    cfg.trade_from = datetime.combine(start, datetime.min.time(), tzinfo=IST).timestamp()
    src = MinuteReplaySource(w0, end)
    uni = Universe.from_instruments(src.instruments)
    pr = prior if prior is not None else MinutePrior(w0, end)
    eng = Engine(uni, costs, cfg, prior=pr, pro_bias=pro_bias_for)
    t0 = _time.time()
    last_print = t0
    n = 0
    from kitequant.stream.ticks import batch_end

    for b in src:
        if not b:
            continue
        eng.on_ticks(b)
        eng.on_second(batch_end(b))
        n += 1
        if verbose and _time.time() - last_print > 60:
            last_print = _time.time()
            print(
                f"  [{policy}] {eng.day_date} steps {n:,} trades {len(eng.all_trades)} "
                f"net Rs {sum(t['net'] for t in eng.all_trades):,.0f} [{time_since(t0):.0f}s]",
                flush=True,
            )
    eng.finish()
    extra = {
        "source": f"minute lake {start}..{end} (warm-up from {w0})",
        "policy": policy,
        "random_p": cfg.random_p,
        "wall_s": round(time_since(t0), 1),
        "steps": n,
        "model_priced": True,
        "note": "options MODEL-PRICED: Black-76, IV = 0.85 x VIX (+skew), 0.5-pt spread",
    }
    return save(label or f"minute-{start}-{end}-{policy}", eng, extra)


def matched_random(brain: dict[str, Any], run_random: Any, tries: int = 3) -> dict[str, Any]:
    """Random baseline at the brain's trade frequency: tune p = entries / eligible seconds."""
    n_b = max(int(brain["trades"]), 1)
    p = n_b / max(int(brain["eligible_s"]), 1)
    res: dict[str, Any] = {}
    for _ in range(tries):
        res = run_random(p)
        n_r = int(res["trades"])
        if n_r and abs(n_r - n_b) / n_b < 0.25:
            break
        p = min(1.0, p * n_b / max(n_r, 1))
    return res
