"""Honest paper fills for the streaming brain (docs/23, owner RUN). PAPER only: no orders.

FillSim:
- latency U(300, 500) ms (seeded): an order decided at second t is filled against the book of
  the NEXT second (the first roll at or after t + latency) - never the book it was decided on;
- buy at the ask / sell at the bid, walking the 5-level depth when the size exceeds L1 quantity;
- charges from `CostModel.leg` (OPT segment, trade date);
- rejected if the spread is wider than the rule limit (or there is no two-sided quote).

Model-priced mode (MinuteReplaySource: no option quotes in history): options are priced with
vectorised Black-76 on the index, IV = 0.85 x INDIA VIX (+ simple skew), a synthetic spread of
0.5 point (bid = model - 0.25, ask = model + 0.25), filled at the decision bar (the 0.4 s latency
is far below the 1-minute bar) and every fill is flagged `model_priced=True`.
"""
# REUSE-CHECKED: fill|slippage|depth walk across repo -> paper.py fills futures at LTP +/- ticks;
# fastopt._buy_px/_sell_px take L1 ask/bid without depth or latency. This adds latency,
# depth walking and the model-priced fallback.

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np

from kitequant.core.timeutil import IST
from kitequant.core.types import Segment, Side
from kitequant.costs import CostModel
from kitequant.options.sim import skew_iv
from kitequant.stream.book import SecondBook
from kitequant.stream.ticks import Tick
from kitequant.stream.vecpricing import black76_price

YEAR_S = 365.0 * 86400.0
R = 0.065
SESSION_MIN = 375.0
TRADING_YEAR_MIN = 252.0 * SESSION_MIN


def trading_years(ts: float, expiry: float, floor_min: float = 5.0) -> float:
    """Time to expiry on a TRADING clock (session minutes / (252 x 375)), weekends skipped.

    Calendar-time Black-76 puts only ~26% of a day's variance into the 6h15m session, so an
    intraday option would look ~2x too cheap versus realised minute moves (a free edge for
    buyers in model-priced replays). Pricing, IV and theta all use this clock instead.
    """
    from datetime import timedelta

    if not expiry > ts:
        return floor_min / TRADING_YEAR_MIN
    now = datetime.fromtimestamp(ts, IST)
    end = datetime.fromtimestamp(expiry, IST)
    sod = now.hour * 60 + now.minute + now.second / 60.0
    left_today = min(max(15 * 60 + 30 - max(sod, 9 * 60 + 15), 0.0), SESSION_MIN)
    d, mins = now.date(), left_today
    if end.date() > d:
        dd = d + timedelta(days=1)
        while dd <= end.date():
            if dd.weekday() < 5:
                mins += SESSION_MIN
            dd += timedelta(days=1)
    return max(mins, floor_min) / TRADING_YEAR_MIN


@dataclass(slots=True)
class Contract:
    """One option. `slot` >= 0 for a real book instrument, -1 for a model-priced contract."""

    strike: float
    is_call: bool
    expiry: float  # epoch of 15:30 IST on expiry day
    slot: int = -1
    sym: str = ""

    def label(self) -> str:
        if self.sym:
            return self.sym
        d = datetime.fromtimestamp(self.expiry, IST).date()
        return f"NIFTY{d:%y%m%d}{self.strike:.0f}{'CE' if self.is_call else 'PE'}(model)"


@dataclass(slots=True)
class Quote:
    bid: float
    ask: float
    bids: np.ndarray | None = None  # (5, 2)
    asks: np.ndarray | None = None
    model: bool = False
    ts: float = math.nan

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)

    @property
    def spread(self) -> float:
        return self.ask - self.bid


@dataclass
class Fill:
    ok: bool
    ts: float
    side: str
    qty: int
    price: float = 0.0
    charges: float = 0.0
    latency_ms: float = 0.0
    model_priced: bool = False
    levels: int = 0
    why: str = ""


def walk(levels: np.ndarray | None, qty: int, l1: float) -> tuple[float, int]:
    """VWAP of taking `qty` from (price, qty) levels; beyond the book the last level repeats."""
    if levels is None or not (levels[0, 0] > 0):
        return l1, 1
    left, cost, used = float(qty), 0.0, 0
    last = l1
    for p, q in levels:
        if p <= 0 or q <= 0:
            continue
        take = min(left, q)
        cost += take * p
        left -= take
        last = p
        used += 1
        if left <= 0:
            break
    if left > 0:
        cost += left * last
    return cost / qty, max(used, 1)


