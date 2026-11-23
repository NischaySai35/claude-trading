"""Core domain types shared by every layer.

All timestamps are timezone-aware datetimes in IST. Prices are floats rounded to the
instrument tick size at the order/fill boundary.
"""
# REUSE-CHECKED: class|def|Bar|Tick|Signal across repo -> no existing code (new repo)

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY

    @staticmethod
    def from_sign(sign: int) -> Side:
        if sign == 0:
            raise ValueError("sign must be non-zero")
        return Side.BUY if sign > 0 else Side.SELL


class Segment(StrEnum):
    EQ_INTRADAY = "EQ_INTRADAY"
    EQ_DELIVERY = "EQ_DELIVERY"
    FUT = "FUT"
    OPT = "OPT"


class OrderType(StrEnum):
    MARKET = "MARKET"  # sent to Kite as MARKET with market_protection (never protection=0)
    LIMIT = "LIMIT"


class RiskVerdict(StrEnum):
    APPROVE = "APPROVE"
    RESIZE = "RESIZE"
    REJECT = "REJECT"
    HALT = "HALT"


class FillReason(StrEnum):
    ENTRY = "ENTRY"
    STOP = "STOP"
    TARGET = "TARGET"
    EXIT = "EXIT"
    FLATTEN = "FLATTEN"


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    segment: Segment
    exchange: str
    lot_size: int
    tick_size: float
    freeze_qty: int

    def round_price(self, price: float) -> float:
        ticks = round(price / self.tick_size)
        return round(ticks * self.tick_size, 6)


@dataclass(frozen=True, slots=True)
class Bar:
    """OHLCV bar. `ts` is the bar START time; the bar is complete at `end`."""

    symbol: str
    ts: datetime
    minutes: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def end(self) -> datetime:
        return self.ts + timedelta(minutes=self.minutes)


@dataclass(frozen=True, slots=True)
class Tick:
    symbol: str
    ts: datetime
    ltp: float
    volume: float = 0.0  # cumulative day volume as reported by the feed
    bid: float | None = None
    ask: float | None = None
    oi: float | None = None  # open interest (F&O, full mode)
    bid_qty: float | None = None  # total quantity on all bid levels (full mode)
    ask_qty: float | None = None  # total quantity on all ask levels (full mode)


@dataclass(frozen=True, slots=True)
class Signal:
    """A strategy's wish. direction: +1 long, -1 short, 0 = exit/flat."""

    strategy_id: str
    symbol: str
    ts: datetime
    direction: int
    ref_price: float
    stop: float | None = None
    target: float | None = None
    reason: str = ""

    @property
    def expected_move(self) -> float:
        """Expected gross favourable move per unit (target distance)."""
        if self.target is None:
            return 0.0
        return abs(self.target - self.ref_price)


@dataclass(frozen=True, slots=True)
class OrderIntent:
    intent_id: str
    strategy_id: str
    symbol: str
    side: Side
    qty: int
    order_type: OrderType
    ts: datetime
    ref_price: float
    limit_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    is_exit: bool = False
    reason: str = ""

    @property
    def expected_move(self) -> float:
        if self.take_profit is None:
            return 0.0
        return abs(self.take_profit - self.ref_price)

    @property
    def risk_per_unit(self) -> float:
        if self.stop_loss is None:
            return float("inf")
        return abs(self.ref_price - self.stop_loss)


@dataclass(frozen=True, slots=True)
class RiskDecision:
    intent_id: str
    verdict: RiskVerdict
    approved_qty: int
    reasons: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.verdict in (RiskVerdict.APPROVE, RiskVerdict.RESIZE) and self.approved_qty > 0


@dataclass(frozen=True, slots=True)
class CostBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    gst: float = 0.0

    @property
    def total(self) -> float:
        return round(
            self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst, 2
        )

    def __add__(self, other: CostBreakdown) -> CostBreakdown:
        return CostBreakdown(
            brokerage=round(self.brokerage + other.brokerage, 2),
            stt=round(self.stt + other.stt, 2),
            exchange=round(self.exchange + other.exchange, 2),
            sebi=round(self.sebi + other.sebi, 2),
            stamp=round(self.stamp + other.stamp, 2),
            gst=round(self.gst + other.gst, 2),
        )


@dataclass(frozen=True, slots=True)
class Fill:
    fill_id: str
    intent_id: str
    strategy_id: str
    symbol: str
    side: Side
    qty: int
    price: float
    ts: datetime
    costs: CostBreakdown
    reason: FillReason


@dataclass(slots=True)
class Position:
    symbol: str
    strategy_id: str
    qty: int  # signed: +long / -short
    avg_price: float
    opened_ts: datetime
    entry_costs: float = 0.0
    initial_risk_per_unit: float = 0.0
    last_price: float = 0.0

    @property
    def unrealized(self) -> float:
        return (self.last_price - self.avg_price) * self.qty


@dataclass(frozen=True, slots=True)
class ContextGate:
    """Advisory context (e.g. from the AI brain). Can only REDUCE risk: scale size down or
    block new entries. Never creates or enlarges a trade."""

    size_multiplier: float  # 0..1
    do_not_trade: bool
    source: str = ""


@dataclass(frozen=True, slots=True)
class Trade:
    """A closed round trip (net of costs)."""

    symbol: str
    strategy_id: str
    direction: int
    qty: int
    entry_ts: datetime
    entry_price: float
    exit_ts: datetime
    exit_price: float
    gross_pnl: float
    costs: float
    exit_reason: str
    initial_risk: float = 0.0  # Rs at risk at entry (stop distance * qty)
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def net_pnl(self) -> float:
        return round(self.gross_pnl - self.costs, 2)

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.initial_risk if self.initial_risk > 0 else 0.0
