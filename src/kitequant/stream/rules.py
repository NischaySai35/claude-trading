"""RULE layer of the streaming brain (docs/23, owner RUN): hard gates + rule score components.

Borrowed from the minute rule brain (`smartopt.SmartOptionsTrader.factors` / `_blocked`), but
computed from the per-second book: the layer builds its own causal 1-minute NIFTY bars (OHLC from
the 1-s index prices; in minute replay each bar has only a close) and reads OI from the book.

Hard gates (any one blocks a NEW entry; exits are never blocked):
  opening guard 09:15-09:30, no entries after 14:30, (flat by 15:15 is enforced by the engine),
  stale index data, chasing (|c - EMA21| > 2.5 ATR5), climax (5-min range > 3 ATR5),
  whipsaw (a recent 1-min bar > 2.5 ATR1 against the trade), chop (> 8 EMA21 crossings / 30 min),
  Pro-bias direction gate (docs/19), option spread too wide (checked at vehicle choice).
Score components in [-1, 1]: orb, trend (EMA9 vs EMA21), vwap/session, oi (PCR + walls), levels.
"""
# REUSE-CHECKED: orb|ema|vwap|oi wall|pcr|chasing|climax|whipsaw across repo -> smartopt.py has
# them on minute Bars inside the trader class (not reusable without its state); re-expressed here
# on the SecondBook with the same thresholds.

from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from kitequant.stream.book import K_FUT, K_OPT, SecondBook, ist_day
from kitequant.stream.ticks import IST_OFFSET_S


def sod(ts: float) -> float:
    """Seconds of IST day."""
    return (ts + IST_OFFSET_S) % 86400


def hm(h: int, m: int) -> int:
    return h * 3600 + m * 60


@dataclass
class RuleConfig:
    open_guard_end: int = hm(9, 30)
    entry_start: int = hm(9, 15)
    entry_end: int = hm(14, 30)
    flat_by: int = hm(15, 15)
    or_end: int = hm(9, 30)  # opening range 09:15-09:30
    stale_s: float = 5.0  # tick mode; minute mode uses 90
    max_extension: float = 2.5
    climax: float = 3.0
    reversal_gate: float = 2.5
    max_chop: int = 8
    max_spread_pct: float = 0.05
    min_spread_floor: float = 0.30  # a spread up to this many points is always acceptable
    pro_gate: bool = True
    weights: dict[str, float] = field(
        default_factory=lambda: {"orb": 1.0, "trend": 1.0, "vwap": 1.0, "oi": 0.5, "levels": 0.5}
    )


@dataclass(slots=True)
class _Bar:
    key: int
    o: float
    h: float
    l: float  # noqa: E741
    c: float


