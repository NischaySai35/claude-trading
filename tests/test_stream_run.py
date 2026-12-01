"""Streaming brain RUN layer: risk worst case vs room, no look-ahead, determinism, honest random
fills, restart restore (docs/23 acceptance gates)."""
# REUSE-CHECKED: test_stream|risk cap|look-ahead|determinism across repo -> test_stream_core.py /
# test_stream_learn.py cover CORE and LEARN; test_risk.py covers the bar engine's RiskManager.

from __future__ import annotations

import copy
import math
from datetime import date, datetime, time
from pathlib import Path

import numpy as np
import pytest

from kitequant.core.timeutil import IST
from kitequant.daily_research import todays_costs
from kitequant.stream.book import Universe
from kitequant.stream.engine import Engine, EngineConfig, run
from kitequant.stream.policy import PolicyConfig
from kitequant.stream.replay import metrics, trades_hash
from kitequant.stream.risk import LOT, RiskConfig, RiskState
from kitequant.stream.rules import RuleConfig
from kitequant.stream.ticks import INDEX_TOKENS, Tick

DAY = date(2026, 11, 24)
COSTS = todays_costs()


def _epoch(d: date, h: int, m: int, s: int = 0) -> float:
    return datetime.combine(d, time(h, m, s), tzinfo=IST).timestamp()


def _uni() -> Universe:
    return Universe.from_instruments(
        {
            INDEX_TOKENS["NIFTY 50"]: {"sym": "NIFTY 50", "kind": "index"},
            INDEX_TOKENS["INDIA VIX"]: {"sym": "INDIA VIX", "kind": "index"},
        }
    )


def _minute_batches(
    days: list[date], sigma_pts: float = 9.0, seed: int = 3, vix: float = 15.0
) -> list[list[Tick]]:
    """Synthetic 1-minute random-walk NIFTY (+ flat VIX), one tick per minute at HH:MM:59."""
    rng = np.random.default_rng(seed)
    px = 25000.0
    out = []
    for d in days:
        for k in range(375):
            t0 = _epoch(d, 9, 15) + 60 * k
            px += rng.normal(0, sigma_pts)
            out.append(
                [
                    Tick(INDEX_TOKENS["NIFTY 50"], t0 + 59, px, vol=None),
                    Tick(INDEX_TOKENS["INDIA VIX"], t0 + 59, vix),
                ]
            )
    return out


def _minute_engine(
    random_p: float = 0.0,
    seed: int = 7,
    out_dir: Path | None = None,
    pol: PolicyConfig | None = None,
    risk: RiskConfig | None = None,
) -> Engine:
    cfg = EngineConfig(
        mode="minute",
        status_every_s=None,
        decisions_log=False,
        seed=seed,
        random_p=random_p,
        policy=pol or PolicyConfig(),
        risk=risk or RiskConfig(),
        rules=RuleConfig(pro_gate=False),
    )
    return Engine(_uni(), COSTS, cfg, out_dir=out_dir)


DAYS = [
    date(2026, 11, 2),
    date(2026, 11, 3),
    date(2026, 11, 4),
    date(2026, 11, 5),
    date(2026, 11, 6),
]


# ------------------------------------------------------------------ risk
def test_risk_never_allows_worst_case_above_room() -> None:
    rng = np.random.default_rng(0)
    for _ in range(3000):
        r = RiskState(RiskConfig(capital=20_000))
        r.day_net = float(rng.uniform(-499, 1500))
        r.peak = max(r.day_net, float(rng.uniform(0, 1600)))
        prem, stop, ch = rng.uniform(1, 400), rng.uniform(0.5, 60), rng.uniform(40, 90)
        s = r.size_buy(prem, stop, ch, int(rng.integers(1, 5)))
        if s.ok:
            assert s.worst_case_rs <= r.room() + 1e-6
            assert r.worst_case_buy(prem, stop, ch, s.lots) <= r.room() + 1e-6
        ms = r.max_stop_pts(prem, ch)
        if ms > 0:
            assert r.worst_case_buy(prem, ms, ch, 1) <= r.room() + 1e-6
        w, cr = 50.0, float(rng.uniform(1, 40))
        s2 = r.size_spread(w, cr, 2 * ch, 1)
        if s2.ok:
            assert (w - cr) * LOT + 2 * ch <= r.room() + 1e-6


