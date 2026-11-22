"""User profile: the "control panel" settings (config/profile.yaml).

Compulsory: instrument, capital, mode. Everything else has a default.
Every value is checked against GUARDRAILS, hard limits in code that no profile, flag or
dashboard can exceed. The profile is applied on top of config/risk.yaml.
"""
# REUSE-CHECKED: profile|guardrails|settings across repo -> config.py loads raw YAML; this is
# the user-facing, validated layer on top of it

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from kitequant.config import DEFAULT_CONFIG_DIR, MarketRules, RiskLimits, load_risk_limits

PROFILE_PATH = DEFAULT_CONFIG_DIR / "profile.yaml"

STRATEGIES = ("orb", "vwap_revert", "macross")
TIMEFRAMES = (1, 3, 5, 10, 15, 30, 60)
MODES = ("paper", "backtest")  # "live" is deliberately not selectable (Phase 6 gates)

# Hard limits. (min, max) inclusive. Percentages are in percent units.
GUARDRAILS: dict[str, tuple[float, float]] = {
    "capital": (10_000, 1_00_00_000),
    "risk_per_trade_pct": (0.25, 2.0),
    "daily_loss_pct": (0.5, 5.0),
    "weekly_loss_pct": (1.0, 10.0),
    "max_drawdown_pct": (5.0, 25.0),
    "max_open_positions": (1, 5),
    "max_trades_per_day": (1, 20),
    "rr": (0.5, 5.0),
    "stop_pct": (0.05, 2.0),
    "min_edge_to_cost": (2.0, 10.0),
    "min_confidence": (0.5, 0.95),
    "slippage_bps": (0.0, 20.0),
    "brain_every_min": (15, 240),
    "brain_daily_usd": (0.5, 20.0),
}


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class MLFilter:
    enabled: bool = False
    model_path: str = "models/meta_orb.json"
    min_confidence: float = 0.6


@dataclass(frozen=True)
class BrainSettings:
    mode: str = "off"  # off | shadow (log only) | apply (may only shrink/block entries)
    every_min: int = 60  # debate interval during market hours
    daily_usd: float = 5.0  # hard daily Claude API budget


@dataclass(frozen=True)
class Profile:
    # ---- compulsory
    instrument: str
    capital: float
    mode: str = "paper"
    # ---- optional (defaults)
    strategy: str = "orb"
    timeframe_min: int = 15
    risk_per_trade_pct: float = 1.0
    daily_loss_pct: float = 2.0
    weekly_loss_pct: float = 5.0
    max_drawdown_pct: float = 15.0
    max_open_positions: int = 1
    max_trades_per_day: int = 3
    rr: float = 2.0
    stop_pct: float = 0.12  # stop width as % of price
    min_edge_to_cost: float = 3.0
    slippage_bps: float = 0.5
    ml_filter: MLFilter = field(default_factory=MLFilter)
    brain: BrainSettings = field(default_factory=BrainSettings)

    # ------------------------------------------------------------------ checks
    def validate(self, rules: MarketRules | None = None) -> list[str]:
        """Raise ProfileError on invalid settings; return a list of warnings."""
        errors: list[str] = []
        warnings: list[str] = []
        if self.mode not in MODES:
            errors.append(f"mode must be one of {MODES} (live trading is not available yet)")
        if self.strategy not in STRATEGIES:
            errors.append(f"strategy must be one of {STRATEGIES}")
        if self.timeframe_min not in TIMEFRAMES:
            errors.append(f"timeframe_min must be one of {TIMEFRAMES}")
        values = asdict(self)
        values["min_confidence"] = self.ml_filter.min_confidence
        values["brain_every_min"] = self.brain.every_min
        values["brain_daily_usd"] = self.brain.daily_usd
        if self.brain.mode not in ("off", "shadow", "apply"):
            errors.append("brain.mode must be off, shadow or apply")
        for key, (lo, hi) in GUARDRAILS.items():
            v = values[key]
            if not (lo <= v <= hi):
                errors.append(f"{key}={v} outside safe range [{lo}, {hi}]")
        if self.daily_loss_pct < self.risk_per_trade_pct:
            errors.append("daily_loss_pct must be >= risk_per_trade_pct")
        if rules is not None and self.instrument not in rules.instruments:
            errors.append(
                f"unknown instrument {self.instrument!r}; known: {sorted(rules.instruments)}"
            )
        if errors:
            raise ProfileError("; ".join(errors))
        if self.timeframe_min < 5:
            warnings.append(
                f"{self.timeframe_min}-minute decisions: typical moves are smaller than "
                "round-trip charges; the edge-to-cost rule will reject most trades."
            )
        if self.risk_per_trade_pct > 1.0:
            warnings.append(
                "risk per trade above 1%: a normal losing streak of 10 trades "
                f"costs ~{10 * self.risk_per_trade_pct:.0f}% of capital."
            )
        if self.ml_filter.enabled and not Path(self.ml_filter.model_path).exists():
            warnings.append(f"ML filter enabled but model not found: {self.ml_filter.model_path}")
        return warnings

    # ------------------------------------------------------------------ apply
    def risk_limits(self, base: RiskLimits | None = None) -> RiskLimits:
        base = base or load_risk_limits()
        return replace(
            base,
            capital=float(self.capital),
            max_risk_per_trade_pct=self.risk_per_trade_pct / 100,
            max_daily_loss_pct=self.daily_loss_pct / 100,
            max_weekly_loss_pct=self.weekly_loss_pct / 100,
            max_total_drawdown_pct=self.max_drawdown_pct / 100,
            max_open_positions=int(self.max_open_positions),
            min_edge_to_cost=self.min_edge_to_cost,
            max_trades_per_day=int(self.max_trades_per_day),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def profile_from_dict(raw: dict[str, Any]) -> Profile:
    missing = [k for k in ("instrument", "capital") if raw.get(k) in (None, "")]
    if missing:
        raise ProfileError(f"compulsory settings missing: {missing}")
    known = {f for f in Profile.__dataclass_fields__}
    unknown = set(raw) - known
    if unknown:
        raise ProfileError(f"unknown settings: {sorted(unknown)}")
    data = dict(raw)
    ml = data.pop("ml_filter", None) or {}
    br = data.pop("brain", None) or {}
    if not isinstance(ml, dict) or not isinstance(br, dict):
        raise ProfileError("ml_filter and brain must be mappings")
    if br.get("mode") is False:  # YAML 1.1 reads a bare `off` as boolean False
        br["mode"] = "off"
    return Profile(**data, ml_filter=MLFilter(**ml), brain=BrainSettings(**br))


def load_profile(path: Path = PROFILE_PATH, rules: MarketRules | None = None) -> Profile:
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    p = profile_from_dict(raw)
    p.validate(rules)
    return p


def save_profile(p: Profile, path: Path = PROFILE_PATH, rules: MarketRules | None = None) -> None:
    p.validate(rules)  # never write an invalid profile
    header = (
        "# Control panel settings (edited by you or the dashboard Settings tab).\n"
        "# Compulsory: instrument, capital, mode. Safe ranges: see GUARDRAILS in "
        "src/kitequant/profile.py\n"
    )
    path.write_text(header + yaml.safe_dump(p.to_dict(), sort_keys=False), "utf-8")
