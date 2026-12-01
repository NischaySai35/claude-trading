"""Per-second, strictly causal, multi-timescale feature vector.

Each second `FeatureEngine.update(book, ts)` computes a few raw signals from the `SecondBook`
and feeds them through one vectorised EWMA bank (signals x HALF_LIVES), O(1) per second:

- RATE signals (flows, returns): EWMA of the per-second value; missing input counts as 0.
- LEVEL signals (imbalances): EWMA of the level; missing input holds the EWMA (no update).
- DEV signals (basis, IV, skew): current level minus its EWMA (trend vs that scale).
- `rv` is sqrt(EWMA of squared 1-s index return per second), i.e. realised vol per scale.

Decay uses a = 0.5 ** (dt / half_life) with dt capped at `max_dt` (market clock: an overnight
gap decays like one minute; returns are not taken across gaps > `gap_s`). Snapshot features
(time of day, day structure, levels, stale flags) are appended. Nothing uses data after `ts`;
missing values are emitted as 0 with a stale flag.
"""
# REUSE-CHECKED: ewma|ofi|microprice|breadth|feature across repo -> ml/ and smartopt.py build
# bar-level pandas features offline; nothing incremental/per-second exists.

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np

from kitequant.stream.book import K_OPT, SecondBook, Universe, ist_day
from kitequant.stream.ticks import IST_OFFSET_S, Tick, batch_end
from kitequant.stream.vecpricing import implied_vol

HALF_LIVES: tuple[int, ...] = (1, 5, 15, 60, 300, 900, 3600, 86400)  # seconds
RATE, LEVEL, DEV, RVOL = 0, 1, 2, 3
LOT = 65
YEAR_S = 365.0 * 86400.0
SESSION_OPEN_S = 9 * 3600 + 15 * 60  # 09:15 IST, seconds of day
SESSION_LEN_S = 6 * 3600 + 15 * 60  # to 15:30
OR_END_S = SESSION_OPEN_S + 15 * 60  # opening range = first 15 minutes

RAW_SIGNALS: tuple[tuple[str, int], ...] = (
    ("fut_ofi", RATE),  # L1 OFI / L1 depth, per second
    ("fut_micro", LEVEL),  # (microprice - mid) / mid, bps
    ("fut_imb1", LEVEL),  # L1 queue imbalance
    ("fut_imb5", LEVEL),  # 5-level depth imbalance
    ("idx_ret", RATE),  # NIFTY log return, bps per second
    ("fut_ret", RATE),  # near future log return, bps per second
    ("rv", RVOL),  # sqrt EWMA squared index return, bps / sqrt(s)
    ("basis", DEV),  # (fut - idx) / idx, bps
    ("opt_flow", RATE),  # CE minus PE signed premium flow ATM+-w, Rs lakh per second
    ("oi_flow", RATE),  # CE minus PE OI change (ATM-distance weighted), lots per second
    ("atm_iv", DEV),  # ATM implied vol, vol points
    ("iv_skew", DEV),  # IV(PE ATM-2) - IV(CE ATM+2), vol points
    ("breadth", RATE),  # mean sign of 1-step returns of the 50 stocks
    ("bank_ret", RATE),  # NIFTY BANK log return, bps per second
    ("vix_chg", RATE),  # VIX change, points per second
)

SNAPSHOT: tuple[str, ...] = (
    "tod",  # fraction of session elapsed (09:15 -> 0, 15:30 -> 1)
    "dte",  # days to near option expiry
    "idx_day_ret",  # bps vs day open
    "idx_vs_prev_close",  # bps vs previous close
    "dist_hi",  # bps below day high (<= 0)
    "dist_lo",  # bps above day low (>= 0)
    "or_pos",  # (idx - OR mid) / OR width, clipped +-3 (0 until ready)
    "or_ready",
    "breadth_day",  # mean sign(stock - its day open)
    "basis_lvl",
    "atm_iv_lvl",
    "iv_skew_lvl",
    "vix_lvl",
    "fut_spread_bps",
    "stale_idx",
    "stale_fut",
    "stale_opt",
    "stale_eq",
    "stale_bank",
    "stale_vix",
)


def feature_names(half_lives: tuple[int, ...] = HALF_LIVES) -> list[str]:
    """Names in vector order: raw x half-life block, then snapshots."""
    names: list[str] = []
    for sig, kind in RAW_SIGNALS:
        stem = f"{sig}_dev" if kind == DEV else sig
        names.extend(f"{stem}_h{h}" for h in half_lives)
    names.extend(SNAPSHOT)
    return names


@dataclass(slots=True)
class FeatureVector:
    names: list[str]
    x: np.ndarray  # float32
    ts: float

    def get(self, name: str) -> float:
        return float(self.x[self.names.index(name)])

    def as_dict(self) -> dict[str, float]:
        return dict(zip(self.names, self.x.tolist(), strict=True))


