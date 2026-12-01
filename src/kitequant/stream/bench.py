"""Latency bench: book + features per second on a recorded day (parsing excluded)."""
# REUSE-CHECKED: bench|latency across repo -> kitequant/bench.py benchmarks bar strategies, not
# the per-second stream pipeline.

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import numpy as np

from kitequant.stream.book import SecondBook, Universe
from kitequant.stream.features import FeatureEngine
from kitequant.stream.ticks import ReplaySource, batch_end


def run_bench(
    day: date | str,
    root: Path = Path("data") / "raw",
    *,
    max_seconds: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, float]:
    """Replay `day`, time on_ticks + roll + update per second. Returns ms stats and counts."""
    src = ReplaySource(day, root, start=start, end=end)
    batches = []
    for b in src:
        batches.append(b)
        if max_seconds is not None and len(batches) >= max_seconds:
            break
    uni = Universe.from_instruments(src.instruments)
    book = SecondBook(uni)
    fe = FeatureEngine(uni)
    lat = np.empty(len(batches))
    for i, b in enumerate(batches):
        t0 = time.perf_counter()
        book.on_ticks(b)
        ts = batch_end(b)
        book.roll(ts)
        fe.update(book, ts)
        lat[i] = (time.perf_counter() - t0) * 1e3
    if not len(lat):
        return {
            "seconds": 0.0,
            "ticks": 0.0,
            "p50_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
            "mean_ms": 0.0,
        }
    return {
        "seconds": float(len(lat)),
        "ticks": float(sum(len(b) for b in batches)),
        "p50_ms": float(np.percentile(lat, 50)),
        "p99_ms": float(np.percentile(lat, 99)),
        "max_ms": float(lat.max()),
        "mean_ms": float(lat.mean()),
    }
