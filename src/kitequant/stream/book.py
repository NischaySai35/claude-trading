"""Universe (token -> slot metadata) and SecondBook (numpy per-slot market state, 1-s bars).

`SecondBook.on_ticks` folds ticks into per-slot state and per-second accumulators (L1 order-flow
imbalance, signed volume / premium, OI change). `roll(ts)` closes the 1-s bar: accumulators are
frozen into `bar_*` arrays and a snapshot is pushed to the 1-s ring (3600) and, on a new minute,
the 1-min ring (1875 = 5 sessions). Everything is causal: state only reflects ticks already seen.
"""
# REUSE-CHECKED: book|order book|depth|ring buffer across repo -> paper.py/engine.py keep scalar
# LTP per symbol only; no per-slot vectorised depth state exists.

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

import numpy as np

from kitequant.core.timeutil import IST
from kitequant.stream.ticks import IST_OFFSET_S, Tick

KINDS = ("index", "fut", "opt", "eq", "vix")
K_INDEX, K_FUT, K_OPT, K_EQ, K_VIX = range(5)
_KIND_ALIASES = {"stock": "eq", "equity": "eq"}


def _expiry_epoch(s: Any) -> float:
    """Expiry date string -> epoch seconds of 15:30 IST that day (nan if unknown)."""
    if not s:
        return math.nan
    d = s if isinstance(s, date) else date.fromisoformat(str(s)[:10])
    return datetime.combine(d, time(15, 30), tzinfo=IST).timestamp()


@dataclass
class Universe:
    """Instrument table in slot order (kind, then token). Arrays are aligned by slot."""

    tokens: np.ndarray  # int64 (n,)
    syms: list[str]
    kind: np.ndarray  # int8 code into KINDS
    strike: np.ndarray  # float64, nan for non-options
    is_call: np.ndarray  # bool
    expiry: np.ndarray  # float64 epoch of 15:30 IST on expiry day, nan if none
    slot: dict[int, int] = field(default_factory=dict)
    nifty: int = -1
    bank: int = -1
    vix: int = -1

    @property
    def n(self) -> int:
        return len(self.tokens)

    @classmethod
    def from_instruments(cls, inst: Mapping[Any, Mapping[str, Any]]) -> Universe:
        """Build from a recorder instruments json (token -> {sym, kind, expiry, strike, type})."""
        rows = []
        for k, v in inst.items():
            kind = _KIND_ALIASES.get(str(v.get("kind", "")), str(v.get("kind", "")))
            sym = str(v.get("sym", k))
            if sym == "INDIA VIX":
                kind = "vix"
            if kind not in KINDS:
                continue
            rows.append((KINDS.index(kind), int(k), sym, v))
        rows.sort(key=lambda r: (r[0], r[1]))
        n = len(rows)
        uni = cls(
            tokens=np.array([r[1] for r in rows], dtype=np.int64),
            syms=[r[2] for r in rows],
            kind=np.array([r[0] for r in rows], dtype=np.int8),
            strike=np.full(n, np.nan),
            is_call=np.zeros(n, dtype=bool),
            expiry=np.full(n, np.nan),
        )
        for i, (kc, tok, sym, v) in enumerate(rows):
            uni.slot[tok] = i
            if kc == K_OPT:
                uni.strike[i] = float(v.get("strike", math.nan))
                uni.is_call[i] = str(v.get("type", "")).upper() == "CE"
            if kc in (K_OPT, K_FUT):
                uni.expiry[i] = _expiry_epoch(v.get("expiry"))
            if sym == "NIFTY 50":
                uni.nifty = i
            elif sym == "NIFTY BANK":
                uni.bank = i
            elif kc == K_VIX:
                uni.vix = i
        return uni

    def slots_of(self, kind: str) -> np.ndarray:
        return np.flatnonzero(self.kind == KINDS.index(kind))

    def near_fut(self, ts: float) -> int:
        """Nearest unexpired future (a continuous future with no expiry counts as nearest)."""
        f = self.slots_of("fut")
        if len(f) == 0:
            return -1
        exp = self.expiry[f]
        key = np.where(np.isnan(exp), -np.inf, exp)
        ok = (key >= ts) | np.isneginf(key)
        if not ok.any():
            return -1
        return int(f[ok][np.argmin(key[ok])])

    def near_opt_expiry(self, ts: float) -> float:
        o = self.slots_of("opt")
        exp = self.expiry[o]
        exp = exp[exp >= ts]
        return float(exp.min()) if len(exp) else math.nan