class EwmaBank:
    """n signals x H half-lives, irregular dt: m <- a m + (1 - a) x, a = 0.5 ** (dt / h).

    `mask` False holds a signal's row; `init_first` rows start at their first valid value
    (for levels) instead of 0.
    """

    def __init__(
        self, n: int, half_lives: tuple[float, ...], init_first: np.ndarray | None = None
    ) -> None:
        self.hl = np.asarray(half_lives, dtype=np.float64)
        self.m = np.zeros((n, len(self.hl)))
        self.seen = np.zeros(n, dtype=bool)
        self.init_first = np.zeros(n, bool) if init_first is None else np.asarray(init_first)
        self._acache: dict[float, np.ndarray] = {}

    def decay(self, dt: float) -> np.ndarray:
        a = self._acache.get(dt)
        if a is None:
            a = np.power(0.5, dt / self.hl)
            if len(self._acache) < 256:
                self._acache[dt] = a
        return a

    def update(self, x: np.ndarray, dt: float, mask: np.ndarray | None = None) -> np.ndarray:
        a = self.decay(dt)
        new = a * self.m + (1.0 - a) * x[:, None]
        first = self.init_first & ~self.seen
        if mask is None:
            mask = np.ones(len(x), dtype=bool)
        new = np.where(first[:, None], x[:, None], new)
        self.m = np.where(mask[:, None], new, self.m)
        self.seen |= mask
        return self.m


def ewma_batch(xs: np.ndarray, dts: np.ndarray, half_life: float, m0: float = 0.0) -> float:
    """Closed-form reference: final EWMA of a whole series (tests the incremental bank)."""
    xs = np.asarray(xs, dtype=np.float64)
    la = np.asarray(dts, dtype=np.float64) / half_life * math.log(0.5)  # log a_i
    tail = np.cumsum(la[::-1])[::-1]  # sum_{j>=i} log a_j
    after = np.r_[tail[1:], 0.0]  # sum_{j>i} log a_j
    w = (1.0 - np.exp(la)) * np.exp(after)
    return float((w * xs).sum() + m0 * math.exp(tail[0]))


class _Strip:
    """Option strike strip for one expiry: sorted strikes with CE / PE slot (-1 if absent)."""

    def __init__(self, uni: Universe, expiry: float) -> None:
        sel = np.flatnonzero((uni.kind == K_OPT) & (uni.expiry == expiry))
        self.expiry = expiry
        self.k = np.unique(uni.strike[sel])
        self.ce = np.full(len(self.k), -1, dtype=np.int64)
        self.pe = np.full(len(self.k), -1, dtype=np.int64)
        for s in sel:
            j = int(np.searchsorted(self.k, uni.strike[s]))
            (self.ce if uni.is_call[s] else self.pe)[j] = s
        diffs = np.diff(self.k)
        self.step = float(np.median(diffs)) if len(diffs) else 50.0
        self.all_slots = sel


