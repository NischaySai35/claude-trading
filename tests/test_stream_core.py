"""Streaming brain CORE: tick reader, book, EWMA bank, causal features, vectorised IV, latency."""
# REUSE-CHECKED: test_stream|replay|ewma tests across repo -> test_stream_learn.py covers LEARN
# modules only; this covers the CORE modules (ticks, book, features, vecpricing, bench).

from __future__ import annotations

import copy
import gzip
import itertools
import json
import math
import zlib
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from kitequant.core.timeutil import IST
from kitequant.options.pricing import implied_vol as scalar_iv
from kitequant.stream.bench import run_bench
from kitequant.stream.book import SecondBook, Universe
from kitequant.stream.features import (
    HALF_LIVES,
    EwmaBank,
    FeatureEngine,
    ewma_batch,
    feature_names,
    run_features,
)
from kitequant.stream.ticks import (
    MinuteReplaySource,
    ReplaySource,
    Tick,
    TickParser,
    batch_by_second,
    iter_gz_lines,
)
from kitequant.stream.vecpricing import black76_price, implied_vol

DAY = date(2026, 11, 25)
RAW = Path("data") / "raw"
HAVE_DAY = (RAW / f"{DAY:%Y-%m-%d}").exists()
needs_day = pytest.mark.skipif(not HAVE_DAY, reason="no recorded ticks for 2026-11-25")


def _lines(n: int, start: int = 0) -> list[bytes]:
    return [
        json.dumps(
            {"k": 256265, "t": f"2026-11-25T11:22:{(i % 60):02d}+05:30", "p": 100 + i}
        ).encode()
        for i in range(start, start + n)
    ]


# ------------------------------------------------------------------ gz reader


