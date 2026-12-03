"""User money rules for the streaming brain (docs/23, owner RUN). PAPER only.

- capital (default Rs 20,000), hard daily loss cap 2.5% (Rs 500), aim 5% then lock
  max(4%, 60% of the day's peak) - the same rules as `SmartConfig` (day_aim_pct, day_floor_pct,
  day_lock_frac, daily_loss_pct).
- CRUCIAL: every entry's worst case must be <= the room left before the day floor.
  Buys: (entry - stop + slippage allowance) x qty + round-trip charges, never more than the full
  premium x qty + charges. Spreads: (width - credit) x qty + charges. If one lot does not fit
  the entry is skipped (sizing down below one lot is impossible).
- one position at a time, cooldown after a loss (and a short one after any exit), halt on cap.
"""
# REUSE-CHECKED: daily loss cap|profit lock|worst case across repo -> smartopt._day_floor /
# _lock_from implement the floor for the minute brain (kept as the reference formula here);
# risk.py (bar engine) sizes futures by stop distance. This is the per-entry worst-case gate.

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

PAUSE_FILE = Path("runs") / "stream" / "PAUSE"

LOT = 65


@dataclass
class RiskConfig:
    capital: float = 20_000.0
    daily_loss_pct: float = 0.025  # hard cap: Rs 500 on 20k
    day_aim_pct: float = 0.05  # profit lock arms at +5%
    day_floor_pct: float = 0.04  # ...then never below +4%
    day_lock_frac: float = 0.6  # ...or 60% of the peak, whichever is higher
    max_positions: int = 1
    max_lots: int = 4
    cooldown_loss_s: float = 300.0
    cooldown_any_s: float = 60.0
    slip_min_pts: float = 1.0  # stop slippage allowance in option points (min)
    slip_frac: float = 0.25  # ...or this share of the stop distance
    max_trades: int = 20
    pause_file: Path | None = None  # live only (run_child sets PAUSE_FILE); None in tests/replays
    # gap allowance beyond the stop, in units of |delta| x ATR1 (index points per minute):
    # tick mode checks stops every second (+0.4 s latency) -> ~3 sigma over 2 s ~ 0.55 ATR1;
    # minute replay checks once a minute, so one full adverse minute can pass the stop.
    gap_atr_tick: float = 0.55
    gap_atr_minute: float = 1.0


@dataclass
class Sizing:
    ok: bool
    lots: int = 0
    qty: int = 0
    worst_case_rs: float = 0.0
    room_rs: float = 0.0
    why: str = ""


