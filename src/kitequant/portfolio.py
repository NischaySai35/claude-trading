"""Position and PnL accounting. Costs are charged at fill time, so realized PnL is always net."""
# REUSE-CHECKED: Portfolio|apply_fill|realized across repo -> no existing code (new repo)

from __future__ import annotations

from datetime import date, datetime

from kitequant.core.types import Fill, Position, Trade


class Portfolio:
    def __init__(self, capital: float) -> None:
        self.capital = capital
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.daily_realized: dict[date, float] = {}
        self.current_day: date | None = None
        self.consecutive_losses = 0
        self.last_loss_ts: datetime | None = None
        self.total_costs = 0.0
        self.peak_equity = capital
        self._realized_before_today = 0.0
        self._week_before_today = 0.0

    # ----------------------------------------------------------------- session
    def start_day(self, day: date) -> None:
        self.current_day = day
        self.daily_realized.setdefault(day, 0.0)
        before = {d: v for d, v in self.daily_realized.items() if d < day}
        self._realized_before_today = sum(before.values())
        self.peak_equity = max(self.peak_equity, self.capital + self._realized_before_today)
        week = day.isocalendar()[:2]
        self._week_before_today = sum(v for d, v in before.items() if d.isocalendar()[:2] == week)

    def _today_realized(self) -> float:
        return self.daily_realized.get(self.current_day, 0.0) if self.current_day else 0.0

    def week_net_pnl(self) -> float:
        return round(self._week_before_today + self._today_realized(), 2)

    def drawdown_pct(self) -> float:
        eq = self.capital + self._realized_before_today + self._today_realized() + self.unrealized()
        peak = max(self.peak_equity, eq)
        return max(0.0, (peak - eq) / peak) if peak > 0 else 0.0

    def _book(self, amount: float) -> None:
        assert self.current_day is not None, "start_day() must be called first"
        self.daily_realized[self.current_day] = round(
            self.daily_realized.get(self.current_day, 0.0) + amount, 2
        )

    # ------------------------------------------------------------------- fills
    def apply_fill(self, fill: Fill, stop_loss: float | None = None) -> Trade | None:
        costs = fill.costs.total
        self.total_costs = round(self.total_costs + costs, 2)
        self._book(-costs)
        signed = fill.qty * fill.side.sign
        pos = self.positions.get(fill.symbol)

        if pos is None or pos.qty == 0:
            risk = abs(fill.price - stop_loss) if stop_loss is not None else 0.0
            self.positions[fill.symbol] = Position(
                symbol=fill.symbol,
                strategy_id=fill.strategy_id,
                qty=signed,
                avg_price=fill.price,
                opened_ts=fill.ts,
                entry_costs=costs,
                initial_risk_per_unit=risk,
                last_price=fill.price,
            )
            return None

        if (pos.qty > 0) == (signed > 0):
            raise ValueError("adding to an open position is not supported (no pyramiding)")
        if abs(signed) > abs(pos.qty):
            raise ValueError("fill would flip the position; exits must not exceed position size")

        closed = abs(signed)
        direction = 1 if pos.qty > 0 else -1
        gross = round((fill.price - pos.avg_price) * closed * direction, 2)
        self._book(gross)
        share = closed / abs(pos.qty)
        entry_cost_share = round(pos.entry_costs * share, 2)
        trade = Trade(
            symbol=fill.symbol,
            strategy_id=pos.strategy_id,
            direction=direction,
            qty=closed,
            entry_ts=pos.opened_ts,
            entry_price=pos.avg_price,
            exit_ts=fill.ts,
            exit_price=fill.price,
            gross_pnl=gross,
            costs=round(entry_cost_share + costs, 2),
            exit_reason=fill.reason.value,
            initial_risk=round(pos.initial_risk_per_unit * closed, 2),
        )
        self.trades.append(trade)
        if trade.net_pnl < 0:
            self.consecutive_losses += 1
            self.last_loss_ts = fill.ts
        else:
            self.consecutive_losses = 0

        remaining = pos.qty + signed
        if remaining == 0:
            del self.positions[fill.symbol]
        else:
            pos.qty = remaining
            pos.entry_costs = round(pos.entry_costs - entry_cost_share, 2)
        return trade

    # ------------------------------------------------------------------ marks
    def mark(self, symbol: str, price: float) -> None:
        pos = self.positions.get(symbol)
        if pos is not None:
            pos.last_price = price

    def unrealized(self) -> float:
        return round(sum(p.unrealized for p in self.positions.values()), 2)

    def day_net_pnl(self) -> float:
        realized = self.daily_realized.get(self.current_day, 0.0) if self.current_day else 0.0
        return round(realized + self.unrealized(), 2)

    def gross_notional(self) -> float:
        return sum(abs(p.qty) * p.last_price for p in self.positions.values())

    def signed_positions(self) -> dict[str, int]:
        return {s: p.qty for s, p in self.positions.items()}

    def equity(self) -> float:
        return round(self.capital + sum(self.daily_realized.values()) + self.unrealized(), 2)
