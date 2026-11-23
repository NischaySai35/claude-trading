# REUSE-CHECKED: test_smartopt across repo -> none (reuses the quote feeder idea of test_fastopt)
from __future__ import annotations

from datetime import date, time, timedelta
from pathlib import Path

from kitequant.core.timeutil import at
from kitequant.core.types import Bar
from kitequant.daily_research import todays_costs
from kitequant.options.pricing import black76
from kitequant.smartopt import SmartConfig, SmartOptionsTrader

DAY = date(2026, 11, 23)


def sym(k: float, call: bool) -> str:
    return f"NIFTY{int(k)}{'CE' if call else 'PE'}"


def make(tmp: Path, **kw: object) -> SmartOptionsTrader:
    cfg = SmartConfig(
        **{"capital": 10_000, "risk_pct": 0.25, "max_trades": 5, "threshold": 0.40, **kw}
    )  # type: ignore[arg-type]
    return SmartOptionsTrader(cfg, todays_costs(), 65, sym, log_dir=tmp, expiry=DAY)  # type: ignore[arg-type]


def feed(t: SmartOptionsTrader, path: list[float], wick: float = 4.0) -> None:
    for i, px in enumerate(path):
        t0 = at(DAY, time(9, 15)) + timedelta(minutes=i)
        end = t0 + timedelta(minutes=1)
        tt = max((6 * 60 - i) / (365 * 24 * 60), 1e-5)
        for k in range(25000, 26501, 50):
            for call in (True, False):
                p = max(black76(px, k, tt, 0.15, 0.065, call).price, 0.05)
                t.on_option_quote(sym(k, call), p, max(p - 0.3, 0.05), p + 0.3, end)
        t.on_index_tick(px, end)
        prev = path[i - 1] if i else px
        t.on_index_bar(Bar("NIFTY", t0, 1, prev, max(px, prev) + wick, min(px, prev) - wick, px))


def test_steady_trend_trades_call_within_risk_cap(tmp_path: Path) -> None:
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 120)]
    t = make(tmp_path)
    feed(t, path)
    entries = [e for e in t.events if " BUY " in f" {e}"]
    assert entries, t.last_decision
    assert "CE" in entries[0]
    for tr in t.trades:
        assert tr.net >= -(10_000 * 0.25) - 1e-6  # never worse than the risk cap


def test_crash_then_bounce_is_blocked_as_chasing(tmp_path: Path) -> None:
    # today's trade-1 pattern: flat range, then a 270-point drop in ~10 minutes
    path = [25800.0 + (i % 5) for i in range(20)] + [25800 - 27 * i for i in range(1, 11)]
    t = make(tmp_path)
    feed(t, path, wick=10.0)
    # at the bottom of the drop the chase/climax gate must be active
    assert any("chasing" in b or "climax" in b for b in t.last_decision["blocked"])
    # and no entry in the last 4 minutes of the drop (where trade 1 bought the low)
    late = at(DAY, time(9, 15)) + timedelta(minutes=len(path) - 4)
    assert not [e for e in t.events if " BUY " in f" {e}" and e[:8] >= f"{late:%H:%M:%S}"]


def test_index_stop_exits_and_loss_capped(tmp_path: Path) -> None:
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 40)]
    t = make(tmp_path)
    feed(t, path)
    assert t.pos is not None or t.trades
    top = path[-1]
    feed_more = [top - 15 * i for i in range(1, 15)]
    # continue the clock after the existing path
    for j, px in enumerate(feed_more):
        i = len(path) + j
        t0 = at(DAY, time(9, 15)) + timedelta(minutes=i)
        end = t0 + timedelta(minutes=1)
        tt = max((6 * 60 - i) / (365 * 24 * 60), 1e-5)
        for k in range(25000, 26501, 50):
            for call in (True, False):
                p = max(black76(px, k, tt, 0.15, 0.065, call).price, 0.05)
                t.on_option_quote(sym(k, call), p, max(p - 0.3, 0.05), p + 0.3, end)
        t.on_index_tick(px, end)
        t.on_index_bar(Bar("NIFTY", t0, 1, px + 15, px + 18, px - 3, px))
    assert t.trades
    assert all(x.net >= -2500 - 1e-6 for x in t.trades)
    assert t.trades[0].reason in {"STOP", "TRAIL", "HARD_STOP", "STALL", "TARGET", "TIME"}


