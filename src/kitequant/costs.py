"""Zerodha + statutory transaction cost model (dated). Every fill in backtest, paper and live
goes through this, so no report ever shows gross-only PnL (principle P9)."""
# REUSE-CHECKED: CostModel|brokerage|stt across repo -> no existing code (new repo)

from __future__ import annotations

from datetime import date

from kitequant.config import CostVersion, load_cost_versions
from kitequant.core.types import CostBreakdown, Instrument, Segment, Side


class CostModel:
    def __init__(
        self, versions: list[CostVersion] | None = None, backfill_earliest: bool = False
    ) -> None:
        """backfill_earliest: for dates before the first version, use the earliest known
        rates (pessimistic for old research data, since Indian charges have only risen)."""
        self.backfill_earliest = backfill_earliest
        self._versions = versions if versions is not None else load_cost_versions()
        if not self._versions:
            raise ValueError("no cost versions configured")

    def version_for(self, trade_date: date) -> CostVersion:
        chosen = None
        for v in self._versions:
            if v.effective_from <= trade_date:
                chosen = v
        if chosen is None and self.backfill_earliest:
            return self._versions[0]
        if chosen is None:
            raise ValueError(f"no cost version in force on {trade_date}")
        return chosen

    def leg(
        self, segment: Segment, side: Side, qty: int, price: float, trade_date: date
    ) -> CostBreakdown:
        """Costs for one executed order (one leg)."""
        if qty <= 0 or price <= 0:
            return CostBreakdown()
        v = self.version_for(trade_date)
        r = v.segments[segment]
        turnover = qty * price

        if "brokerage_flat" in r:
            brokerage = r["brokerage_flat"]
        else:
            brokerage = min(turnover * r.get("brokerage_pct", 0.0), r.get("brokerage_cap", 0.0))

        stt = turnover * (r["stt_sell"] if side is Side.SELL else r.get("stt_buy", 0.0))
        exchange = turnover * r["exchange_txn"]
        sebi = turnover * v.sebi_per_crore / 1e7
        stamp = turnover * r["stamp_buy"] if side is Side.BUY else 0.0
        gst = (brokerage + exchange + sebi) * v.gst
        return CostBreakdown(
            brokerage=round(brokerage, 2),
            stt=round(stt, 2),
            exchange=round(exchange, 2),
            sebi=round(sebi, 2),
            stamp=round(stamp, 2),
            gst=round(gst, 2),
        )

    def round_trip(
        self,
        instrument: Instrument,
        qty: int,
        entry_price: float,
        exit_price: float,
        trade_date: date,
        direction: int = 1,
    ) -> CostBreakdown:
        entry_side = Side.from_sign(direction)
        a = self.leg(instrument.segment, entry_side, qty, entry_price, trade_date)
        b = self.leg(instrument.segment, entry_side.opposite, qty, exit_price, trade_date)
        return a + b

    def breakeven_move(
        self, instrument: Instrument, qty: int, price: float, trade_date: date
    ) -> float:
        """Price move per unit needed just to pay round-trip costs."""
        total = self.round_trip(instrument, qty, price, price, trade_date).total
        return total / qty if qty else 0.0
