"""Decision memory for the streaming brain (docs/23, owner LEARN).

Keeps the last N decisions, resolves their markouts at each horizon (signed move in points,
direction * (price - entry)) and on trade close, and turns that history into a small feature
vector the policy can condition on (is the brain currently right? calibrated? on a losing streak?).

Persistence: append-only JSONL (runs/stream/memory.jsonl). Each line is an event:
  {"type": "decision", ...} | {"type": "markout", "id", "h", "ts", "price", "pts"}
  | {"type": "close", "id", "ts", "price", "pnl"}
Reloading replays the events, so a restart resumes with the same features.
"""
# REUSE-CHECKED: decision ledger|markout|jsonl memory across repo -> recorder.py writes ticks,
# lab.py keeps persona trades in its own state; nothing tracks per-decision markouts/calibration.

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

import numpy as np

from kitequant.stream.model import HORIZONS

MEMORY_PATH = Path("runs") / "stream" / "memory.jsonl"
FEATURE_NAMES: list[str] = [
    "mem_n",
    "mem_hit_rate",
    "mem_hit_rate_recent",
    "mem_calib_err",
    "mem_brier",
    "mem_pnl_streak",
    "mem_secs_since_loss",
    "mem_last_dir",
    "mem_last_outcome",
    "mem_markout_mean_pts",
    "mem_closed_pnl",
]
_NO_LOSS_SECS = 86400.0


@dataclass(slots=True)
class MemDecision:
    id: str
    ts: float
    action: int  # +1 long underlying view, -1 short, 0 flat / no-trade
    size: float
    price: float  # underlying reference price at decision time
    confidence: float  # model probability that the direction is right, in [0, 1]
    symbol: str = ""
    fhash: str = ""
    fsummary: dict[str, float] = field(default_factory=dict)
    markouts: dict[int, float] = field(default_factory=dict)  # horizon -> pts
    closed: bool = False
    exit_price: float | None = None
    pnl: float | None = None
    close_ts: float | None = None


def _get(d: Any, key: str, default: Any = None) -> Any:
    if isinstance(d, dict):
        return d.get(key, default)
    return getattr(d, key, default)


def _action(v: Any) -> int:
    if isinstance(v, str):
        s = v.lower()
        if s in ("long", "buy", "up", "ce", "call", "+1", "1"):
            return 1
        if s in ("short", "sell", "down", "pe", "put", "-1"):
            return -1
        return 0
    try:
        return int(np.sign(float(v)))
    except (TypeError, ValueError):
        return 0


def features_hash(x: np.ndarray | None) -> str:
    if x is None:
        return ""
    a = np.ascontiguousarray(np.asarray(x, dtype=np.float32))
    return hashlib.blake2b(a.tobytes(), digest_size=8).hexdigest()


