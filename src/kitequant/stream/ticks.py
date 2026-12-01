"""Tick model and tick sources for the streaming brain.

- `Tick`: one market update, epoch-second timestamp, optional 5-level depth.
- `iter_gz_lines`: zlib streaming gzip reader that survives a missing end marker (the recorder's
  file is still being written) and multiple gzip members (the recorder appends in "at" mode).
- `ReplaySource(day)`: merges every `ticks-*.jsonl.gz` of a recorded day, time-ordered, batched
  per exchange second, with `instruments-*.json` as the token map.
- `MinuteReplaySource(start, end)`: one synthetic tick per instrument per minute from the 1-min
  lake (no depth) so years of history flow through the same book/feature engine.

Read-only data; places no orders.
"""
# REUSE-CHECKED: gzip|jsonl|replay|Tick across repo -> recorder.py writes the format (no reader);
# core.types.Tick is datetime/symbol based without depth. This is the token/epoch streaming reader.

from __future__ import annotations

import contextlib
import csv
import heapq
import json
import math
import re
import zlib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pandas as pd

from kitequant.core.timeutil import IST

IST_OFFSET_S = 19800  # +05:30
INDEX_TOKENS = {"NIFTY 50": 256265, "NIFTY BANK": 260105, "INDIA VIX": 264969}


@dataclass(slots=True)
class Tick:
    """One market update. `ts` is epoch seconds: receive time `r` when present, else exchange `t`.

    `vol` is cumulative day volume, `bq`/`sq` total bid/ask quantity, `bids`/`asks` are (5, 2)
    arrays of (price, qty) or None (index ticks / minute synthesis). `ohlc` is the feed's day
    (open, high, low, prev close) when present.
    """

    token: int
    ts: float
    ltp: float
    vol: float | None = None
    oi: float | None = None
    bq: float | None = None
    sq: float | None = None
    bids: np.ndarray | None = None
    asks: np.ndarray | None = None
    ohlc: tuple[float, float, float, float] | None = None


class TickSource(Protocol):
    """Anything that yields time-ordered batches of ticks (one batch per second or minute)."""

    def __iter__(self) -> Iterator[list[Tick]]: ...


def batch_end(batch: list[Tick]) -> float:
    """The roll time for a batch: end of the (whole) second its ticks belong to."""
    return float(math.floor(max(t.ts for t in batch)) + 1)


# ---------------------------------------------------------------- gzip / jsonl