def test_risk_floor_lock_and_halt() -> None:
    r = RiskState(RiskConfig(capital=20_000))
    assert r.floor() == -500 and r.room() == 500
    r.open_positions = 1
    r.on_close(1.0, 1200)  # aim (5% = 1000) reached -> lock max(4% = 800, 60% x 1200 = 720)
    assert r.floor() == 800 and r.room() == pytest.approx(400)
    r.open_positions = 1
    r.on_close(2.0, -400)
    assert r.halted and "profit lock" in r.halt_why
    r2 = RiskState(RiskConfig(capital=20_000))
    r2.open_positions = 1
    r2.on_close(1.0, -500)
    assert r2.halted and r2.can_enter(1e9).startswith("halted")


def test_engine_trades_respect_the_cap() -> None:
    eng = run(_minute_engine(random_p=0.05), _minute_batches(DAYS))
    assert eng.all_trades, "random policy should trade on the synthetic days"
    by_day: dict[str, float] = {}
    peak: dict[str, float] = {}
    for t in eng.all_trades:
        net0, pk = by_day.get(t["day"], 0.0), peak.get(t["day"], 0.0)
        floor = max(800.0, 0.6 * pk) if pk >= 1000 else -500.0
        assert net0 > floor, "no entry once the day floor is reached (halt)"
        assert t["worst_case_rs"] <= net0 - floor + 1e-6, "ex-ante worst case <= room"
        by_day[t["day"]] = net0 + t["net"]
        peak[t["day"]] = max(pk, by_day[t["day"]])


# ------------------------------------------------------------------ causality
def test_no_look_ahead_mutating_future_ticks() -> None:
    batches = _minute_batches(DAYS[:3], seed=5)
    cut = len(batches) * 2 // 3
    e1 = _minute_engine(random_p=0.03)
    e1.keep_trace = True
    run(e1, batches)
    mutated = copy.deepcopy(batches)
    for b in mutated[cut:]:
        for t in b:
            t.ltp *= 1.03  # the future changes ...
    e2 = _minute_engine(random_p=0.03)
    e2.keep_trace = True
    run(e2, mutated)
    t_cut = batches[cut][0].ts
    d1 = [d for d in e1.decisions if d["t"] < t_cut]
    d2 = [d for d in e2.decisions if d["t"] < t_cut]
    assert d1 == d2  # ... but no decision before it does
    tr1 = [t for t in e1.all_trades if datetime.fromisoformat(t["exit_time"]).timestamp() < t_cut]
    tr2 = [t for t in e2.all_trades if datetime.fromisoformat(t["exit_time"]).timestamp() < t_cut]
    assert tr1 == tr2


def test_tick_fill_uses_next_second_book() -> None:
    """An order decided at second t fills against the book of t + 1 (latency 300-500 ms)."""
    from kitequant.core.types import Side
    from kitequant.stream.book import SecondBook
    from kitequant.stream.fills import Contract, FillSim, Quotes

    exp = _epoch(DAY, 15, 30)
    uni = Universe.from_instruments(
        {
            INDEX_TOKENS["NIFTY 50"]: {"sym": "NIFTY 50", "kind": "index"},
            99: {"sym": "X", "kind": "opt", "expiry": str(DAY), "strike": 25000, "type": "CE"},
        }
    )
    book = SecondBook(uni)
    q = Quotes(book, model=False)
    fs = FillSim(COSTS, q)
    lv = lambda p: np.array([[p, 650.0]] + [[p, 650.0]] * 4)  # noqa: E731
    t0 = _epoch(DAY, 10, 0)
    b1 = [Tick(99, t0 + 0.2, 100, bids=lv(99.5), asks=lv(100.0))]
    book.on_ticks(b1)
    q.on_ticks(b1)
    book.roll(t0 + 1)
    b2 = [Tick(99, t0 + 1.3, 105, bids=lv(104.5), asks=lv(105.0))]
    book.on_ticks(b2)
    q.on_ticks(b2)
    book.roll(t0 + 2)
    c = Contract(25000, True, exp, uni.slot[99], "X")
    f = fs.execute(c, Side.BUY, 65, t0 + 2, DAY, fs.latency_ms())
    assert f.ok and f.price == 105.0 and 300 <= f.latency_ms <= 500


# ------------------------------------------------------------------ determinism / honesty
def test_replay_determinism_same_hash_twice() -> None:
    b = _minute_batches(DAYS[:3], seed=9)
    h1 = trades_hash(run(_minute_engine(random_p=0.04), copy.deepcopy(b)).all_trades)
    h2 = trades_hash(run(_minute_engine(random_p=0.04), copy.deepcopy(b)).all_trades)
    assert h1 == h2


