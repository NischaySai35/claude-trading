"""Independent watchdog logic (ADR-0008).

It runs as a SEPARATE process from the engine and reads BROKER TRUTH (positions, orders, MTM),
not the engine's internal state. This module holds the pure decision logic; the runner that
polls Kite every few seconds is added with the live adapter (Phase 6).
"""
# REUSE-CHECKED: watchdog|BrokerSnapshot across repo -> no existing code (new repo)

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class WatchdogAction(StrEnum):
    CANCEL_ALL = "CANCEL_ALL"
    FLATTEN_ALL = "FLATTEN_ALL"
    SET_KILL = "SET_KILL"
    ALERT = "ALERT"


@dataclass(frozen=True, slots=True)
class BrokerSnapshot:
    positions: dict[str, int]  # symbol -> signed qty (from the broker, not the engine)
    protected: dict[str, bool]  # symbol -> has a live resting stop order at the broker
    orders_last_minute: int
    orders_today: int
    consecutive_rejects: int
    broker_mtm: float  # day MTM as computed by the broker
    engine_heartbeat_age_s: float


@dataclass(frozen=True, slots=True)
class WatchdogLimits:
    max_orders_per_minute: int = 30
    max_orders_per_day: int = 300
    max_abs_qty: dict[str, int] | None = None
    max_daily_loss: float = 5000.0
    max_heartbeat_age_s: float = 10.0
    max_consecutive_rejects: int = 3
    unprotected_grace_ok: bool = False


def evaluate(snap: BrokerSnapshot, lim: WatchdogLimits) -> tuple[list[WatchdogAction], list[str]]:
    reasons: list[str] = []
    has_pos = any(q != 0 for q in snap.positions.values())

    if snap.orders_last_minute > lim.max_orders_per_minute:
        reasons.append(f"runaway orders: {snap.orders_last_minute}/min")
    if snap.orders_today > lim.max_orders_per_day:
        reasons.append(f"daily order cap exceeded: {snap.orders_today}")
    if snap.broker_mtm <= -lim.max_daily_loss:
        reasons.append(f"broker MTM {snap.broker_mtm:.0f} beyond daily loss limit")
    if has_pos and snap.engine_heartbeat_age_s > lim.max_heartbeat_age_s:
        reasons.append(
            f"engine heartbeat stale ({snap.engine_heartbeat_age_s:.0f}s) with open positions"
        )
    if snap.consecutive_rejects >= lim.max_consecutive_rejects:
        reasons.append(f"{snap.consecutive_rejects} consecutive order rejects")
    if lim.max_abs_qty:
        for sym, q in snap.positions.items():
            cap = lim.max_abs_qty.get(sym)
            if cap is not None and abs(q) > cap:
                reasons.append(f"position {sym} qty {q} exceeds cap {cap}")
    if not lim.unprotected_grace_ok:
        for sym, q in snap.positions.items():
            if q != 0 and not snap.protected.get(sym, False):
                reasons.append(f"position {sym} has no resting stop at the broker")

    if not reasons:
        return [], []
    return [
        WatchdogAction.CANCEL_ALL,
        WatchdogAction.FLATTEN_ALL,
        WatchdogAction.SET_KILL,
        WatchdogAction.ALERT,
    ], reasons
