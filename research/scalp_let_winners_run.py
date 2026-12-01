"""Experiment (26 Nov 2026, user order): let the scalper's winners run.

The fixed seconds brain (money stop + realistic-upside Rs 200 rule) cut winners after ~45-60 s
on time pressure (+Rs 110-160) while money stops cost Rs 180-350. This replays every recorded
tick day with ScalpConfig.time_when_winning in {1.0 (original), 0.5, 0.25, 0.0} and compares.
Run:  uv run --no-sync python research/scalp_let_winners_run.py [DAY ...]
"""

# REUSE-CHECKED: time_when_winning|let winners run across repo -> none; replay plumbing reuses
# stream.replay.tick_engine + stream.engine.run, this only varies one ScalpConfig field.

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

os.environ["KQ_SCALP"] = "1"

from kitequant.costs import CostModel  # noqa: E402
from kitequant.stream.engine import EngineConfig, run  # noqa: E402
from kitequant.stream.replay import tick_engine  # noqa: E402
from kitequant.stream.scalp import ScalpConfig  # noqa: E402

VARIANTS = (1.0, 0.5, 0.25, 0.0)


def one(day: date, tw: float) -> list[dict]:
    cfg = EngineConfig(mode="tick", status_every_s=None, decisions_log=False,
                       scalp_cfg=replace(ScalpConfig(), time_when_winning=tw))
    eng, src = tick_engine(day, CostModel(), cfg)
    run(eng, src)
    return list(eng.all_trades)


def main() -> None:
    days = sys.argv[1:] or sorted(p.name for p in Path("data/raw").iterdir() if p.is_dir())
    total: dict[float, list[dict]] = {v: [] for v in VARIANTS}
    for d in days:
        for v in VARIANTS:
            tr = one(date.fromisoformat(d), v)
            total[v] += tr
            print(f"{d} time_when_winning={v}: {len(tr)} trades, net Rs "
                  f"{sum(t['net'] for t in tr):,.0f}", flush=True)
            for t in tr:
                print(f"    {t['entry_time'][11:19]} {t['symbol']} {t['entry']} -> {t['exit']} "
                      f"{t['hold_s']:.0f}s {t['reason']} net {t['net']:+.0f}", flush=True)
    print("\nTOTAL over", ", ".join(days))
    for v, tr in total.items():
        w = [t["net"] for t in tr if t["net"] > 0]
        lo = [t["net"] for t in tr if t["net"] <= 0]
        print(f"  time_when_winning={v}: {len(tr)} trades, {len(w)} wins, net Rs "
              f"{sum(t['net'] for t in tr):+,.0f}, avg win {sum(w) / len(w) if w else 0:+.0f}, "
              f"avg loss {sum(lo) / len(lo) if lo else 0:+.0f}")


if __name__ == "__main__":
    main()
