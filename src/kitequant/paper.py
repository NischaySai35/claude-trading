"""Paper trading: live (or replayed) ticks -> the SAME Engine + a simulated broker.

No real orders are ever sent from here. Every tick is also recorded to data/ticks/ because
Kite does not provide historical ticks or expired-contract history (docs/04).
"""
# REUSE-CHECKED: paper|PaperSession|replay across repo -> no existing code (new repo)

from __future__ import annotations

import csv
import json
import time as _time
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

from kitequant.backtest import make_cost_fn
from kitequant.brain.runner import BrainRunner
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.eventlog import EventLog
from kitequant.core.timeutil import now_ist
from kitequant.core.types import Bar, Tick
from kitequant.costs import CostModel
from kitequant.data.bars import TickBarBuilder
from kitequant.engine import Engine
from kitequant.execution.sim_broker import SimBroker
from kitequant.metrics import compute
from kitequant.portfolio import Portfolio
from kitequant.risk import RiskKernel
from kitequant.safety import DEFAULT_KILL_FILE, is_killed
from kitequant.strategies.base import Strategy


def bars_to_ticks(bars: Iterable[Bar]) -> Iterator[Tick]:
    """Replay helper: 4 ticks per bar (open, extreme, extreme, close)."""
    for b in bars:
        mids = (b.low, b.high) if b.close >= b.open else (b.high, b.low)
        span = b.minutes * 60
        for frac, px in ((0.0, b.open), (0.33, mids[0]), (0.66, mids[1]), (0.98, b.close)):
            yield Tick(b.symbol, b.ts + timedelta(seconds=int(span * frac)), px)


