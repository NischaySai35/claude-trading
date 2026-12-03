"""Experiment (2 Dec 2026, plan B): COST GATE x stop width.

Live 2 Dec: 3 seconds-brain trades, direction right 2 of 3, net -294; 5 of the last 7 losers had a
~0 predicted move and lost exactly spread + charges. ScalpConfig.min_edge_cost_mult requires the
models' predicted move x |delta| x qty >= mult x (bid-ask x qty + charges). Crossed with
min_stop_sigmas 0.5 (live default) and 1.0 (best in the 2 Dec skip-not-squeeze re-test).

--- original header kept for the shared plumbing ---
Experiment (30 Nov 2026, from the 27 Nov post-mortems): SKIP instead of SQUEEZE.

27 Nov trades 2 and 3 lost to money stops (3.2 and 1.5 option pts) that sat inside plain quote
noise. Hypothesis: a money stop tighter than ~1 sigma(30 s) of the option should mean skip, not a
squeezed stop. That is ScalpConfig.min_stop_sigmas (default 0.5). This varies it, crossed with
time_when_winning in {1.0 (default), 0.0 (let winners run, 26 Nov test)}, on every recorded day.
Run:  uv run --no-sync python research/scalp_skip_not_squeeze.py [DAY ...]
"""

# REUSE-CHECKED: copy of research/scalp_skip_not_squeeze.py plumbing; varies min_edge_cost_mult.

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import date
from itertools import product
from pathlib import Path

os.environ["KQ_SCALP"] = "1"

from kitequant.costs import CostModel  # noqa: E402
from kitequant.stream.engine import EngineConfig, run  # noqa: E402
from kitequant.stream.replay import tick_engine  # noqa: E402
from kitequant.stream.scalp import ScalpConfig  # noqa: E402

MIN_STOP = (0.5, 1.0)
TIME_WIN = (0.0, 0.5, 1.0, 2.0)  # here: min_edge_cost_mult values


def one(day: date, ms: float, tw: float) -> list[dict]:
    sc = replace(ScalpConfig(), min_stop_sigmas=ms, min_edge_cost_mult=tw)
    cfg = EngineConfig(mode="tick", status_every_s=None, decisions_log=False, scalp_cfg=sc)
    eng, src = tick_engine(day, CostModel(), cfg)
    run(eng, src)
    return list(eng.all_trades)


def main() -> None:
    days = sys.argv[1:] or sorted(p.name for p in Path("data/raw").iterdir() if p.is_dir())
    variants = list(product(MIN_STOP, TIME_WIN))
    total: dict[tuple[float, float], list[dict]] = {v: [] for v in variants}
    per_day: dict[tuple[float, float], list[float]] = {v: [] for v in variants}
    for d in days:
        for ms, tw in variants:
            tr = one(date.fromisoformat(d), ms, tw)
            total[(ms, tw)] += tr
            net = sum(t["net"] for t in tr)
            per_day[(ms, tw)].append(net)
            print(f"{d} min_stop={ms} cost_gate={tw}: {len(tr)} trades, net Rs {net:,.0f}",
                  flush=True)
            for t in tr:
                print(f"    {t['entry_time'][11:19]} {t['symbol']} {t['entry']} -> {t['exit']} "
                      f"{t['hold_s']:.0f}s {t['reason']} net {t['net']:+.0f}", flush=True)
    print("\nTOTAL over", ", ".join(days))
    for v, tr in total.items():
        w = [t["net"] for t in tr if t["net"] > 0]
        lo = [t["net"] for t in tr if t["net"] <= 0]
        pos = sum(1 for x in per_day[v] if x > 0)
        print(f"  min_stop={v[0]} cost_gate={v[1]}: {len(tr)} trades, {len(w)} wins, net Rs "
              f"{sum(t['net'] for t in tr):+,.0f}, avg win {sum(w) / len(w) if w else 0:+.0f}, "
              f"avg loss {sum(lo) / len(lo) if lo else 0:+.0f}, days+ {pos}/{len(per_day[v])}")


if __name__ == "__main__":
    main()