def test_gz_multi_member_and_truncation(tmp_path: Path) -> None:
    a, b = _lines(300), _lines(300, 300)
    blob = gzip.compress(b"\r\n".join(a) + b"\r\n") + gzip.compress(b"\n".join(b) + b"\n")
    full = tmp_path / "full.jsonl.gz"
    full.write_bytes(blob)
    parser = TickParser()
    got = [parser.parse(x) for x in iter_gz_lines(full)]
    assert [t.ltp for t in got if t] == [100 + i for i in range(600)]
    # cut anywhere: never raises, always yields an exact prefix of the good lines
    for cut in (10, 100, len(blob) // 3, len(blob) // 2, len(blob) - 30, len(blob) - 1):
        p = tmp_path / f"cut{cut}.jsonl.gz"
        p.write_bytes(blob[:cut])
        prices = [t.ltp for t in (parser.parse(x) for x in iter_gz_lines(p)) if t]
        assert prices == [100 + i for i in range(len(prices))]


def test_gz_missing_end_marker_sync_flushed(tmp_path: Path) -> None:
    """Like the live recorder: sync-flushed deflate stream with no trailer yet."""
    co = zlib.compressobj(6, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    data = co.compress(b"\n".join(_lines(50)) + b"\n") + co.flush(zlib.Z_SYNC_FLUSH)
    data += co.compress(b"\n".join(_lines(7, 50))[:-5])  # half a line, unflushed
    data += co.flush(zlib.Z_SYNC_FLUSH)
    p = tmp_path / "live.jsonl.gz"
    p.write_bytes(data)
    ticks = [t for t in (TickParser().parse(x) for x in iter_gz_lines(p)) if t]
    assert [t.ltp for t in ticks] == [100 + i for i in range(56)]


def test_parser_depth_and_receive_time() -> None:
    line = (
        '{"k":12237826,"t":"2026-11-25T11:22:15+05:30","p":677.7,"v":1339325,"oi":263900,'
        '"bq":66170,"sq":31915,"atp":495.42,"lq":130,"o":[600,700,500,650],'
        '"d":[[[677.6,260,1],[677.5,65,1]],[[679.4,325,2]]],"r":1764049935.25}'
    )
    t = TickParser().parse(line)
    assert t is not None and t.ts == 1764049935.25 and t.oi == 263900
    assert t.bids is not None and t.bids.shape == (5, 2) and t.bids[1, 0] == 677.5
    assert t.asks is not None and t.asks[0, 1] == 325 and t.asks[1, 0] == 0
    t2 = TickParser().parse('{"k":256265,"t":"2026-11-25T11:22:16+05:30","p":25918.4}')
    want = datetime(2026, 11, 25, 11, 22, 16, tzinfo=IST).timestamp()
    assert t2 is not None and t2.bids is None and t2.ts == want
    assert TickParser().parse(b'{"k":1,"t":"2026-11-25T11:2') is None


def test_batch_by_second_never_goes_back() -> None:
    ts = [10.1, 10.9, 11.0, 10.5, 12.2, 12.3, 15.0]
    batches = list(batch_by_second(Tick(1, x, 1.0) for x in ts))
    assert [len(b) for b in batches] == [2, 2, 2, 1]
    assert batches[1][1].ts == 11.0  # clamped into the open second


# ------------------------------------------------------------------ EWMA


def test_ewma_incremental_matches_batch_reference() -> None:
    rng = np.random.default_rng(7)
    n = 5000
    xs = rng.normal(size=n)
    dts = rng.choice([1.0, 1.0, 1.0, 2.0, 0.5, 60.0], size=n)
    bank = EwmaBank(1, tuple(float(h) for h in HALF_LIVES))
    for x, dt in zip(xs, dts, strict=True):
        bank.update(np.array([x]), float(dt))
    for j, h in enumerate(HALF_LIVES):
        ref = ewma_batch(xs, dts, h)
        assert abs(bank.m[0, j] - ref) <= 1e-6 * max(1.0, abs(ref)), h


def test_ewma_mask_holds_and_level_init() -> None:
    bank = EwmaBank(2, (10.0,), init_first=np.array([False, True]))
    bank.update(np.array([1.0, 5.0]), 1.0, np.array([True, False]))
    assert bank.m[1, 0] == 0.0 and not bank.seen[1]
    bank.update(np.array([1.0, 5.0]), 1.0)
    assert bank.m[1, 0] == 5.0  # level starts at first valid value


# ------------------------------------------------------------------ IV


def test_vectorised_iv_matches_scalar() -> None:
    rng = np.random.default_rng(3)
    n = 600
    f = np.full(n, 25000.0)
    k = rng.uniform(22500, 27500, n)
    t = rng.uniform(1 / 365, 0.25, n)
    vol = rng.uniform(0.06, 0.6, n)
    call = rng.random(n) < 0.5
    r = 0.065
    px = black76_price(f, k, t, vol, r, call)
    intrinsic = np.exp(-r * t) * np.where(call, np.maximum(f - k, 0), np.maximum(k - f, 0))
    keep = px - intrinsic > 0.5  # scalar bisection itself is ill-posed on pure intrinsic
    iv = implied_vol(px, f, k, t, r, call)
    for i in np.flatnonzero(keep):
        ref = scalar_iv(float(px[i]), 25000.0, float(k[i]), float(t[i]), r, bool(call[i]))
        assert ref is not None
        assert abs(iv[i] - ref) < 1e-4, (i, iv[i], ref)
    bad = implied_vol(np.array([-1.0, 1.0]), 25000.0, 25000.0, np.array([0.1, 0.0]), r, True)
    assert np.isnan(bad).all()


# ------------------------------------------------------------------ book


def _mini_universe() -> Universe:
    return Universe.from_instruments(
        {
            "256265": {"sym": "NIFTY 50", "kind": "index"},
            "264969": {"sym": "INDIA VIX", "kind": "index"},
            "5": {"sym": "NIFTY26DECFUT", "kind": "fut", "expiry": "2026-12-29"},
            "7": {
                "sym": "X",
                "kind": "opt",
                "expiry": "2026-12-01",
                "strike": 25000.0,
                "type": "CE",
            },
            "9": {"sym": "RELIANCE", "kind": "stock"},
        }
    )


def test_universe_and_book_l1_ofi() -> None:
    uni = _mini_universe()
    assert [uni.kind[uni.slot[t]] for t in (256265, 5, 7, 9, 264969)] == [0, 1, 2, 3, 4]
    assert uni.is_call[uni.slot[7]] and uni.strike[uni.slot[7]] == 25000.0
    book = SecondBook(uni)
    lv = np.zeros((5, 2))

    def depth(b: float, bq: float, a: float, aq: float) -> tuple[np.ndarray, np.ndarray]:
        bids, asks = lv.copy(), lv.copy()
        bids[0] = (b, bq)
        asks[0] = (a, aq)
        return bids, asks

    b1, a1 = depth(100.0, 10, 101.0, 20)
    b2, a2 = depth(100.0, 15, 101.0, 20)  # bid queue +5 -> OFI +5
    book.on_ticks(
        [
            Tick(5, 1e9, 100.5, vol=0, bids=b1, asks=a1),
            Tick(5, 1e9 + 0.5, 101.0, vol=10, bids=b2, asks=a2),
        ]
    )
    book.roll(1e9 + 1)
    s = uni.slot[5]
    assert book.bar_ofi[s] == 5.0
    assert book.bar_sflow[s] == 10.0  # bought at 101 > prior mid 100.5
    assert book.mid[s] == 100.5 and book.spread[s] == 1.0
    assert book.stale(1e9 + 3)[s] == pytest.approx(2.5)
    assert math.isinf(book.stale()[uni.slot[9]])
    book.roll(1e9 + 2)
    assert book.bar_ofi[s] == 0.0 and book.sec_ago(1)[s] == 101.0


# ------------------------------------------------------------------ recorded day


@pytest.fixture(scope="module")
def day_batches() -> tuple[Universe, list[list[Tick]]]:
    src = ReplaySource(DAY, RAW)
    return Universe.from_instruments(src.instruments), list(itertools.islice(src, 900))


@needs_day
def test_no_look_ahead(day_batches: tuple[Universe, list[list[Tick]]]) -> None:
    uni, batches = day_batches
    cut = 500
    base = [fv.x.copy() for fv in run_features(batches, uni)]
    mutated = copy.deepcopy(batches)
    rng = np.random.default_rng(1)
    for b in mutated[cut:]:
        for t in b:
            t.ltp *= 1.0 + rng.normal(0, 0.01)
            if t.vol is not None:
                t.vol += 1e5
            if t.oi is not None:
                t.oi *= 2
            if t.bids is not None:
                t.bids[:, 1] = t.bids[::-1, 1] * 3
    alt = [fv.x.copy() for fv in run_features(mutated, uni)]
    for i in range(cut):
        assert np.array_equal(base[i], alt[i]), i
    assert any(not np.array_equal(base[i], alt[i]) for i in range(cut, len(base)))


@needs_day
def test_replay_end_to_end_day() -> None:
    src = ReplaySource(DAY, RAW)
    uni = Universe.from_instruments(src.instruments)
    assert uni.nifty >= 0 and uni.bank >= 0 and uni.vix >= 0 and len(uni.slots_of("opt")) > 50
    fvs = list(run_features(src, uni))
    assert len(fvs) > 1500
    names = feature_names()
    assert fvs[0].names == names and len(names) == len(set(names))
    x = np.stack([f.x for f in fvs])
    assert x.dtype == np.float32 and np.isfinite(x).all()
    ts = np.array([f.ts for f in fvs])
    assert (np.diff(ts) > 0).all()
    iv = x[:, names.index("atm_iv_lvl")]
    assert ((iv > 5) & (iv < 60)).mean() > 0.9
    assert x[:, names.index("stale_idx")].mean() < 0.05
    # determinism (the live file may have grown in between: compare the common prefix)
    again = np.stack([f.x for f in run_features(ReplaySource(DAY, RAW), uni)])
    m = min(len(x), len(again)) - 5
    assert np.array_equal(x[:m], again[:m])


@needs_day
def test_bench_p99_under_10ms() -> None:
    res = run_bench(DAY, RAW)
    assert res["seconds"] > 1000
    assert res["p99_ms"] < 10.0, res


# ------------------------------------------------------------------ minute lake


@pytest.mark.skipif(
    not (Path("data") / "lake" / "kite" / "minute" / "NIFTY_50.parquet").exists(),
    reason="no minute lake",
)
def test_minute_replay_flows_through_engine() -> None:
    src = MinuteReplaySource(date(2024, 3, 4), date(2024, 3, 5))
    uni = Universe.from_instruments(src.instruments)
    fe = FeatureEngine(uni)
    book = SecondBook(uni)
    n = 0
    last_ts = -1.0
    fv = None
    for b in src:
        assert all(t.bids is None for t in b)
        ts = b[0].ts + 1
        assert ts > last_ts and int(ts) % 60 == 0
        last_ts = ts
        book.on_ticks(b)
        book.roll(ts)
        fv = fe.update(book, ts)
        n += 1
    assert fv is not None
    assert 700 <= n <= 760  # two sessions of ~375 minutes
    assert fv.get("stale_idx") == 0.0 and fv.get("or_ready") == 1.0
    assert fv.get("rv_h900") > 0