class PaperSession:
    def __init__(
        self,
        strategy: Strategy,
        rules: MarketRules,
        limits: RiskLimits,
        costs: CostModel,
        run_dir: Path = Path("runs") / "paper",
        tick_dir: Path | None = Path("data") / "ticks",
        decision_minutes: int = 15,
        slippage_bps: float = 0.5,
        kill_file: Path = DEFAULT_KILL_FILE,
        brain: BrainRunner | None = None,
    ) -> None:
        self.run_dir = run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_ist().strftime("%Y%m%d-%H%M%S")
        self.log = EventLog(run_dir / f"events-{stamp}.jsonl")
        self.portfolio = Portfolio(limits.capital)
        self.engine = Engine(
            strategy,
            SimBroker(costs, rules, slippage_bps=slippage_bps, prefix="PAPER"),
            RiskKernel(limits, make_cost_fn(costs, slippage_bps)),
            self.portfolio,
            rules,
            decision_minutes,
            self.log,
            kill_switch=lambda: is_killed(kill_file),
            gate=(lambda: brain.gate(self._now)) if brain is not None else None,
        )
        self.brain = brain
        self._now: datetime | None = None
        self.builder = TickBarBuilder(1, rules.session.open)
        self.tick_dir = tick_dir
        self._tick_fh: TextIO | None = None
        self._tick_day: str | None = None
        self._last_status_wall: float | None = None  # wall-clock throttle
        self.ticks_seen = 0

    # ---------------------------------------------------------------- recording
    def _record(self, tick: Tick) -> None:
        if self.tick_dir is None:
            return
        day = tick.ts.strftime("%Y-%m-%d")
        if day != self._tick_day:
            if self._tick_fh:
                self._tick_fh.close()
            self.tick_dir.mkdir(parents=True, exist_ok=True)
            path = self.tick_dir / f"{day}.csv"
            new = not path.exists()
            self._tick_fh = path.open("a", newline="", encoding="utf-8")
            if new:
                csv.writer(self._tick_fh).writerow(["ts", "symbol", "ltp", "volume", "bid", "ask"])
            self._tick_day = day
        assert self._tick_fh is not None
        csv.writer(self._tick_fh).writerow(
            [tick.ts.isoformat(), tick.symbol, tick.ltp, tick.volume, tick.bid, tick.ask]
        )

    # ------------------------------------------------------------------- events
    def on_tick(self, tick: Tick) -> None:
        self.ticks_seen += 1
        self._record(tick)
        self._now = tick.ts
        self.engine.on_tick(tick)
        done = self.builder.update(tick)
        if done is not None:
            self.engine.on_bar(done, broker_fills=False)
            if self.brain is not None:
                self.brain.add_bar(done)
        self._maybe_status(tick.ts)

    def on_heartbeat(self, now: datetime) -> None:
        for b in self.builder.flush(now - timedelta(seconds=2)):  # small grace for late ticks
            self.engine.on_bar(b, broker_fills=False)
            if self.brain is not None:
                self.brain.add_bar(b)
        if self.brain is not None:
            self.brain.maybe_run(now)
        self._maybe_status(now)

    def run(self, stream: Iterable[Tick | None], until: datetime | None = None) -> None:
        """Consume ticks (None = heartbeat) until the stream ends or `until` is reached."""
        last: datetime | None = None
        try:
            for item in stream:
                if item is None:
                    last = now_ist()
                    self.on_heartbeat(last)
                else:
                    last = item.ts
                    self.on_tick(item)
                if until is not None and last >= until:
                    break
            else:
                if last is not None:  # finite (replay) stream: close the last partial bar
                    self.on_heartbeat(last + timedelta(minutes=2))
        finally:
            self.write_status(now_ist())
            self.close()

    # ------------------------------------------------------------------- status
    def _maybe_status(self, now: datetime) -> None:
        wall = _time.monotonic()
        if self._last_status_wall is None or wall - self._last_status_wall >= 2.0:
            self.write_status(now)

    def write_status(self, now: datetime) -> None:
        self._last_status_wall = _time.monotonic()
        eng = self.engine
        trades = self.portfolio.trades
        status = {
            "ts": now.isoformat(),
            "strategy": eng.strategy.strategy_id,
            "ticks_seen": self.ticks_seen,
            "halted": eng.halted,
            "kill_switch": eng.kill_switch(),
            "day_net_pnl": self.portfolio.day_net_pnl(),
            "total_net_pnl": round(sum(self.portfolio.daily_realized.values()), 2),
            "positions": {
                s: {
                    "qty": p.qty,
                    "avg": p.avg_price,
                    "last": p.last_price,
                    "unrealized": round(p.unrealized, 2),
                }
                for s, p in self.portfolio.positions.items()
            },
            "resting_stops": {
                s: {"stop": b.stop, "target": b.target} for s, b in eng.broker.brackets.items()
            },
            "orders_today": eng.orders_today,
            "rejections": dict(eng.rejections),
            "brain": self.brain.status() if self.brain is not None else None,
            "trades": [
                {
                    "symbol": t.symbol,
                    "dir": t.direction,
                    "qty": t.qty,
                    "entry": t.entry_price,
                    "exit": t.exit_price,
                    "entry_ts": t.entry_ts.isoformat(),
                    "exit_ts": t.exit_ts.isoformat(),
                    "net": t.net_pnl,
                    "costs": t.costs,
                    "reason": t.exit_reason,
                }
                for t in trades[-50:]
            ],
        }
        tmp = self.run_dir / "status.json.tmp"
        tmp.write_text(json.dumps(status, indent=2), "utf-8")
        try:
            tmp.replace(self.run_dir / "status.json")
        except PermissionError:
            pass  # Windows: a reader (dashboard) holds the file; the next write wins

    def summary(self) -> str:
        m = compute(self.portfolio.trades, self.portfolio.daily_realized, self.portfolio.capital)
        return (
            f"Paper session: ticks={self.ticks_seen} trades={m.n_trades} "
            f"net=Rs {m.net_pnl:,.0f} costs=Rs {m.total_costs:,.0f} "
            f"halted={self.engine.halted} rejections={dict(self.engine.rejections)}"
        )

    def close(self) -> None:
        if self._tick_fh:
            self._tick_fh.close()
            self._tick_fh = None
        self.log.close()