class Quotes:
    """Option quotes: real book (tick mode) or Black-76 model (minute mode)."""

    def __init__(
        self, book: SecondBook, model: bool, iv_mult: float = 0.85, model_spread: float = 0.5
    ) -> None:
        self.book = book
        self.model = model
        self.iv_mult = iv_mult
        self.model_spread = model_spread
        self.depth: dict[int, tuple[np.ndarray, np.ndarray]] = {}  # slot -> latest (bids, asks)

    def on_ticks(self, ticks: list[Tick]) -> None:
        if self.model:
            return
        slot = self.book.uni.slot
        for t in ticks:
            if t.bids is not None and t.asks is not None:
                i = slot.get(t.token)
                if i is not None:
                    self.depth[i] = (t.bids, t.asks)

    def spot(self) -> float:
        ix = self.book.uni.nifty
        return float(self.book.last[ix]) if ix >= 0 else math.nan

    def vix(self) -> float:
        v = self.book.uni.vix
        x = float(self.book.last[v]) if v >= 0 else math.nan
        return x if x > 0 else 15.0

    def model_price(self, c: Contract, ts: float, spot: float | None = None) -> float:
        f = self.spot() if spot is None else spot
        t = trading_years(ts, c.expiry)
        iv = skew_iv(self.iv_mult * self.vix() / 100.0, f, c.strike, t)
        return float(
            black76_price(
                np.array(f), np.array(c.strike), np.array(t), np.array(iv), R, np.array(c.is_call)
            )
        )

    def quote(self, c: Contract, ts: float) -> Quote | None:
        if self.model or c.slot < 0:
            m = self.model_price(c, ts)
            if m != m:
                return None
            h = 0.5 * self.model_spread
            return Quote(max(0.05, m - h), max(0.05, m - h) + self.model_spread, model=True, ts=ts)
        b = self.book
        i = c.slot
        bid, ask = float(b.bid1[i]), float(b.ask1[i])
        if not (bid > 0 and ask > 0):
            return None
        d = self.depth.get(i)
        return Quote(bid, ask, d[0] if d else None, d[1] if d else None, ts=float(b.last_ts[i]))


@dataclass
class FillSim:
    costs: CostModel
    quotes: Quotes
    seed: int = 7
    lat_lo_ms: float = 300.0
    lat_hi_ms: float = 500.0
    max_spread_pct: float = 0.05
    min_spread_floor: float = 0.30
    rng: Any = field(init=False)

    def __post_init__(self) -> None:
        self.rng = np.random.default_rng(self.seed)

    def latency_ms(self) -> float:
        return float(self.rng.uniform(self.lat_lo_ms, self.lat_hi_ms))

    def charges(self, side: Side, qty: int, price: float, day: date) -> float:
        return self.costs.leg(Segment.OPT, side, qty, max(price, 0.05), day).total

    def spread_ok(self, q: Quote) -> bool:
        return q.spread <= max(self.min_spread_floor, self.max_spread_pct * q.mid)

    def execute(
        self,
        c: Contract,
        side: Side,
        qty: int,
        ts: float,
        day: date,
        latency_ms: float = 0.0,
        force: bool = False,
    ) -> Fill:
        """Fill now against the current quote. `force` (exits) skips the spread check."""
        q = self.quotes.quote(c, ts)
        if q is None:
            return Fill(False, ts, side.value, qty, why="no two-sided quote")
        if not force and not self.spread_ok(q):
            return Fill(False, ts, side.value, qty, why=f"spread {q.spread:.2f} too wide")
        if side is Side.BUY:
            px, lv = walk(q.asks, qty, q.ask) if not q.model else (q.ask, 1)
        else:
            px, lv = walk(q.bids, qty, q.bid) if not q.model else (q.bid, 1)
        px = round(px, 2)
        return Fill(
            True,
            ts,
            side.value,
            qty,
            px,
            self.charges(side, qty, px, day),
            round(latency_ms, 1),
            q.model,
            lv,
        )

    def round_trip_charges(self, price: float, qty: int, day: date) -> float:
        return self.charges(Side.BUY, qty, price, day) + self.charges(Side.SELL, qty, price, day)