class RuleLayer:
    def __init__(self, book: SecondBook, cfg: RuleConfig | None = None) -> None:
        self.book = book
        self.cfg = cfg or RuleConfig()
        self.bars: deque[_Bar] = deque(maxlen=400)
        self.cur: _Bar | None = None
        self.atr1 = math.nan
        self.ema9 = math.nan
        self.ema21 = math.nan
        self.side_hist: deque[int] = deque(maxlen=30)
        self.or_hi = -math.inf
        self.or_lo = math.inf
        self.day = -1
        self.tw_sum = 0.0
        self.tw_n = 0
        self.fut_pv = 0.0
        self.fut_v = 0.0
        self.fut_prev_vol = math.nan
        self.px = math.nan
        self.ts = math.nan
        self.pro_bias = 0
        self.score_parts: dict[str, float] = {}
        self.chain: dict[str, float] = {}
        uni = book.uni
        self._opt = np.flatnonzero(uni.kind == K_OPT)
        self._fut = np.flatnonzero(uni.kind == K_FUT)

    # ----------------------------------------------------------------- update
    def _close_bar(self, b: _Bar) -> None:
        prev = self.bars[-1].c if self.bars else b.o
        tr = max(b.h, prev) - min(b.l, prev)
        self.atr1 = tr if self.atr1 != self.atr1 else self.atr1 + (tr - self.atr1) / 14.0
        a9, a21 = 2 / 10, 2 / 22
        self.ema9 = b.c if self.ema9 != self.ema9 else self.ema9 + a9 * (b.c - self.ema9)
        self.ema21 = b.c if self.ema21 != self.ema21 else self.ema21 + a21 * (b.c - self.ema21)
        self.side_hist.append(1 if b.c >= self.ema21 else -1)
        self.bars.append(b)

    def update(self, ts: float) -> None:
        book, uni = self.book, self.book.uni
        ix = uni.nifty
        if ix < 0:
            return
        p = float(book.last[ix])
        if not p > 0:
            return
        d = ist_day(ts)
        if d != self.day:
            if self.cur is not None:
                self._close_bar(self.cur)
                self.cur = None
            self.day = d
            self.or_hi, self.or_lo = -math.inf, math.inf
            self.tw_sum, self.tw_n = 0.0, 0
            self.fut_pv = self.fut_v = 0.0
            self.fut_prev_vol = math.nan
        s = sod(ts)
        key = int(ts // 60)
        if self.cur is None or key != self.cur.key:
            if self.cur is not None:
                self._close_bar(self.cur)
            self.cur = _Bar(key, p, p, p, p)
        else:
            c = self.cur
            c.h, c.l, c.c = max(c.h, p), min(c.l, p), p
        if s <= self.cfg.or_end:
            self.or_hi, self.or_lo = max(self.or_hi, p), min(self.or_lo, p)
        self.tw_sum += p
        self.tw_n += 1
        f = uni.near_fut(ts)
        if f >= 0 and book.vol[f] == book.vol[f] and book.last[f] > 0:
            v = float(book.vol[f])
            if self.fut_prev_vol == self.fut_prev_vol and v >= self.fut_prev_vol:
                dv = v - self.fut_prev_vol
                self.fut_pv += dv * float(book.last[f])
                self.fut_v += dv
            self.fut_prev_vol = v
        self.px, self.ts = p, ts
        if int(ts) % 15 == 0 or not self.chain:
            self.chain = self._chain(p, ts)

    def _chain(self, spot: float, ts: float) -> dict[str, float]:
        uni, book = self.book.uni, self.book
        if not len(self._opt):
            return {}
        exp = uni.near_opt_expiry(ts)
        sel = self._opt[(uni.expiry[self._opt] == exp) & np.isfinite(book.oi[self._opt])]
        if not len(sel):
            return {}
        oi, k, ce = book.oi[sel], uni.strike[sel], uni.is_call[sel]
        ce_oi, pe_oi = oi[ce].sum(), oi[~ce].sum()
        out: dict[str, float] = {"pcr": float(pe_oi / ce_oi) if ce_oi > 0 else 1.0}
        up = ce & (k >= spot)
        dn = ~ce & (k <= spot)
        if up.any():
            out["call_wall"] = float(k[up][np.argmax(oi[up])])
        if dn.any():
            out["put_wall"] = float(k[dn][np.argmax(oi[dn])])
        return out

    def seed(self, bars: list[tuple[float, float, float, float, float]]) -> int:
        """Warm EMA/ATR/chop (and today's OR/TWAP) from past 1-min bars (bar-start epoch, o, h,
        l, c), all strictly before the stream starts (lake history or Kite historical)."""
        n = 0
        for t0, o, h, lo, c in sorted(bars):
            d = ist_day(t0 + 59)
            if d != self.day:
                self.day = d
                self.or_hi, self.or_lo = -math.inf, math.inf
                self.tw_sum, self.tw_n = 0.0, 0
            self._close_bar(_Bar(int(t0 // 60), o, h, lo, c))
            if sod(t0) < self.cfg.or_end:
                self.or_hi, self.or_lo = max(self.or_hi, h), min(self.or_lo, lo)
            self.tw_sum += c
            self.tw_n += 1
            self.px, self.ts = c, t0 + 60
            n += 1
        return n

    # ----------------------------------------------------------------- derived
    @property
    def atr5(self) -> float:
        return self.atr1 * math.sqrt(5) if self.atr1 == self.atr1 else math.nan

    @property
    def ready(self) -> bool:
        return len(self.bars) >= 21 and self.atr1 == self.atr1 and self.atr1 > 0

    def score(self) -> tuple[float, dict[str, float]]:
        """Weighted rule score in [-1, 1] and its parts (0 parts when not ready)."""
        if not self.ready or self.px != self.px:
            self.score_parts = {}
            return 0.0, {}
        c, a5 = self.px, max(self.atr5, 1e-9)
        f: dict[str, float] = {}
        if self.or_hi > -math.inf and sod(self.ts) > self.cfg.or_end:
            hi, lo = self.or_hi, self.or_lo
            mid, half = (hi + lo) / 2, max((hi - lo) / 2, a5 * 0.5)
            if c > hi:
                f["orb"] = min(1.0, 0.5 + (c - hi) / (2 * a5))
            elif c < lo:
                f["orb"] = max(-1.0, -0.5 - (lo - c) / (2 * a5))
            else:
                f["orb"] = 0.5 * (c - mid) / half
        f["trend"] = math.tanh((self.ema9 - self.ema21) / (0.5 * a5))
        if self.fut_v > 0:
            fut = self.book.uni.near_fut(self.ts)
            fp = float(self.book.last[fut]) if fut >= 0 else math.nan
            if fp == fp:
                f["vwap"] = math.tanh((fp - self.fut_pv / self.fut_v) / a5)
        elif self.tw_n:
            f["vwap"] = math.tanh((c - self.tw_sum / self.tw_n) / a5)
        ch = self.chain
        if ch and "call_wall" in ch and "put_wall" in ch:
            pcr = max(-1.0, min(1.0, (ch["pcr"] - 1.0) / 0.4))
            up, dn = max(ch["call_wall"] - c, 0.0), max(c - ch["put_wall"], 0.0)
            f["oi"] = 0.5 * pcr + 0.5 * (up - dn) / (up + dn + a5)
        lv_up = math.ceil((c + 1) / 100) * 100
        lv_dn = math.floor((c - 1) / 100) * 100
        up, dn = lv_up - c, c - lv_dn
        f["levels"] = (up - dn) / (up + dn + a5)
        w = self.cfg.weights
        tot = sum(w.get(k, 0.0) for k in f)
        s = sum(w.get(k, 0.0) * v for k, v in f.items()) / tot if tot else 0.0
        self.score_parts = {k: round(v, 3) for k, v in f.items()}
        return max(-1.0, min(1.0, s)), self.score_parts

    # ----------------------------------------------------------------- gates
    def time_gates(self, ts: float) -> list[str]:
        s, c = sod(ts), self.cfg
        why = []
        if s < c.open_guard_end:
            why.append("opening guard 09:15-09:30")
        if s < c.entry_start or s > c.entry_end:
            why.append("outside entry window (no entries after 14:30)")
        return why

    def gates(self, ts: float, direction: int, stale_s: float | None = None) -> list[str]:
        """Hard gates for a NEW entry in `direction` (+1 up view, -1 down view)."""
        c = self.cfg
        why = self.time_gates(ts)
        ix = self.book.uni.nifty
        lim = c.stale_s if stale_s is None else stale_s
        if ix < 0 or self.book.stale(ts)[ix] > lim:
            why.append("stale index data")
        if not self.ready:
            why.append("rules warming up (need 21 one-minute bars)")
            return why
        a5 = max(self.atr5, 1e-9)
        ext = abs(self.px - self.ema21) / a5
        if ext > c.max_extension:
            why.append(f"chasing: {ext:.1f} ATR5 from EMA21")
        bars = list(self.bars)[-5:]
        if self.cur is not None:
            bars = [*bars[-4:], self.cur]
        rng = (max(b.h for b in bars) - min(b.l for b in bars)) / a5
        if rng > c.climax:
            why.append(f"climax: 5-min range {rng:.1f} ATR5")
        b1 = max(self.atr1, 1e-9)
        bl = list(self.bars)[-4:]
        for a, b in itertools.pairwise(bl):
            mv = b.c - a.c  # close-to-close (minute replay bars carry only a close)
            if mv * direction < 0 and abs(mv) > c.reversal_gate * b1:
                why.append(f"whipsaw: a {abs(mv):.0f}-pt bar went against the trade")
                break
        hist = list(self.side_hist)
        crosses = sum(1 for a, b in itertools.pairwise(hist) if a != b)
        if crosses > c.max_chop:
            why.append(f"choppy: {crosses} EMA21 crossings in 30 min")
        if c.pro_gate and self.pro_bias and direction and direction != self.pro_bias:
            why.append(f"against the Pro bias ({'UP' if self.pro_bias > 0 else 'DOWN'})")
        return why

    def spread_ok(self, bid: float, ask: float) -> bool:
        if not (bid > 0 and ask > 0 and ask >= bid):
            return False
        mid = 0.5 * (bid + ask)
        return (ask - bid) <= max(self.cfg.min_spread_floor, self.cfg.max_spread_pct * mid)

    def must_be_flat(self, ts: float) -> bool:
        return sod(ts) >= self.cfg.flat_by

    def info(self) -> dict[str, float]:
        return {
            "px": self.px,
            "atr1": round(self.atr1, 2) if self.atr1 == self.atr1 else None,
            "ema9": round(self.ema9, 2) if self.ema9 == self.ema9 else None,
            "ema21": round(self.ema21, 2) if self.ema21 == self.ema21 else None,
            "or": [self.or_lo, self.or_hi] if self.or_hi > -math.inf else None,
            "bars": len(self.bars),
            "pro_bias": self.pro_bias,
            **{f"chain_{k}": v for k, v in self.chain.items()},
        }
