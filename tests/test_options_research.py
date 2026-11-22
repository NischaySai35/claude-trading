# REUSE-CHECKED: test_condor|test_sim across repo -> none (tests options/sim.py, options/condor.py)
from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path

import pytest

from kitequant.core.timeutil import IST
from kitequant.daily_research import todays_costs
from kitequant.data.synthetic import generate_intraday
from kitequant.options.chain import OptionQuote, summarise
from kitequant.options.condor import (
    ledger_add,
    ledger_read,
    ledger_settle,
    plan_condor,
    realised_vol,
    settle_value,
)
from kitequant.options.sim import condor_backtest, next_expiry, scalp_grid
from tests.test_regime_daily import daily_series


def test_next_expiry_switches_thursday_to_tuesday() -> None:
    assert next_expiry(date(2024, 6, 3)).weekday() == 3  # Thursday era
    assert next_expiry(date(2026, 6, 1)).weekday() == 1  # Tuesday era


def test_condor_loss_never_exceeds_wing_width() -> None:
    bars = daily_series(400, 0.0, seed=11, start=20000.0)
    vix = [b.__class__("INDIA-VIX", b.ts, 375, 15, 15, 15, 15) for b in bars]
    trades = condor_backtest(bars, vix, todays_costs(), short_sd=1.0, wing_pts=300, stop_mult=99)
    assert len(trades) > 40
    for t in trades:
        assert t.exit_value <= 300 + 1e-6  # defined risk
        assert t.net_rs >= -(300 - t.credit) * 65 - 1000  # + charges


def test_scalp_grid_runs_and_costs_bite() -> None:
    bars = generate_intraday(days=12, seed=2)
    vix = {b.ts.date(): 14.0 for b in bars}
    rows = scalp_grid(bars, vix, todays_costs(), tps=(0.1,), sls=(0.2,), entries_per_day=4)
    assert rows[0].trades > 10
    assert rows[0].expectancy < 0  # no edge in synthetic data -> charges + spread lose


def _chain() -> object:
    from kitequant.options.pricing import black76

    t = 4 / 365
    quotes = []
    for k in range(25000, 26601, 50):
        for call in (True, False):
            px = black76(25750, k, t, 0.15, 0.065, call).price
            quotes.append(OptionQuote(k, call, round(max(px, 0.05), 2), 1000, 0, 0.15))
    return summarise("NIFTY", date(2026, 12, 1), 25750, quotes)


def test_plan_condor_trades_only_when_premium_rich_and_in_dte_window() -> None:
    chain = _chain()
    now = datetime(2026, 11, 27, 15, 0, tzinfo=IST)  # 4 days to expiry
    ok = plan_condor(chain, 0.17, 0.12, now, 65, 25000)  # type: ignore[arg-type]
    assert ok.decision == "TRADE" and ok.credit_pts > 0 and ok.max_loss_pts < 300
    assert ok.legs[0].qty == -1 and ok.legs[1].qty == 1
    cheap = plan_condor(chain, 0.12, 0.13, now, 65, 25000)  # type: ignore[arg-type]
    assert cheap.decision == "SKIP" and "not rich" in cheap.reason
    early = plan_condor(chain, 0.17, 0.12, datetime(2026, 11, 20, 15, 0, tzinfo=IST), 65, 25000)  # type: ignore[arg-type]
    assert early.decision == "SKIP"
    tiny_budget = plan_condor(chain, 0.17, 0.12, now, 65, 1000)  # type: ignore[arg-type]
    assert tiny_budget.decision == "SKIP" and "risk budget" in tiny_budget.reason


def test_settle_and_ledger(tmp_path: Path) -> None:
    legs = [
        {"strike": 26000, "call": True, "qty": -1},
        {"strike": 26300, "call": True, "qty": 1},
        {"strike": 25500, "call": False, "qty": -1},
        {"strike": 25200, "call": False, "qty": 1},
    ]
    assert settle_value(legs, 25800) == 0  # inside the tent: keep the full credit
    assert settle_value(legs, 27000) == pytest.approx(300)  # capped by wings
    chain = _chain()
    plan = plan_condor(chain, 0.17, 0.12, datetime(2026, 11, 27, 15, 0, tzinfo=IST), 65, 25000)  # type: ignore[arg-type]
    f = tmp_path / "ledger.jsonl"
    ledger_add(plan, datetime(2026, 11, 27, 15, 0, tzinfo=IST), f)
    rows = ledger_settle({"2026-12-01": 25750.0}, f)
    assert rows[0]["status"] == "SETTLED" and rows[0]["net_rs"] > 0
    assert ledger_read(f)[0]["status"] == "SETTLED"


def test_realised_vol_scale() -> None:
    closes = [100 * (1.01 if i % 2 else 0.99) ** (i % 2) for i in range(30)]
    assert 0.05 < realised_vol(closes) < 0.5
    assert time(14, 30) < time(15, 25)