@dataclass
class RiskState:
    """Day book-keeping. `day_net` is realised net P&L (after charges) for the IST day."""

    cfg: RiskConfig = field(default_factory=RiskConfig)
    day_net: float = 0.0
    peak: float = 0.0
    n_trades: int = 0
    halted: bool = False
    halt_why: str = ""
    last_exit_ts: float = -math.inf
    last_loss_ts: float = -math.inf
    open_positions: int = 0

    # ----------------------------------------------------------------- floor
    @property
    def cap_rs(self) -> float:
        return self.cfg.capital * self.cfg.daily_loss_pct

    @property
    def aim_rs(self) -> float:
        return self.cfg.capital * self.cfg.day_aim_pct

    def floor(self) -> float:
        """The day P&L that must never be breached: -cap, or the locked profit once aimed."""
        c = self.cfg
        if c.day_aim_pct and self.peak >= self.aim_rs:
            return max(c.day_lock_frac * self.peak, c.capital * c.day_floor_pct)
        return -self.cap_rs

    def room(self, unrealised: float = 0.0) -> float:
        """Rupees that can still be lost before the floor (>= 0)."""
        return max(0.0, self.day_net + unrealised - self.floor())

    # ----------------------------------------------------------------- gates
    def can_enter(self, ts: float) -> str:
        """'' if a new entry is allowed now, else the reason."""
        # 2 Dec (user decision): seconds brain paused = practice mode. It keeps deciding and
        # logging, but opens nothing while runs/stream/PAUSE exists. Delete the file to resume.
        if self.cfg.pause_file is not None and self.cfg.pause_file.exists():
            return "paused (practice mode: runs/stream/PAUSE)"
        if self.halted:
            return f"halted: {self.halt_why}"
        if self.open_positions >= self.cfg.max_positions:
            return "already in a position (max 1)"
        if self.n_trades >= self.cfg.max_trades:
            return "max trades used"
        if ts - self.last_loss_ts < self.cfg.cooldown_loss_s:
            return f"cooldown after a loss ({self.cfg.cooldown_loss_s - (ts - self.last_loss_ts):.0f}s)"
        if ts - self.last_exit_ts < self.cfg.cooldown_any_s:
            return "cooldown after the last exit"
        if self.room() <= 0:
            return "no room left before the day floor"
        return ""

    def slip_allowance(self, stop_pts: float, gap_pts: float = 0.0) -> float:
        return max(self.cfg.slip_min_pts, self.cfg.slip_frac * stop_pts, gap_pts)

    def worst_case_buy(
        self, premium: float, stop_pts: float, charges_lot: float, lots: int, gap_pts: float = 0.0
    ) -> float:
        """Worst loss of a long option: stop distance + slippage/gap, capped at the premium."""
        per = min(premium, stop_pts + self.slip_allowance(stop_pts, gap_pts))
        return (per * LOT + charges_lot) * lots

    @staticmethod
    def worst_case_spread(width: float, credit: float, charges_lot: float, lots: int) -> float:
        return (max(width - credit, 0.0) * LOT + charges_lot) * lots

    def size_buy(
        self,
        premium: float,
        stop_pts: float,
        charges_lot: float,
        want_lots: int = 1,
        gap_pts: float = 0.0,
    ) -> Sizing:
        room = self.room()
        lots = max(0, min(want_lots, self.cfg.max_lots))
        while lots > 0:
            wc = self.worst_case_buy(premium, stop_pts, charges_lot, lots, gap_pts)
            if wc <= room and premium * LOT * lots <= self.cfg.capital:
                return Sizing(True, lots, lots * LOT, round(wc, 2), round(room, 2))
            lots -= 1
        wc1 = self.worst_case_buy(premium, stop_pts, charges_lot, 1, gap_pts)
        return Sizing(
            False,
            0,
            0,
            round(wc1, 2),
            round(room, 2),
            f"worst case Rs {wc1:,.0f} for 1 lot > room Rs {room:,.0f}",
        )

    def size_spread(
        self, width: float, credit: float, charges_lot: float, want_lots: int = 1
    ) -> Sizing:
        room = self.room()
        lots = max(0, min(want_lots, self.cfg.max_lots))
        while lots > 0:
            wc = self.worst_case_spread(width, credit, charges_lot, lots)
            if wc <= room:
                return Sizing(True, lots, lots * LOT, round(wc, 2), round(room, 2))
            lots -= 1
        wc1 = self.worst_case_spread(width, credit, charges_lot, 1)
        return Sizing(
            False,
            0,
            0,
            round(wc1, 2),
            round(room, 2),
            f"spread worst case Rs {wc1:,.0f} for 1 lot > room Rs {room:,.0f}",
        )

    def max_stop_pts(self, premium: float, charges_lot: float, gap_pts: float = 0.0) -> float:
        """Largest option-point stop for one lot that still fits the room (after slippage)."""
        room = self.room() - charges_lot
        if room <= 0:
            return 0.0
        per = room / LOT  # stop + max(slip_min, slip_frac * stop, gap) <= per
        s = min(per - max(self.cfg.slip_min_pts, gap_pts), per / (1.0 + self.cfg.slip_frac))
        return max(0.0, min(s, premium))

    # ----------------------------------------------------------------- events
    def on_open(self) -> None:
        self.open_positions += 1

    def on_close(self, ts: float, net: float) -> None:
        self.open_positions = max(0, self.open_positions - 1)
        self.day_net += net
        self.peak = max(self.peak, self.day_net)
        self.n_trades += 1
        self.last_exit_ts = ts
        if net < 0:
            self.last_loss_ts = ts
        self.check_halt()

    def check_halt(self) -> None:
        if self.day_net <= -self.cap_rs + 1e-9:
            self.halted, self.halt_why = True, f"daily loss cap Rs {self.cap_rs:,.0f} hit"
        elif (
            self.cfg.day_aim_pct
            and self.peak >= self.aim_rs
            and self.day_net <= self.floor() + 1e-9
        ):
            self.halted, self.halt_why = (
                True,
                f"profit lock: day P&L back to floor Rs {self.floor():,.0f}",
            )

    def lock_breached(self, unrealised: float) -> bool:
        """True when the open trade's mark would take the day below its floor (exit now)."""
        return self.day_net + unrealised <= self.floor()

    def new_day(self) -> None:
        self.day_net = self.peak = 0.0
        self.n_trades = 0
        self.halted, self.halt_why = False, ""
        self.last_exit_ts = self.last_loss_ts = -math.inf
        self.open_positions = 0

    def snapshot(self) -> dict[str, float | bool | str]:
        return {
            "day_net": round(self.day_net, 2),
            "peak": round(self.peak, 2),
            "floor": round(self.floor(), 2),
            "room": round(self.room(), 2),
            "cap_rs": self.cap_rs,
            "aim_rs": self.aim_rs,
            "halted": self.halted,
            "halt_why": self.halt_why,
            "n_trades": self.n_trades,
        }