def test_weights_adapt_but_stay_bounded(tmp_path: Path) -> None:
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 120)]
    t = make(tmp_path)
    feed(t, path)
    w = t.weights()
    assert abs(sum(w.values()) - 1) < 1e-9
    assert w["trend"] > 0.18 * 0.2 / 2.5  # bounded below


def test_profit_lock_keeps_a_winner_positive(tmp_path: Path) -> None:
    up = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 30)]
    peak = up[-1]
    path = up + [peak + 12 * i for i in range(1, 8)] + [peak + 84 - 20 * i for i in range(1, 12)]
    t = make(tmp_path)
    feed(t, path)
    locked = [e for e in t.events if "profit lock on" in e]
    assert locked, t.events
    after = [x for x in t.trades if x.opened <= x.closed]
    assert after and after[0].net > 0, after


def test_restart_restores_cooldown_and_day_lock(tmp_path: Path) -> None:
    from kitequant.fastopt import FastTrade

    t = make(tmp_path)
    t.trades = [
        FastTrade(
            "A",
            "PE",
            25600,
            65,
            90.0,
            127.0,
            "2026-11-23T10:45:00+05:30",
            "2026-11-23T11:04:48+05:30",
            "TARGET",
            60.0,
            2800.0,
        ),
        FastTrade(
            "B",
            "PE",
            25550,
            65,
            82.0,
            58.0,
            "2026-11-23T11:06:00+05:30",
            "2026-11-23T11:08:11+05:30",
            "STOP",
            60.0,
            -1562.0,
        ),
    ]
    now = at(DAY, time(11, 10))
    t.restore_state(now)
    assert t.last_exit is not None and t.last_exit.minute == 8
    assert t.peak_day == 2800.0
    assert t.halted  # 1,238 <= 50% of 2,800


def test_futures_oi_and_breadth_factors(tmp_path: Path) -> None:
    t = make(tmp_path)
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 2 * i for i in range(1, 30)]
    for i, px in enumerate(path):  # futures rising with rising OI = long build-up
        t.on_future_tick(px + 60, 1_000_000 + 4000 * i, 10_000 * (i + 1))
        for _j, s_ in enumerate(
            ["HDFCBANK", "RELIANCE", "ICICIBANK", "INFY", "TCS"] + [f"S{k}" for k in range(25)]
        ):
            t.on_stock_tick(s_, 100 + 0.1 * i, 100.0)
        t0 = at(DAY, time(9, 15)) + timedelta(minutes=i)
        t.on_index_tick(px, t0 + timedelta(minutes=1))
        t.on_index_bar(Bar("NIFTY", t0, 1, px - 1, px + 3, px - 3, px))
    f = t.last_decision["factors"]
    assert f["futoi"] > 0.3, f
    assert f["breadth"] > 0.5, f
    assert f["vwap"] > 0, f


def test_room_check_skips_trade_into_wall(tmp_path: Path) -> None:
    t = make(tmp_path, room_frac=5.0)  # any wall ahead within 5x the aim blocks
    t.chain = {"pcr": 1.0, "call_wall": 25830.0, "put_wall": 25600.0, "max_pain": 25700.0}
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 60)]
    feed(t, path)
    assert any("H6" in e for e in t.events), t.events[-5:]


