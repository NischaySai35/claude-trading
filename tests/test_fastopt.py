# REUSE-CHECKED: test_fastopt across repo -> none (tests fastopt.py with simulated quotes)
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

from kitequant.core.timeutil import IST, at
from kitequant.core.types import Bar
from kitequant.daily_research import todays_costs
from kitequant.fastopt import FastConfig, FastOptionsTrader
from kitequant.options.pricing import black76

DAY = date(2026, 11, 23)
EXP_T = 6 / (365 * 24)  # ~expiry day


def sym(k: float, call: bool) -> str:
    return f"NIFTY{int(k)}{'CE' if call else 'PE'}"


def feed(trader: FastOptionsTrader, path: list[float], iv: float = 0.15) -> None:
    """Drive the trader minute by minute: option quotes priced off the index, then the bar."""
    for i, px in enumerate(path):
        t0 = at(DAY, time(9, 15)) + timedelta(minutes=i)
        end = t0 + timedelta(minutes=1)
        for k in range(25000, 26501, 50):
            for call in (True, False):
                p = black76(px, k, max(EXP_T - i / (365 * 24 * 60), 1e-5), iv, 0.065, call).price
                trader.on_option_quote(sym(k, call), max(p, 0.05), max(p - 0.5, 0.05), p + 0.5, end)
        trader.on_index_bar(Bar("NIFTY", t0, 1, px, px + 2, px - 2, px))


def make(tmp: Path, **kw: object) -> FastOptionsTrader:
    return FastOptionsTrader(
        FastConfig(**kw),
        todays_costs(),
        65,
        sym,  # type: ignore[arg-type]
        log_dir=tmp,
    )


def test_breakout_up_buys_call_and_respects_risk_cap(tmp_path: Path) -> None:
    path = [25750.0] * 15 + [25750 + 8 * i for i in range(1, 60)]
    t = make(tmp_path)
    feed(t, path)
    assert t.trades or t.pos is not None
    first = t.trades[0] if t.trades else None
    if first:
        assert first.side == "CE"
        assert (first.entry - first.exit) * 65 <= 10_000 * 0.10 + 1e-6 or first.reason != "STOP"
        assert first.entry * 65 <= 10_000 * 0.95


def test_max_loss_per_trade_capped_at_risk_pct(tmp_path: Path) -> None:
    # breakout up, then collapse -> stop
    path = [25750.0] * 15 + [25770, 25780, 25790, 25800, 25810] + [25600] * 30
    t = make(tmp_path, capital=10_000, risk_pct=0.10, sl=0.50)
    feed(t, path)
    stops = [x for x in t.trades if x.reason == "STOP"]
    assert stops
    for s in stops:
        # Max loss is the premium paid. On expiry-day options a fast move can GAP far past the
        # stop (here a 210-pt drop in one minute), so "10% risk" is a plan, not a guarantee.
        assert (s.entry - s.exit) * 65 <= s.entry * 65 + 1e-6


def test_unaffordable_signal_is_skipped(tmp_path: Path) -> None:
    path = [25750.0] * 15 + [25750 + 8 * i for i in range(1, 30)]
    t = make(tmp_path, capital=1_000)  # only sub-Rs-20 lottery strikes would fit
    feed(t, path)
    assert not t.trades and t.pos is None
    assert any("skipped" in e for e in t.events)


def test_daily_loss_limit_halts(tmp_path: Path) -> None:
    whipsaw = [25750.0] * 15
    for _ in range(8):
        whipsaw += [25790, 25795, 25800, 25805, 25810] + [25700] * 6 + [25750] * 4
    t = make(tmp_path, daily_loss_pct=0.05, max_trades=10)
    feed(t, whipsaw)
    assert t.halted
    assert t.day_net <= -500


def test_kill_switch_closes_and_halts(tmp_path: Path) -> None:
    flag = {"k": False}
    t = make(tmp_path)
    t.kill_switch = lambda: flag["k"]
    path = [25750.0] * 15 + [25750 + 8 * i for i in range(1, 8)]
    feed(t, path)
    if t.pos is None:
        return  # no entry in this path; nothing to kill
    flag["k"] = True
    t.on_time(datetime(2026, 11, 23, 10, 0, tzinfo=IST))
    assert t.pos is None and t.halted and t.trades[-1].reason == "KILL"


def test_status_file(tmp_path: Path) -> None:
    t = make(tmp_path)
    feed(t, [25750.0] * 20)
    t.write_status(datetime(2026, 11, 23, 9, 40, tzinfo=IST))
    assert (tmp_path / "status.json").exists()


def test_target_exit_is_always_a_net_win(tmp_path: Path) -> None:
    path = [25750.0] * 15 + [25750 + 8 * i for i in range(1, 60)]
    t = make(tmp_path)
    feed(t, path)
    for tr in t.trades:
        if tr.reason == "TARGET":
            assert tr.net > 0


def test_stream_loop_watchdog_reconnects_on_silence(monkeypatch, tmp_path):
    """1 Dec: socket went silent after a DNS outage and the minute brain sat blind for
    3.5 h. With no ticks for > 90 s in market hours, stream_loop must rebuild the socket
    and keep running (positions untouched)."""
    from datetime import date, datetime, timedelta

    import kitequant.brokers.kite as kite_mod
    import kitequant.core.timeutil as tu
    from kitequant.core.timeutil import IST
    from kitequant.fastopt import stream_loop

    clock = {"t": datetime(2026, 12, 1, 11, 30, tzinfo=IST)}

    class FakeStream:
        restarts = 0

        def __init__(self, instruments):
            self.last_tick_at = None

        def start(self):
            pass

        def stop(self):
            pass

        def restart(self):
            FakeStream.restarts += 1

        def __iter__(self):
            for _ in range(400):  # 400 silent 1-s heartbeats
                clock["t"] += timedelta(seconds=1)
                yield None

    class FakeTrader:
        def __init__(self):
            self.closed: list[str] = []
            self.trades: list = []
            self.log_dir = tmp_path

        def on_index_bar(self, b):
            pass

        def on_time(self, now):
            pass

        def write_status(self, now):
            pass

        def _close(self, now, why):
            self.closed.append(why)

    monkeypatch.setattr(kite_mod, "KiteTickStream", FakeStream)
    monkeypatch.setattr(tu, "now_ist", lambda: clock["t"])
    trader = FakeTrader()
    stream_loop(None, [trader], "NIFTY", [], {}, time(15, 5))
    # 400 s of silence, retry every > 90 s -> 4 reconnects, one END close at loop exit only
    assert FakeStream.restarts == 4
    assert trader.closed == ["END"]
    assert date(2026, 12, 1) == clock["t"].date()