def iter_gz_lines(path: Path, chunk: int = 1 << 20) -> Iterator[bytes]:
    """Yield raw lines of a (possibly truncated, possibly multi-member) gzip file.

    A truncated tail (no end marker, half a deflate block, half a line) is tolerated: everything
    that decompresses is yielded, a final partial line is yielded too (the parser drops it if it
    is not valid JSON). Corrupt data after a good prefix stops the read instead of raising.
    """
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    buf = b""
    with Path(path).open("rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            while data:
                try:
                    out = d.decompress(data)
                except zlib.error:
                    data = b""
                    out = b""
                    fh.seek(0, 2)  # stop: unreadable tail
                buf += out
                if d.eof:
                    data = d.unused_data
                    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    if data and not data.startswith(b"\x1f\x8b"):
                        data = b""  # trailing garbage, not another member
                else:
                    data = b""
            if b"\n" in buf:
                lines = buf.split(b"\n")
                buf = lines.pop()
                yield from lines
    with contextlib.suppress(zlib.error):
        buf += d.flush()
    if buf.strip():
        yield buf


def _levels(side: list[list[float]]) -> np.ndarray:
    a = np.zeros((5, 2), dtype=np.float64)
    for i, lv in enumerate(side[:5]):
        a[i, 0] = lv[0] or 0.0
        a[i, 1] = lv[1] or 0.0
    return a


class TickParser:
    """Compact recorder JSON -> `Tick`, with an ISO-timestamp cache (timestamps repeat a lot)."""

    def __init__(self) -> None:
        self._tcache: dict[str, float] = {}

    def epoch(self, iso: str) -> float:
        v = self._tcache.get(iso)
        if v is None:
            v = datetime.fromisoformat(iso).timestamp()
            if len(self._tcache) > 100_000:
                self._tcache.clear()
            self._tcache[iso] = v
        return v

    def parse(self, line: bytes | str) -> Tick | None:
        """Parse one jsonl line; None for blank, broken or price-less lines."""
        try:
            rec = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(rec, dict):
            return None
        return self.from_record(rec)

    def from_record(self, rec: Mapping[str, Any]) -> Tick | None:
        p = rec.get("p")
        if p is None or "k" not in rec:
            return None
        r = rec.get("r")
        if r is not None:
            ts = float(r)
        elif rec.get("t"):
            ts = self.epoch(str(rec["t"]))
        else:
            return None
        bids = asks = None
        d = rec.get("d")
        if d and len(d) == 2:
            bids, asks = _levels(d[0]), _levels(d[1])
        o = rec.get("o")
        ohlc = None
        if o and len(o) == 4 and all(x is not None for x in o):
            ohlc = (float(o[0]), float(o[1]), float(o[2]), float(o[3]))
        return Tick(
            token=int(rec["k"]),
            ts=ts,
            ltp=float(p),
            vol=_f(rec.get("v")),
            oi=_f(rec.get("oi")),
            bq=_f(rec.get("bq")),
            sq=_f(rec.get("sq")),
            bids=bids,
            asks=asks,
            ohlc=ohlc,
        )


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


def iter_file_ticks(path: Path) -> Iterator[Tick]:
    """All parseable ticks of one recorder file, in file order."""
    parser = TickParser()
    for line in iter_gz_lines(path):
        t = parser.parse(line)
        if t is not None:
            yield t


def load_instruments(day_dir: Path) -> dict[int, dict[str, Any]]:
    """Merge every instruments-*.json of a day (later files win) -> token -> metadata."""
    out: dict[int, dict[str, Any]] = {}
    for p in sorted(Path(day_dir).glob("instruments-*.json")):
        try:
            raw = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        for k, v in raw.items():
            out[int(k)] = dict(v)
    return out


def batch_by_second(ticks: Iterable[Tick]) -> Iterator[list[Tick]]:
    """Group a (near) time-ordered stream into per-second batches; never goes back in time.

    A tick older than the open batch's second is clamped into the open batch (ts set to its
    second) so batches stay strictly increasing.
    """
    cur: list[Tick] = []
    cs = -1
    for t in ticks:
        s = math.floor(t.ts)
        if s > cs:
            if cur:
                yield cur
            cur = [t]
            cs = s
        else:
            if s < cs:
                t.ts = float(cs)
            cur.append(t)
    if cur:
        yield cur


class ReplaySource:
    """Recorded day replay: `for batch in ReplaySource(date(2026, 11, 25)): ...`.

    `start`/`end` (IST "HH:MM[:SS]") optionally clip the session. `instruments` holds the token map.
    """

    def __init__(
        self,
        day: date | str,
        root: Path = Path("data") / "raw",
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> None:
        self.day = day if isinstance(day, date) else date.fromisoformat(str(day))
        self.day_dir = Path(root) / f"{self.day:%Y-%m-%d}"
        self.files = sorted(self.day_dir.glob("ticks-*.jsonl.gz"))
        self.instruments = load_instruments(self.day_dir)
        base = datetime.combine(self.day, datetime.min.time(), tzinfo=IST).timestamp()
        self.t0 = base + _hms(start) if start else -math.inf
        self.t1 = base + _hms(end) if end else math.inf

    def ticks(self) -> Iterator[Tick]:
        """All ticks of the day, merged across files by time."""
        streams = [iter_file_ticks(f) for f in self.files]
        for t in heapq.merge(*streams, key=lambda x: x.ts):
            if self.t0 <= t.ts < self.t1:
                yield t

    def __iter__(self) -> Iterator[list[Tick]]:
        return batch_by_second(self.ticks())


def _hms(s: str) -> float:
    parts = [int(x) for x in s.split(":")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]


# ---------------------------------------------------------------- minute lake

_MONTHS = {
    m: i
    for i, m in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1
    )
}
_WEEKLY = re.compile(r"^NIFTY(\d\d)([1-9OND])(\d\d)(\d+)(CE|PE)$")
_MONTHLY = re.compile(r"^NIFTY(\d\d)([A-Z]{3})(\d+)(CE|PE)$")


def _last_weekday(y: int, m: int, weekday: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def parse_nifty_option(sym: str) -> dict[str, Any] | None:
    """NIFTY option tradingsymbol -> {expiry, strike, type}. Monthly expiry = last Tuesday."""
    m = _WEEKLY.match(sym)
    if m:
        yy, mc, dd, k, typ = m.groups()
        month = {"O": 10, "N": 11, "D": 12}.get(mc) or int(mc)
        exp = date(2000 + int(yy), month, int(dd))
        return {"expiry": str(exp), "strike": float(k), "type": typ}
    m = _MONTHLY.match(sym)
    if m and m.group(2) in _MONTHS:
        yy, mon, k, typ = m.groups()
        exp = _last_weekday(2000 + int(yy), _MONTHS[mon], 1)
        return {"expiry": str(exp), "strike": float(k), "type": typ}
    return None


class MinuteReplaySource:
    """Synthesise one tick per instrument per minute from `data/lake/kite` 1-min bars.

    A bar stamped HH:MM covers [HH:MM, HH:MM+1); its close is only known at the end, so the tick is
    stamped HH:MM:59 (causal). `vol` is cumulative day volume, `oi` comes from the bar when the file
    has it. No depth. Instruments: NIFTY 50, NIFTY BANK, INDIA VIX (minute/), the NIFTY continuous
    future (futcont/NIFTY_minute.parquet, only if present), the 50 stocks (config/nifty50.csv) and,
    with `options=True`, NIFTY option files from options/ (recent contracts only).
    """

    FUT_TOKEN = 1
    EQ_TOKEN0 = 1_000_000
    OPT_TOKEN0 = 3_000_000

    def __init__(
        self,
        start: date | str,
        end: date | str,
        lake: Path = Path("data") / "lake" / "kite",
        *,
        stocks: bool = True,
        options: bool = False,
        constituents: Path = Path("config") / "nifty50.csv",
        chunk_days: int = 92,
    ) -> None:
        self.start = start if isinstance(start, date) else date.fromisoformat(str(start))
        self.end = end if isinstance(end, date) else date.fromisoformat(str(end))
        self.lake = Path(lake)
        self.chunk_days = chunk_days
        self.files: dict[int, Path] = {}
        self.instruments: dict[int, dict[str, Any]] = {}
        names = {"NIFTY 50": "NIFTY_50", "NIFTY BANK": "NIFTY_BANK", "INDIA VIX": "INDIA_VIX"}
        for sym, fname in names.items():
            self._add(
                INDEX_TOKENS[sym],
                self.lake / "minute" / f"{fname}.parquet",
                {"sym": sym, "kind": "index"},
            )
        self._add(
            self.FUT_TOKEN,
            self.lake / "futcont" / "NIFTY_minute.parquet",
            {"sym": "NIFTYFUTCONT", "kind": "fut", "expiry": None},
        )
        if stocks and constituents.exists():
            with constituents.open(encoding="utf-8") as fh:
                syms = [r["Symbol"].strip() for r in csv.DictReader(fh) if r.get("Symbol")]
            for i, s in enumerate(syms):
                fn = s.replace("&", "_")
                self._add(
                    self.EQ_TOKEN0 + i,
                    self.lake / "minute" / f"{fn}.parquet",
                    {"sym": s, "kind": "stock"},
                )
        if options:
            for i, p in enumerate(sorted((self.lake / "options").glob("NIFTY*.parquet"))):
                meta = parse_nifty_option(p.stem)
                if meta:
                    self._add(self.OPT_TOKEN0 + i, p, {"sym": p.stem, "kind": "opt", **meta})

    def _add(self, token: int, path: Path, meta: dict[str, Any]) -> None:
        if path.exists():
            self.files[token] = path
            self.instruments[token] = meta

    def _chunk(self, d0: date, d1: date) -> Iterator[list[Tick]]:
        lo, hi = pd.Timestamp(d0), pd.Timestamp(d1)
        toks, mins, closes, vols, ois = [], [], [], [], []
        for tok, path in self.files.items():
            try:
                df = pd.read_parquet(path, filters=[("date", ">=", lo), ("date", "<", hi)])
            except (OSError, ValueError):
                continue
            if df.empty:
                continue
            dt = pd.to_datetime(df["date"])
            if dt.dt.tz is not None:
                dt = dt.dt.tz_convert(IST).dt.tz_localize(None)
            m = dt.to_numpy("datetime64[s]").astype(np.int64) - IST_OFFSET_S  # epoch of bar start
            v = df["volume"].to_numpy(np.float64) if "volume" in df else np.zeros(len(df))
            day = (m + IST_OFFSET_S) // 86400
            cum = pd.Series(v).groupby(day).cumsum().to_numpy()
            oi = df["oi"].to_numpy(np.float64) if "oi" in df else np.full(len(df), np.nan)
            toks.append(np.full(len(df), tok, np.int64))
            mins.append(m)
            closes.append(df["close"].to_numpy(np.float64))
            vols.append(cum)
            ois.append(oi)
        if not toks:
            return
        tk, mn, cl = np.concatenate(toks), np.concatenate(mins), np.concatenate(closes)
        vo, oi = np.concatenate(vols), np.concatenate(ois)
        order = np.lexsort((tk, mn))
        tk, mn, cl, vo, oi = tk[order], mn[order], cl[order], vo[order], oi[order]
        cuts = np.flatnonzero(np.diff(mn)) + 1
        for a, b in zip(np.r_[0, cuts], np.r_[cuts, len(mn)], strict=True):
            ts = float(mn[a] + 59)
            yield [
                Tick(
                    token=int(tk[i]),
                    ts=ts,
                    ltp=float(cl[i]),
                    vol=float(vo[i]),
                    oi=None if math.isnan(oi[i]) else float(oi[i]),
                )
                for i in range(a, b)
            ]

    def __iter__(self) -> Iterator[list[Tick]]:
        d = self.start
        stop = self.end + timedelta(days=1)
        while d < stop:
            nxt = min(d + timedelta(days=self.chunk_days), stop)
            yield from self._chunk(d, nxt)
            d = nxt
