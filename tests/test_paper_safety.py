# REUSE-CHECKED: test_paper|test_watchdog|test_kite across repo -> none (new repo)
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from kitequant.backtest import run_backtest
from kitequant.brokers.kite import parse_request_token, token_is_fresh
from kitequant.config import MarketRules, RiskLimits
from kitequant.core.timeutil import IST
from kitequant.costs import CostModel
from kitequant.data.synthetic import generate_intraday
from kitequant.paper import PaperSession, bars_to_ticks
from kitequant.safety import clear_kill, is_killed, set_kill
from kitequant.strategies.orb import OpeningRangeBreakout
from kitequant.watchdog import BrokerSnapshot, WatchdogAction, WatchdogLimits, evaluate


def test_paper_replay_runs_and_writes_status(
    tmp_path: Path, rules: MarketRules, limits: RiskLimits, costs: CostModel
) -> None:
    bars = generate_intraday(days=10, seed=21)
    s = PaperSession(
        OpeningRangeBreakout(),
        rules,
        limits,
        costs,
        tmp_path / "run",
        tick_dir=tmp_path / "ticks",
        kill_file=tmp_path / "KILL",
    )
    s.run(bars_to_ticks(bars))
    status = json.loads((tmp_path / "run" / "status.json").read_text("utf-8"))
    assert status["ticks_seen"] == len(bars) * 4
    assert status["positions"] == {}  # flat after every session
    assert list((tmp_path / "ticks").glob("*.csv"))  # ticks recorded


def test_paper_and_backtest_agree_roughly(
    tmp_path: Path, rules: MarketRules, limits: RiskLimits, costs: CostModel
) -> None:
    """Same strategy, same data: paper (tick-level fills) should take the same trades on
    the same days as the backtest (bar-level fills). Prices may differ slightly."""
    bars = generate_intraday(days=15, seed=33)
    bt = run_backtest(bars, OpeningRangeBreakout(), rules, limits, costs)
    s = PaperSession(
        OpeningRangeBreakout(),
        rules,
        limits,
        costs,
        tmp_path / "run",
        tick_dir=None,
        kill_file=tmp_path / "KILL",
    )
    s.run(bars_to_ticks(bars))
    days_bt = sorted({t.entry_ts.date() for t in bt.trades})
    days_pp = sorted({t.entry_ts.date() for t in s.portfolio.trades})
    assert days_bt == days_pp
    assert [t.direction for t in bt.trades] == [t.direction for t in s.portfolio.trades]


def test_kill_switch_file(tmp_path: Path) -> None:
    f = tmp_path / "KILL"
    assert not is_killed(f)
    set_kill("test", f)
    assert is_killed(f)
    assert clear_kill(f) and not is_killed(f)


def _snap(**kw: object) -> BrokerSnapshot:
    base = dict(
        positions={},
        protected={},
        orders_last_minute=0,
        orders_today=0,
        consecutive_rejects=0,
        broker_mtm=0.0,
        engine_heartbeat_age_s=1.0,
    )
    base.update(kw)
    return BrokerSnapshot(**base)  # type: ignore[arg-type]


def test_watchdog_quiet_when_healthy() -> None:
    acts, why = evaluate(_snap(positions={"X": 65}, protected={"X": True}), WatchdogLimits())
    assert acts == [] and why == []


def test_watchdog_trips_on_each_condition() -> None:
    lim = WatchdogLimits(max_abs_qty={"X": 65})
    cases = [
        _snap(orders_last_minute=99),
        _snap(broker_mtm=-99999.0),
        _snap(positions={"X": 65}, protected={"X": True}, engine_heartbeat_age_s=60),
        _snap(consecutive_rejects=5),
        _snap(positions={"X": 130}, protected={"X": True}),
        _snap(positions={"X": 65}, protected={"X": False}),  # naked position
    ]
    for snap in cases:
        acts, why = evaluate(snap, lim)
        assert WatchdogAction.FLATTEN_ALL in acts and WatchdogAction.SET_KILL in acts, snap
        assert why


def test_parse_request_token() -> None:
    url = "https://127.0.0.1/?action=login&type=login&status=success&request_token=abc123"
    assert parse_request_token(url) == "abc123"
    assert parse_request_token("  abc123 ") == "abc123"


def test_token_freshness_6am_rule() -> None:
    login = datetime(2026, 6, 1, 8, 0, tzinfo=IST)
    assert token_is_fresh(login, datetime(2026, 6, 1, 15, 0, tzinfo=IST))
    assert token_is_fresh(login, datetime(2026, 6, 2, 5, 59, tzinfo=IST))
    assert not token_is_fresh(login, datetime(2026, 6, 2, 6, 1, tzinfo=IST))


def test_future_rollover_skips_contract_near_expiry() -> None:
    from datetime import date

    from kitequant.brokers.kite import pick_future

    rows = [
        {"name": "NIFTY", "instrument_type": "FUT", "expiry": date(2026, 11, 23), "id": "nov"},
        {"name": "NIFTY", "instrument_type": "FUT", "expiry": date(2026, 12, 29), "id": "dec"},
        {"name": "NIFTY", "instrument_type": "FUT", "expiry": date(2027, 1, 26), "id": "jan"},
        {"name": "BANKNIFTY", "instrument_type": "FUT", "expiry": date(2026, 11, 23), "id": "x"},
    ]
    assert pick_future(rows, "NIFTY", date(2026, 11, 10))["id"] == "nov"
    assert pick_future(rows, "NIFTY", date(2026, 11, 22))["id"] == "dec"  # 1 day left -> roll
    assert pick_future(rows, "NIFTY", date(2026, 11, 23))["id"] == "dec"