class FeatureEngine:
    """Per-second causal features. Call `update(book, ts)` right after `book.roll(ts)`."""

    def __init__(
        self,
        uni: Universe,
        half_lives: tuple[int, ...] = HALF_LIVES,
        *,
        stale_s: float = 5.0,
        max_dt: float = 60.0,
        gap_s: float = 120.0,
        r: float = 0.0,
        atm_width: int = 3,
        skew_offset: int = 2,
    ) -> None:
        self.uni = uni
        self.half_lives = half_lives
        self.names = feature_names(half_lives)
        self.stale_s = stale_s
        self.max_dt = max_dt
        self.gap_s = gap_s
        self.r = r
        self.atm_width = atm_width
        self.skew_offset = skew_offset
        self.kinds = np.array([k for _, k in RAW_SIGNALS])
        self.bank = EwmaBank(
            len(RAW_SIGNALS),
            tuple(float(h) for h in half_lives),
            init_first=np.isin(self.kinds, (LEVEL, DEV)),
        )
        self.eq = uni.slots_of("eq")
        self._strips: dict[float, _Strip] = {}
        self._n_raw = len(RAW_SIGNALS) * len(half_lives)
        self.reset()

    def reset(self) -> None:
        self.bank.m[:] = 0.0
        self.bank.seen[:] = False
        self.prev_ts = math.nan
        self.prev_day = -1
        self.prev_last = np.full(self.uni.n, np.nan)
        self.prev_fut = -1
        self.or_hi = math.nan
        self.or_lo = math.nan

    # ------------------------------------------------------------ helpers

    def _strip(self, ts: float) -> _Strip | None:
        exp = self.uni.near_opt_expiry(ts)
        if math.isnan(exp):
            return None
        s = self._strips.get(exp)
        if s is None:
            s = self._strips[exp] = _Strip(self.uni, exp)
        return s

    @staticmethod
    def _ret(cur: float, prev: float) -> float:
        if cur > 0 and prev > 0:
            return math.log(cur / prev) * 1e4
        return math.nan

    # ------------------------------------------------------------ main

    def update(self, book: SecondBook, ts: float) -> FeatureVector:
        uni = self.uni
        last = book.last
        stale = book.stale(ts)
        fresh = stale <= self.stale_s
        day = ist_day(ts)
        new_day = day != self.prev_day
        dt_raw = 1.0 if math.isnan(self.prev_ts) else max(ts - self.prev_ts, 1e-3)
        dt = min(dt_raw, self.max_dt)
        gap = new_day or dt_raw > self.gap_s  # feed outage / new session: no cross-gap returns

        n_sig = len(RAW_SIGNALS)
        raw = np.zeros(n_sig)
        ok = np.zeros(n_sig, dtype=bool)
        snap = np.zeros(len(SNAPSHOT))

        ix, bk, vx = uni.nifty, uni.bank, uni.vix
        f = uni.near_fut(ts)
        idx_ok = ix >= 0 and bool(fresh[ix]) and last[ix] > 0
        fut_ok = f >= 0 and bool(fresh[f]) and last[f] > 0
        idx = float(last[ix]) if ix >= 0 and last[ix] > 0 else math.nan

        def put(i: int, v: float) -> None:
            if v == v and math.isfinite(v):
                raw[i] = v
                ok[i] = True

        # --- futures microstructure
        if fut_ok:
            bq1, aq1 = book.bidq1[f], book.askq1[f]
            b1, a1, md = book.bid1[f], book.ask1[f], book.mid[f]
            if b1 == b1 and a1 == a1 and bq1 + aq1 > 0:
                put(0, book.bar_ofi[f] / (bq1 + aq1) / dt)
                micro = (b1 * aq1 + a1 * bq1) / (bq1 + aq1)
                put(1, (micro - md) / md * 1e4)
                put(2, (bq1 - aq1) / (bq1 + aq1))
                put(3, float(book.depth_imb5[f]))
                snap[13] = (a1 - b1) / md * 1e4
        # --- returns
        if not gap:
            if idx_ok:
                rr = self._ret(idx, self.prev_last[ix])
                put(4, rr / dt)
                put(6, rr * rr / dt)
            if fut_ok and f == self.prev_fut:
                put(5, self._ret(last[f], self.prev_last[f]) / dt)
            if bk >= 0 and fresh[bk]:
                put(13, self._ret(last[bk], self.prev_last[bk]) / dt)
            if vx >= 0 and fresh[vx] and self.prev_last[vx] > 0:
                put(14, (last[vx] - self.prev_last[vx]) / dt)
            if len(self.eq):
                cur, prv = last[self.eq], self.prev_last[self.eq]
                good = fresh[self.eq] & (cur > 0) & (prv > 0)
                if good.any():
                    put(12, float(np.sign(cur[good] - prv[good]).mean()))
        # --- basis
        if idx_ok and fut_ok:
            b = (last[f] - idx) / idx * 1e4
            put(7, b)
            snap[9] = b
        # --- options
        strip = self._strip(ts)
        opt_stale = 1.0
        if strip is not None and len(strip.k) and (idx_ok or fut_ok):
            t_opt = (strip.expiry - ts) / YEAR_S
            fwd = idx if idx_ok else float(last[f])
            if idx_ok and fut_ok:
                t_fut = (uni.expiry[f] - ts) / YEAR_S
                if t_fut == t_fut and t_fut > 0:
                    fwd = idx * (last[f] / idx) ** min(t_opt / t_fut, 1.0)
            snap[1] = t_opt * 365.0
            j = int(np.argmin(np.abs(strip.k - fwd)))
            w = self.atm_width
            lo, hi = max(0, j - w), min(len(strip.k), j + w + 1)
            ce, pe = strip.ce[lo:hi], strip.pe[lo:hi]
            ce, pe = ce[ce >= 0], pe[pe >= 0]
            win = np.r_[ce, pe]
            if len(win):
                fr = fresh[win]
                opt_stale = 1.0 - float(fr.mean())
                put(8, (book.bar_sval[ce].sum() - book.bar_sval[pe].sum()) / 1e5 / dt)
            alls = strip.all_slots
            wgt = 1.0 / (1.0 + np.abs(uni.strike[alls] - fwd) / strip.step)
            sgn = np.where(uni.is_call[alls], 1.0, -1.0)
            put(9, float((wgt * sgn * book.bar_doi[alls]).sum()) / LOT / dt)
            # IV: ATM CE + PE, PE at ATM-off, CE at ATM+off
            off = self.skew_offset
            pick = []
            for jj, side in (
                (j, strip.ce),
                (j, strip.pe),
                (j - off, strip.pe),
                (j + off, strip.ce),
            ):
                pick.append(int(side[jj]) if 0 <= jj < len(strip.k) else -1)
            sl = np.array(pick)
            have = sl >= 0
            sl_safe = np.where(have, sl, 0)
            have &= fresh[sl_safe] & (t_opt > 0)
            if have.any():
                md, sp = book.mid[sl_safe], book.spread[sl_safe]
                px = np.where((sp == sp) & (sp > 0) & (sp < 0.25 * md), md, last[sl_safe])
                ivs = (
                    implied_vol(
                        px,
                        np.full(4, fwd),
                        uni.strike[sl_safe],
                        np.full(4, t_opt),
                        self.r,
                        uni.is_call[sl_safe],
                    )
                    * 100.0
                )
                ivs = np.where(have, ivs, np.nan)
                if not np.isnan(ivs[:2]).all():
                    atm = float(np.nanmean(ivs[:2]))
                    put(10, atm)
                    snap[10] = atm
                if ivs[2] == ivs[2] and ivs[3] == ivs[3]:
                    sk = float(ivs[2] - ivs[3])
                    put(11, sk)
                    snap[11] = sk

        # --- EWMA bank
        m = self.bank.update(raw, dt, ok)
        block = m.copy()
        kinds = self.kinds
        block[kinds == RVOL] = np.sqrt(np.maximum(block[kinds == RVOL], 0.0))
        dev = kinds == DEV
        block[dev] = np.where(ok[dev, None], raw[dev, None] - block[dev], 0.0)
        block[~self.bank.seen] = 0.0

        # --- snapshots: time of day / day structure
        sod = (ts + IST_OFFSET_S) % 86400
        snap[0] = (sod - SESSION_OPEN_S) / SESSION_LEN_S
        if new_day:
            self.or_hi = self.or_lo = math.nan
        if idx_ok:
            if SESSION_OPEN_S <= sod < OR_END_S:
                self.or_hi = idx if not self.or_hi >= idx else self.or_hi
                self.or_lo = idx if not self.or_lo <= idx else self.or_lo
            do, dh, dl, pc = (
                book.day_open[ix],
                book.day_high[ix],
                book.day_low[ix],
                book.prev_close[ix],
            )
            if do > 0:
                snap[2] = math.log(idx / do) * 1e4
            if pc > 0:
                snap[3] = math.log(idx / pc) * 1e4
            if dh > 0:
                snap[4] = min(0.0, (idx - dh) / idx * 1e4)
            if dl > 0:
                snap[5] = max(0.0, (idx - dl) / idx * 1e4)
            if sod >= OR_END_S and self.or_hi == self.or_hi and self.or_hi > self.or_lo:
                mid = 0.5 * (self.or_hi + self.or_lo)
                snap[6] = max(-3.0, min(3.0, (idx - mid) / (self.or_hi - self.or_lo)))
                snap[7] = 1.0
        if len(self.eq):
            cur, op = last[self.eq], book.day_open[self.eq]
            good = (cur > 0) & (op > 0) & fresh[self.eq]
            if good.any():
                snap[8] = float(np.sign(cur[good] - op[good]).mean())
        if vx >= 0 and last[vx] > 0 and fresh[vx]:
            snap[12] = float(last[vx])
        snap[14] = 0.0 if idx_ok else 1.0
        snap[15] = 0.0 if fut_ok else 1.0
        snap[16] = opt_stale
        snap[17] = 1.0 - float(fresh[self.eq].mean()) if len(self.eq) else 1.0
        snap[18] = 0.0 if bk >= 0 and fresh[bk] else 1.0
        snap[19] = 0.0 if vx >= 0 and fresh[vx] else 1.0

        # --- carry state forward
        self.prev_last = last.copy()
        self.prev_ts = ts
        self.prev_day = day
        self.prev_fut = f

        x = np.empty(self._n_raw + len(SNAPSHOT), dtype=np.float32)
        x[: self._n_raw] = block.ravel()
        x[self._n_raw :] = snap
        np.nan_to_num(x, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        return FeatureVector(self.names, x, ts)


def run_features(
    batches: Iterable[list[Tick]], uni: Universe, **kw: Any
) -> Iterator[FeatureVector]:
    """Drive book + features over tick batches: on_ticks -> roll(end of second) -> update."""
    book = SecondBook(uni)
    fe = FeatureEngine(uni, **kw)
    for b in batches:
        if not b:
            continue
        book.on_ticks(b)
        ts = batch_end(b)
        book.roll(ts)
        yield fe.update(book, ts)
