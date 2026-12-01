"""How often does the scalper's signal cross its own threshold, and how often would the Rs 200
expected-profit rule pass? (26 Nov 2026, user question.)

Replays every recorded tick day with the live scalper settings (KQ_SCALP=1) and counts:
  * seconds where |signal| >= threshold
  * bursts: crossings separated by >= 90 s (one burst = one trade opportunity)
  * at each entry check: expected net Rs on the chosen strike, and whether it is >= Rs 200
  * trades taken and their net P&L
Run:  uv run --no-sync python research/scalp_signal_counts.py [DAY ...]
"""

# REUSE-CHECKED: seconds_above|bursts|signal count|threshold cross across repo -> none; replay
# plumbing reuses stream.replay.tick_engine + stream.engine.run, this only adds counters.

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

os.environ["KQ_SCALP"] = "1"

from kitequant.costs import CostModel  # noqa: E402
from kitequant.stream.engine import EngineConfig, run  # noqa: E402
from kitequant.stream.replay import tick_engine  # noqa: E402
from kitequant.stream.scalp import ScalpBrain  # noqa: E402


def study(day: date) -> dict:
    cfg = EngineConfig(mode="tick", status_every_s=None, decisions_log=False)
    eng, src = tick_engine(day, CostModel(), cfg)
    assert eng.scalp is not None
    above: list[float] = []
    checks: list[float] = []
    span = [None, None]

    orig_want = ScalpBrain.want_entry
    orig_exp = ScalpBrain.expected_profit_rs

    def want(self: ScalpBrain, ts: float, secs_left: float) -> int:
        d = orig_want(self, ts, secs_left)
        if span[0] is None:
            span[0] = ts
        span[1] = ts
        if self.thr < 1e9 and abs(self.score) >= self.thr:
            above.append(ts)
        return d

    def exp(self: ScalpBrain, *a, **k) -> float:
        v = orig_exp(self, *a, **k)
        checks.append(v)
        return v

    ScalpBrain.want_entry = want  # type: ignore[method-assign]
    ScalpBrain.expected_profit_rs = exp  # type: ignore[method-assign]
    try:
        run(eng, src)
    finally:
        ScalpBrain.want_entry = orig_want  # type: ignore[method-assign]
        ScalpBrain.expected_profit_rs = orig_exp  # type: ignore[method-assign]

    bursts, last = 0, -1e18
    for t in above:
        if t - last >= 90:
            bursts += 1
        last = t
    hours = ((span[1] or 0) - (span[0] or 0)) / 3600
    tr = eng.all_trades
    return {
        "day": str(day),
        "hours_watched": round(hours, 2),
        "seconds_above": len(above),
        "bursts": bursts,
        "bursts_per_6h": round(bursts / hours * 6, 1) if hours > 0 else None,
        "entry_checks": len(checks),
        "pass_200": sum(v >= 200 for v in checks),
        "best_expected_rs": round(max(checks)) if checks else None,
        "median_expected_rs": round(sorted(checks)[len(checks) // 2]) if checks else None,
        "trades": len(tr),
        "net_rs": round(sum(t["net"] for t in tr)),
    }


def main() -> None:
    days = sys.argv[1:] or sorted(p.name for p in Path("data/raw").iterdir() if p.is_dir())
    for d in days:
        print(study(date.fromisoformat(d)), flush=True)


if __name__ == "__main__":
    main()