class DecisionMemory:
    """Ledger of the last `maxlen` decisions with horizon markouts and trade-close outcomes."""

    def __init__(
        self,
        path: str | Path | None = MEMORY_PATH,
        maxlen: int = 500,
        horizons: tuple[int, ...] = HORIZONS,
        main_horizon: int = 300,
        recent: int = 20,
        reload: bool = True,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.maxlen = maxlen
        self.horizons = tuple(horizons)
        self.main_horizon = main_horizon if main_horizon in self.horizons else self.horizons[-1]
        self.recent = recent
        self.items: deque[MemDecision] = deque(maxlen=maxlen)
        self._by_id: dict[str, MemDecision] = {}
        self.last_ts = -math.inf
        self.last_loss_ts: float | None = None
        self._seq = 0
        if reload and self.path is not None and self.path.exists():
            self._reload()

    # ------------------------------------------------------------------ persistence
    def _write(self, ev: dict[str, Any]) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, separators=(",", ":")) + "\n")

    def _reload(self) -> None:
        assert self.path is not None
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue  # tolerate a torn last line
                self._apply(ev)

    def _apply(self, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "decision":
            d = MemDecision(
                id=ev["id"],
                ts=ev["ts"],
                action=ev["action"],
                size=ev["size"],
                price=ev["price"],
                confidence=ev["confidence"],
                symbol=ev.get("symbol", ""),
                fhash=ev.get("fhash", ""),
                fsummary=ev.get("fsummary", {}),
            )
            self._add(d)
        elif t == "markout":
            d = self._by_id.get(ev["id"])
            if d is not None:
                d.markouts[int(ev["h"])] = ev["pts"]
                self._note_outcome(ev["ts"], ev["pts"], is_markout=True, d=d, h=int(ev["h"]))
        elif t == "close":
            d = self._by_id.get(ev["id"])
            if d is not None:
                d.closed, d.exit_price, d.pnl, d.close_ts = True, ev["price"], ev["pnl"], ev["ts"]
                self._note_outcome(ev["ts"], ev["pnl"], is_markout=False, d=d)
        self.last_ts = max(self.last_ts, float(ev.get("ts", -math.inf)))
        self._seq += 1

    def _add(self, d: MemDecision) -> None:
        if len(self.items) == self.items.maxlen:
            old = self.items[0]
            self._by_id.pop(old.id, None)
        self.items.append(d)
        self._by_id[d.id] = d

    def _note_outcome(
        self, ts: float, value: float, is_markout: bool, d: MemDecision, h: int | None = None
    ) -> None:
        # a "loss" is a closed trade with pnl < 0, or (when trades are not closed through
        # memory) a main-horizon markout against the decision
        if value < 0 and (not is_markout or h == self.main_horizon):
            self.last_loss_ts = ts if self.last_loss_ts is None else max(self.last_loss_ts, ts)

    # ------------------------------------------------------------------ API
    def record(
        self, decision: Any, x: np.ndarray | None = None, names: list[str] | None = None
    ) -> str:
        """Store a decision (dict / dataclass / object with ts, action, size, price, confidence,
        optional id, symbol). x/names optionally attach a feature hash and a short summary."""
        if is_dataclass(decision) and not isinstance(decision, type):
            decision = asdict(decision)
        ts = float(_get(decision, "ts"))
        did = _get(decision, "id") or f"{int(ts * 1000)}-{self._seq}"
        price = _get(decision, "price", _get(decision, "entry_price", float("nan")))
        summary: dict[str, float] = {}
        if x is not None and names is not None:
            xa = np.asarray(x, dtype=float).ravel()
            order = np.argsort(-np.abs(np.nan_to_num(xa)))[:8]
            summary = {names[i]: round(float(xa[i]), 5) for i in order}
        d = MemDecision(
            id=str(did),
            ts=ts,
            action=_action(_get(decision, "action", _get(decision, "side", 0))),
            size=float(_get(decision, "size", _get(decision, "qty", 0.0)) or 0.0),
            price=float(price),
            confidence=float(_get(decision, "confidence", 0.5) or 0.5),
            symbol=str(_get(decision, "symbol", "") or ""),
            fhash=features_hash(x),
            fsummary=summary,
        )
        ev = {
            "type": "decision",
            **{
                k: v
                for k, v in asdict(d).items()
                if k
                in (
                    "id",
                    "ts",
                    "action",
                    "size",
                    "price",
                    "confidence",
                    "symbol",
                    "fhash",
                    "fsummary",
                )
            },
        }
        self._apply(ev)
        self._write(ev)
        return d.id

    def resolve(self, ts: float, prices: float | dict[str, float]) -> int:
        """Fill horizon markouts for decisions whose horizon has elapsed by ts, using the price
        seen at ts. prices: a float (the underlying) or {symbol: price}. Returns #markouts."""
        self.last_ts = max(self.last_ts, ts)
        n = 0
        for d in self.items:
            if d.action == 0 or len(d.markouts) == len(self.horizons):
                continue
            p = (
                prices.get(d.symbol, prices.get("", float("nan")))
                if isinstance(prices, dict)
                else prices
            )
            if p is None or not np.isfinite(p):
                continue
            for h in self.horizons:
                if h not in d.markouts and d.ts + h <= ts:
                    pts = float(d.action * (p - d.price))
                    ev = {
                        "type": "markout",
                        "id": d.id,
                        "h": h,
                        "ts": ts,
                        "price": float(p),
                        "pts": round(pts, 4),
                    }
                    self._apply(ev)
                    self._write(ev)
                    n += 1
        return n

    def close(self, decision_id: str, ts: float, exit_price: float, pnl: float) -> None:
        """Record the realised outcome of the trade opened by `decision_id` (pnl in rupees)."""
        if decision_id not in self._by_id:
            return
        ev = {
            "type": "close",
            "id": decision_id,
            "ts": float(ts),
            "price": float(exit_price),
            "pnl": float(pnl),
        }
        self._apply(ev)
        self._write(ev)

    # ------------------------------------------------------------------ features
    @staticmethod
    def names() -> list[str]:
        return list(FEATURE_NAMES)

    def _outcome(self, d: MemDecision) -> float | None:
        """+1 right / -1 wrong / None unresolved: closed pnl if any, else main-horizon markout,
        else the longest resolved markout."""
        if d.closed and d.pnl is not None:
            return float(np.sign(d.pnl))
        if self.main_horizon in d.markouts:
            return float(np.sign(d.markouts[self.main_horizon]))
        if d.markouts:
            return float(np.sign(d.markouts[max(d.markouts)]))
        return None

    def features(self, now: float | None = None) -> np.ndarray:
        now = self.last_ts if now is None else now
        acted = [d for d in self.items if d.action != 0]
        res = [(d, o) for d in acted if (o := self._outcome(d)) is not None]
        hits = np.array([o > 0 for _, o in res], dtype=float)
        conf = np.array([d.confidence for d, _ in res], dtype=float)
        hit_rate = float(hits.mean()) if len(hits) else 0.5
        hit_recent = float(hits[-self.recent :].mean()) if len(hits) else 0.5
        calib = float(conf.mean() - hits.mean()) if len(hits) else 0.0
        brier = float(((conf - hits) ** 2).mean()) if len(hits) else 0.25
        streak = 0
        for _, o in reversed(res):
            if o == 0:
                break
            if streak == 0 or np.sign(streak) == o:
                streak += int(o)
            else:
                break
        since = (
            float(min(max(now - self.last_loss_ts, 0.0), _NO_LOSS_SECS))
            if self.last_loss_ts is not None and np.isfinite(now)
            else _NO_LOSS_SECS
        )
        last_dir = float(acted[-1].action) if acted else 0.0
        last_out = self._outcome(acted[-1]) if acted else None
        mk = [d.markouts[self.main_horizon] for d in acted if self.main_horizon in d.markouts]
        mk_mean = float(np.mean(mk[-self.recent :])) if mk else 0.0
        closed_pnl = float(sum(d.pnl for d in acted if d.closed and d.pnl is not None))
        return np.array(
            [
                len(acted),
                hit_rate,
                hit_recent,
                calib,
                brier,
                streak,
                since,
                last_dir,
                0.0 if last_out is None else last_out,
                mk_mean,
                closed_pnl,
            ],
            dtype=np.float32,
        )

    def feature_dict(self, now: float | None = None) -> dict[str, float]:
        return dict(zip(FEATURE_NAMES, self.features(now).tolist(), strict=True))