def test_random_policy_loses_about_spread_plus_costs() -> None:
    days = [date(2026, 10, d) for d in (5, 6, 7, 8, 9, 12, 13, 14, 15, 16, 19, 20, 21, 22, 23)]
    # random walk whose vol matches the pricing IV (0.85 x VIX) so options are fairly priced
    sigma_min = 25000 * 0.85 * 0.15 / math.sqrt(252 * 375)
    batches = _minute_batches(days, sigma_pts=sigma_min, seed=21)
    pol = PolicyConfig(otm_steps=(0,), min_stop_k=0.0)
    # a large account so the day cap never binds: this test is about fill honesty only
    risk = RiskConfig(capital=1e6, cooldown_loss_s=0, cooldown_any_s=60, max_trades=999)
    eng = run(_minute_engine(random_p=0.03, pol=pol, risk=risk), batches)
    m = metrics(eng.all_trades)
    assert m["trades"] >= 25
    cost = np.mean([t["charges"] + 0.5 * t["qty"] for t in eng.all_trades])  # charges + spread
    per = m["per_trade"]
    assert per < 0
    assert -2.5 * cost < per < -0.3 * cost, (per, cost)


# ------------------------------------------------------------------ restart
def test_restart_restores_trades(tmp_path: Path) -> None:
    eng = run(_minute_engine(random_p=0.05, out_dir=tmp_path), _minute_batches(DAYS[:1], seed=4))
    assert eng.all_trades
    day = date.fromisoformat(eng.all_trades[-1]["day"])
    eng2 = _minute_engine(out_dir=tmp_path)
    n = eng2.restore(day)
    assert n == len([t for t in eng.all_trades if t["day"] == str(day)])
    assert eng2.risk.day_net == pytest.approx(
        sum(t["net"] for t in eng.all_trades if t["day"] == str(day))
    )
    assert eng2.risk.n_trades == n
    # a torn last line (crash mid-write) is tolerated
    f = tmp_path / f"trades-{day}.jsonl"
    f.write_text(f.read_text() + '{"day": "broken', "utf-8")
    assert _minute_engine(out_dir=tmp_path).restore(day) == n


def test_scalp_expected_profit_gate() -> None:
    from kitequant.stream.scalp import ScalpBrain

    sb = ScalpBrain()
    # 10 index points up at 300 s, delta 0.5, 65 qty, Rs 55 charges -> 325 - 55 = 270
    assert abs(sb.expected_profit_rs(1, {120: 4.0, 300: 10.0}, 0.5, 65, 55.0) - 270.0) < 1e-9
    # same forecast for a PUT: no horizon agrees -> only charges remain
    assert sb.expected_profit_rs(-1, {120: 4.0, 300: 10.0}, 0.5, 65, 55.0) == -55.0
    # a forecast worth less than Rs 200 net must not pass the user's rule
    assert sb.expected_profit_rs(1, {120: 3.0, 300: 2.0}, 0.5, 65, 55.0) < sb.cfg.min_exp_profit_rs


def test_scalp_records_clues() -> None:
    from kitequant.stream.scalp import CLUES, ScalpBrain

    class FV:
        def get(self, name: str) -> float:
            return 1.0

    sb = ScalpBrain()
    sb.update(FV(), 0, 1)
    assert [c["clue"] for c in sb.last_clues] == [n for n, _ in CLUES]


def test_scalp_realistic_upside() -> None:
    from kitequant.stream.scalp import ScalpBrain

    sb = ScalpBrain()
    # 1.5 x 0.5 delta x 24 ATR x sqrt(2) = 25.46 pts x 65 = 1654.8 - 55
    up = sb.upside_rs(0.5, 24.0, 65, 55.0)
    assert abs(up - (1.5 * 0.5 * 24.0 * 2 ** 0.5 * 65 - 55.0)) < 1e-6
    # very calm market, far strike: below the Rs 200 bar
    assert sb.upside_rs(0.15, 4.0, 65, 55.0) < sb.cfg.min_exp_profit_rs


def test_money_stop_fits_room() -> None:
    from kitequant.stream.risk import RiskConfig, RiskState

    r = RiskState(RiskConfig(capital=20_000.0))
    room = r.room()
    natural = 14.0  # a natural stop whose worst case is above the room
    assert r.worst_case_buy(150.0, natural, 55.0, 1, 3.0) > room
    lo, hi = 0.0, natural
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if r.worst_case_buy(150.0, mid, 55.0, 1, 3.0) <= 0.95 * room else (lo, mid)
    assert 0 < lo < natural
    assert r.worst_case_buy(150.0, lo, 55.0, 1, 3.0) <= room
