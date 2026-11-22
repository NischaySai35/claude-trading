"""Load YAML config into typed objects. Numbers live in config/, never in code."""
# REUSE-CHECKED: load_config|yaml|RiskLimits across repo -> no existing code (new repo)

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date, time
from pathlib import Path
from typing import Any

import yaml

from kitequant.core.timeutil import parse_hhmm
from kitequant.core.types import Instrument, Segment

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


@dataclass(frozen=True, slots=True)
class SessionRules:
    open: time
    close: time
    no_entry_before: time
    no_entry_after: time
    flatten_at: time


@dataclass(frozen=True, slots=True)
class BrokerLimits:
    orders_per_second: int
    orders_per_minute: int
    orders_per_day: int
    modifications_per_order: int
    sebi_unregistered_ops_threshold: int


@dataclass(frozen=True, slots=True)
class MarketRules:
    session: SessionRules
    instruments: dict[str, Instrument]
    broker_limits: BrokerLimits

    def instrument(self, symbol: str) -> Instrument:
        try:
            return self.instruments[symbol]
        except KeyError:
            raise KeyError(
                f"unknown instrument {symbol!r}; add it to config/market_rules.yaml"
            ) from None


@dataclass(frozen=True, slots=True)
class RiskLimits:
    capital: float
    max_daily_loss_pct: float
    max_weekly_loss_pct: float
    max_total_drawdown_pct: float
    max_risk_per_trade_pct: float
    require_stop_loss: bool
    max_position_lots: int
    max_gross_notional: float
    max_open_positions: int
    min_edge_to_cost: float
    max_orders_per_minute: int
    max_orders_per_day: int
    max_price_deviation_pct: float
    loss_streak_limit: int
    loss_streak_cooldown_min: int
    max_trades_per_day: int = 3

    def tightened(self, **changes: Any) -> RiskLimits:
        """Return a copy with limits changed ONLY in the safer direction."""
        safer_is_bigger = {"min_edge_to_cost", "loss_streak_cooldown_min"}
        looser_is_bigger = {f.name for f in fields(self)} - safer_is_bigger - {"capital"}
        current = {f.name: getattr(self, f.name) for f in fields(self)}
        for key, value in changes.items():
            old = current[key]
            if key == "require_stop_loss":
                if old and not value:
                    raise ValueError("cannot disable require_stop_loss at runtime")
            elif key in safer_is_bigger:
                if value < old:
                    raise ValueError(f"{key} can only be raised at runtime")
            elif key in looser_is_bigger and value > old:
                raise ValueError(f"{key} can only be reduced at runtime ({old} -> {value})")
            elif key == "capital":
                raise ValueError("capital cannot be changed at runtime")
            current[key] = value
        return RiskLimits(**current)


@dataclass(frozen=True, slots=True)
class CostVersion:
    effective_from: date
    gst: float
    sebi_per_crore: float
    segments: dict[Segment, dict[str, float]]


def load_market_rules(path: Path | None = None) -> MarketRules:
    raw = _load_yaml(path or DEFAULT_CONFIG_DIR / "market_rules.yaml")
    s = raw["session"]
    session = SessionRules(
        open=parse_hhmm(s["open"]),
        close=parse_hhmm(s["close"]),
        no_entry_before=parse_hhmm(s["no_entry_before"]),
        no_entry_after=parse_hhmm(s["no_entry_after"]),
        flatten_at=parse_hhmm(s["flatten_at"]),
    )
    instruments = {
        sym: Instrument(
            symbol=sym,
            segment=Segment(spec["segment"]),
            exchange=str(spec["exchange"]),
            lot_size=int(spec["lot_size"]),
            tick_size=float(spec["tick_size"]),
            freeze_qty=int(spec["freeze_qty"]),
        )
        for sym, spec in raw["instruments"].items()
    }
    bl = raw["broker_limits"]
    limits = BrokerLimits(**{k: int(v) for k, v in bl.items()})
    return MarketRules(session=session, instruments=instruments, broker_limits=limits)


def load_risk_limits(path: Path | None = None, **overrides: Any) -> RiskLimits:
    raw = _load_yaml(path or DEFAULT_CONFIG_DIR / "risk.yaml")
    raw.update(overrides)
    names = {f.name for f in fields(RiskLimits)}
    missing = names - raw.keys()
    if missing:
        raise ValueError(f"risk.yaml missing keys: {sorted(missing)}")
    return RiskLimits(**{k: raw[k] for k in names})


def load_cost_versions(path: Path | None = None) -> list[CostVersion]:
    raw = _load_yaml(path or DEFAULT_CONFIG_DIR / "costs.yaml")
    versions = []
    for v in raw["versions"]:
        eff = v["effective_from"]
        if not isinstance(eff, date):
            eff = date.fromisoformat(str(eff))
        segs = {
            Segment(name): {k: float(x) for k, x in spec.items()}
            for name, spec in v["segments"].items()
        }
        versions.append(
            CostVersion(
                effective_from=eff,
                gst=float(v["gst"]),
                sebi_per_crore=float(v["sebi_per_crore"]),
                segments=segs,
            )
        )
    versions.sort(key=lambda cv: cv.effective_from)
    return versions
