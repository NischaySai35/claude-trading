# REUSE-CHECKED: conftest|fixtures across repo -> no existing tests (new repo)
from __future__ import annotations

from datetime import date, datetime, time

import pytest

from kitequant.config import MarketRules, RiskLimits, load_market_rules, load_risk_limits
from kitequant.core.timeutil import at
from kitequant.core.types import Bar
from kitequant.costs import CostModel


@pytest.fixture(scope="session")
def rules() -> MarketRules:
    return load_market_rules()


@pytest.fixture(scope="session")
def limits() -> RiskLimits:
    return load_risk_limits()


@pytest.fixture(scope="session")
def costs() -> CostModel:
    return CostModel()


DAY = date(2026, 6, 1)  # a Monday after the Apr-2026 STT change


def t(hh: int, mm: int, day: date = DAY) -> datetime:
    return at(day, time(hh, mm))


def bar(
    hh: int,
    mm: int,
    o: float,
    h: float,
    low: float,
    c: float,
    minutes: int = 1,
    symbol: str = "NIFTY-FUT",
    day: date = DAY,
) -> Bar:
    return Bar(symbol, t(hh, mm, day), minutes, o, h, low, c, 100.0)