def test_contrarian_fades_stretch_after_reversal(tmp_path: Path) -> None:
    t = make(tmp_path, contrarian=True, open_guard_until=time(9, 30))
    flat = [25800.0 + (i % 5) for i in range(40)]
    drop = [25800 - 15 * i for i in range(1, 12)]
    bounce = [drop[-1] + 12, drop[-1] + 20, drop[-1] + 26]
    feed(t, flat + drop + bounce, wick=3.0)
    buys = [e for e in t.events if " BUY " in f" {e}"]
    assert buys and "CE" in buys[-1], (t.events[-6:], t.last_decision.get("blocked"))


def test_fii_ratio_parse() -> None:
    from kitequant.context_daily import _fii_ratio

    txt = (
        '"Participant wise Open Interest",,\n'
        "Client Type,Future Index Long,Future Index Short,Future Stock Long\n"
        "FII,30000,70000,1\n"
    )
    assert abs(_fii_ratio(txt) - 0.3) < 1e-9


def test_debit_spread_entry_and_bounded_loss(tmp_path: Path) -> None:
    t = make(tmp_path, vehicle="spread", spread_steps=3)
    path = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 40)]
    path += [path[-1] - 15 * i for i in range(1, 15)]
    feed(t, path)
    buys = [e for e in t.events if " BUY " in f" {e}"]
    assert buys and "/ SELL" in buys[0], t.events[-4:]
    assert t.trades and "/" in t.trades[0].symbol
    for x in t.trades:
        assert x.net >= -2500 - 1e-6
        assert x.entry > 0 and x.exit < 150  # a 150-pt spread is worth at most 150


def test_fii_ratio_handles_thousands_separators() -> None:
    from kitequant.context_daily import _fii_ratio

    txt = 'Client Type,Future Index Long,Future Index Short\nFII,"80,776.00","19,224.00"\n'
    assert abs(_fii_ratio(txt) - 0.80776) < 1e-6
    assert _fii_ratio("Client Type,Future Index Long,Future Index Short\nFII,x,y\n") is None


def test_credit_spread_profits_from_decay_and_caps_loss(tmp_path: Path) -> None:
    t = make(tmp_path, vehicle="credit", spread_steps=2, max_hold_min=330, risk_pct=0.35)
    up = [25750.0 + (i % 3) for i in range(15)] + [25752 + 3 * i for i in range(1, 40)]
    flat = [up[-1] + (i % 4) for i in range(120)]  # trend then drift: decay should pay
    feed(t, up + flat)
    sells = [e for e in t.events if e[9:].startswith("SELL ")]
    assert sells and "PE" in sells[0], t.events[-4:]  # bullish -> sold a put spread
    assert t.trades or t.pos is not None
    for x in t.trades:
        assert x.net >= -(10_000 * 0.35) - 1e-6
    assert any(x.net > 0 for x in t.trades), [(x.reason, x.net) for x in t.trades]


def test_pro_gate_blocks_trades_against_the_bias(tmp_path: Path) -> None:
    from datetime import datetime

    from kitequant.core.timeutil import IST

    t = make(tmp_path)
    t.pro_bias = 1
    now = datetime(2026, 11, 25, 11, 0, tzinfo=IST)
    t.highs.extend([100.0] * 5)
    t.lows.extend([99.0] * 5)
    assert any("Pro-positioning" in w for w in t._blocked(100.0, now, -0.9))
    assert not any("Pro-positioning" in w for w in t._blocked(100.0, now, 0.9))


def test_daily_cap_and_profit_floor_scale_with_capital(tmp_path: Path) -> None:
    t = make(tmp_path, capital=10_000.0, daily_loss_pct=0.025, day_aim_pct=0.05,
             day_floor_pct=0.04, day_lock_frac=0.6)
    assert t._day_floor() == -250.0  # nothing earned yet: the hard loss cap
    t.peak_day = 600.0  # reached the 5% aim: lock max(4% = 400, 60% of 600 = 360)
    assert t._day_floor() == 400.0
    big = make(tmp_path, capital=40_000.0, daily_loss_pct=0.025, day_aim_pct=0.05)
    assert big._day_floor() == -1000.0 and big._lock_from() == 2000.0
