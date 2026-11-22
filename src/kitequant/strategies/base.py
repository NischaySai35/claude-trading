"""Strategy protocol. Strategies see only completed decision bars and a read-only context.
They emit Signals; they never size, never place orders, never see broker objects."""
# REUSE-CHECKED: Strategy|StrategyContext|Protocol across repo -> no existing code (new repo)

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from kitequant.config import SessionRules
from kitequant.core.types import Bar, Instrument, Signal


@dataclass(frozen=True, slots=True)
class StrategyContext:
    now: datetime
    position_qty: int
    instrument: Instrument
    session: SessionRules


class Strategy(Protocol):
    @property
    def strategy_id(self) -> str: ...

    def on_session_start(self, day: date) -> None: ...

    def on_bar(self, bar: Bar, ctx: StrategyContext) -> list[Signal]: ...