def ist_day(ts: float) -> int:
    """IST calendar day number for an epoch second."""
    return int((ts + IST_OFFSET_S) // 86400)


class SecondBook:
    """Vectorised per-slot state. State arrays are (n_slots,) float64; nan = never seen."""

    def __init__(self, uni: Universe, ring_s: int = 3600, ring_m: int = 1875) -> None:
        self.uni = uni
        n = uni.n
        self._slot = uni.slot

        def nan() -> np.ndarray:
            return np.full(n, np.nan)

        self.last, self.mid, self.spread = nan(), nan(), nan()
        self.bid1, self.ask1, self.bidq1, self.askq1 = nan(), nan(), nan(), nan()
        self.depth_imb5 = np.zeros(n)
        self.vol, self.oi, self.tbq, self.tsq = nan(), nan(), nan(), nan()
        self.last_ts = np.full(n, -np.inf)
        self.day_open, self.day_high, self.day_low, self.prev_close = nan(), nan(), nan(), nan()
        # open-second accumulators
        self._ofi, self._dvol, self._sflow, self._sval = (np.zeros(n) for _ in range(4))
        self._doi, self._nt = np.zeros(n), np.zeros(n)
        # closed-bar copies (valid after roll)
        self.bar_ofi, self.bar_dvol, self.bar_sflow = np.zeros(n), np.zeros(n), np.zeros(n)
        self.bar_sval, self.bar_doi, self.bar_nticks = np.zeros(n), np.zeros(n), np.zeros(n)
        # rings
        self.ring_s, self.ring_m = ring_s, ring_m
        self.s_last = np.full((ring_s, n), np.nan)
        self.s_vol = np.full((ring_s, n), np.nan)
        self.s_oi = np.full((ring_s, n), np.nan)
        self.s_ts = np.full(ring_s, np.nan)
        self.m_last = np.full((ring_m, n), np.nan)
        self.m_vol = np.full((ring_m, n), np.nan)
        self.m_oi = np.full((ring_m, n), np.nan)
        self.m_ts = np.full(ring_m, np.nan)
        self.n_rolls = 0
        self.n_min = 0
        self._mkey = -1
        self.ts = math.nan
        self.day = -1

    # ------------------------------------------------------------ ticks

    def _reset_day(self) -> None:
        had = ~np.isnan(self.last)
        self.prev_close = np.where(had, self.last, self.prev_close)
        self.day_open[:] = np.nan
        self.day_high[:] = np.nan
        self.day_low[:] = np.nan

    def on_ticks(self, ticks: Iterable[Tick]) -> None:
        """Fold ticks into state (unknown tokens are ignored)."""
        slot = self._slot
        last, mid, vol, oi = self.last, self.mid, self.vol, self.oi
        bid1, ask1, bidq1, askq1 = self.bid1, self.ask1, self.bidq1, self.askq1
        for t in ticks:
            i = slot.get(t.token)
            if i is None:
                continue
            d = int((t.ts + IST_OFFSET_S) // 86400)
            if d > self.day:
                if self.day >= 0:
                    self._reset_day()
                self.day = d
            p = t.ltp
            pm = mid[i]
            pl = last[i]
            # volume delta signed by trade price vs prior mid (tick rule if at mid)
            if t.vol is not None:
                pv = vol[i]
                dv = t.vol - pv if pv == pv else 0.0
                if dv < 0:
                    dv = t.vol  # new session counter
                if dv > 0:
                    ref = pm if pm == pm else pl
                    s = 0.0
                    if ref == ref:
                        s = 1.0 if p > ref else (-1.0 if p < ref else 0.0)
                        if s == 0.0 and pl == pl:
                            s = 1.0 if p > pl else (-1.0 if p < pl else 0.0)
                    self._dvol[i] += dv
                    self._sflow[i] += s * dv
                    self._sval[i] += s * dv * p
                vol[i] = t.vol
            if t.oi is not None:
                po = oi[i]
                if po == po:
                    self._doi[i] += t.oi - po
                oi[i] = t.oi
            if t.bq is not None:
                self.tbq[i] = t.bq
            if t.sq is not None:
                self.tsq[i] = t.sq
            b = t.bids
            a = t.asks
            if b is not None and a is not None and b[0, 0] > 0 and a[0, 0] > 0:
                pb, qb, pa, qa = b[0, 0], b[0, 1], a[0, 0], a[0, 1]
                ob, oqb, oa, oqa = bid1[i], bidq1[i], ask1[i], askq1[i]
                if ob == ob and oa == oa:  # Cont-Kukanov-Stoikov L1 OFI event
                    e = 0.0
                    if pb >= ob:
                        e += qb
                    if pb <= ob:
                        e -= oqb
                    if pa <= oa:
                        e -= qa
                    if pa >= oa:
                        e += oqa
                    self._ofi[i] += e
                bid1[i], bidq1[i], ask1[i], askq1[i] = pb, qb, pa, qa
                mid[i] = 0.5 * (pb + pa)
                self.spread[i] = pa - pb
                sb = b[:, 1].sum()
                sa = a[:, 1].sum()
                self.depth_imb5[i] = (sb - sa) / (sb + sa) if sb + sa > 0 else 0.0
            else:
                mid[i] = p
                if b is None:
                    self.spread[i] = np.nan
            last[i] = p
            if t.ohlc is not None:
                o, h, lo, pc = t.ohlc
                if o > 0:
                    self.day_open[i] = o
                if h > 0:
                    self.day_high[i] = h
                if lo > 0:
                    self.day_low[i] = lo
                if pc > 0:
                    self.prev_close[i] = pc
            if self.day_open[i] != self.day_open[i]:
                self.day_open[i] = p
            dh = self.day_high[i]
            if dh != dh or p > dh:
                self.day_high[i] = p
            dl = self.day_low[i]
            if dl != dl or p < dl:
                self.day_low[i] = p
            self._nt[i] += 1
            if t.ts > self.last_ts[i]:
                self.last_ts[i] = t.ts

    # ------------------------------------------------------------ bars

    def roll(self, ts: float) -> None:
        """Close the 1-s bar ending at `ts`: freeze accumulators, push ring snapshots."""
        self.bar_ofi, self._ofi = self._ofi, self.bar_ofi
        self.bar_dvol, self._dvol = self._dvol, self.bar_dvol
        self.bar_sflow, self._sflow = self._sflow, self.bar_sflow
        self.bar_sval, self._sval = self._sval, self.bar_sval
        self.bar_doi, self._doi = self._doi, self.bar_doi
        self.bar_nticks, self._nt = self._nt, self.bar_nticks
        for a in (self._ofi, self._dvol, self._sflow, self._sval, self._doi, self._nt):
            a.fill(0.0)
        r = self.n_rolls % self.ring_s
        self.s_last[r] = self.last
        self.s_vol[r] = self.vol
        self.s_oi[r] = self.oi
        self.s_ts[r] = ts
        mk = int(ts // 60)
        if mk != self._mkey:
            m = self.n_min % self.ring_m
            self.m_last[m] = self.last
            self.m_vol[m] = self.vol
            self.m_oi[m] = self.oi
            self.m_ts[m] = ts
            self.n_min += 1
            self._mkey = mk
        self.n_rolls += 1
        self.ts = ts

    def stale(self, ts: float | None = None) -> np.ndarray:
        """Seconds since each slot's last tick (inf if never seen)."""
        now = self.ts if ts is None else ts
        return now - self.last_ts

    def sec_ago(self, k: int) -> np.ndarray:
        """Snapshot of `last` k rolls ago (k=0 is the latest roll); nan row if out of range."""
        if k >= min(self.n_rolls, self.ring_s):
            return np.full(self.uni.n, np.nan)
        return np.asarray(self.s_last[(self.n_rolls - 1 - k) % self.ring_s])

    def min_ago(self, k: int) -> np.ndarray:
        """Snapshot of `last` at the k-th previous minute boundary (k=0 latest)."""
        if k >= min(self.n_min, self.ring_m):
            return np.full(self.uni.n, np.nan)
        return np.asarray(self.m_last[(self.n_min - 1 - k) % self.ring_m])
