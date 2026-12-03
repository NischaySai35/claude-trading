"""Nightly learning loop (plan D, 2 Dec 2026): replay the live seconds-brain config and every
candidate rule change on ALL recorded tick days, and judge each candidate mainly on the days
recorded AFTER it was proposed (data it was never tuned on).

REUSE-CHECKED: nightly|replay variants -> research/scalp_skip_not_squeeze.py and
scalp_cost_gate.py replay one experiment each, by hand. This runs a standing list of candidates
every evening and writes one report, so "keep learning" is automatic. Same replay plumbing.

Adopt rule (printed per candidate): beats LIVE in total, beats LIVE on unseen days (>= 2 such
days), and is positive on unseen days. Then it is PROPOSED to the user; nothing changes live
automatically.

Run:  uv run --no-sync python research/nightly_test.py   (after the close)
Out:  runs/nightly/<today>.md (+ .csv), one summary line appended to docs/14-trade-journal.md
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

os.environ["KQ_SCALP"] = "1"

import pandas as pd

from kitequant.costs import CostModel
from kitequant.stream.engine import EngineConfig, run
from kitequant.stream.replay import tick_engine
from kitequant.stream.scalp import ScalpConfig

# name -> (ScalpConfig overrides, date proposed). Add new hypotheses here after post-mortems.
CANDIDATES: dict[str, tuple[dict, date]] = {
    "LIVE": ({}, date(2026, 11, 26)),
    "skip<1sigma": ({"min_stop_sigmas": 1.0}, date(2026, 11, 30)),
    "cost_gate_1x": ({"min_edge_cost_mult": 1.0}, date(2026, 12, 2)),
    "skip<1sigma+gate_1x": ({"min_stop_sigmas": 1.0, "min_edge_cost_mult": 1.0},
                            date(2026, 12, 2)),
    "let_winners_run": ({"time_when_winning": 0.0}, date(2026, 11, 26)),
}
OUT = Path("runs") / "nightly"
# 3 Dec: a proposal needs >= Rs 100 per unseen day (on 2 Dec, +31 over 4 days had passed)
MIN_PER_DAY = 100.0


def replay(day: date, overrides: dict) -> list[dict]:
    sc = replace(ScalpConfig(), **overrides)
    cfg = EngineConfig(mode="tick", status_every_s=None, decisions_log=False, scalp_cfg=sc)
    eng, src = tick_engine(day, CostModel(), cfg)
    run(eng, src)
    return list(eng.all_trades)


def main() -> None:
    days = [date.fromisoformat(p.name) for p in sorted(Path("data/raw").iterdir()) if p.is_dir()]
    only = {a for a in sys.argv[1:]}
    rows = []
    for name, (ov, since) in CANDIDATES.items():
        if only and name not in only and name != "LIVE":
            continue
        for d in days:
            try:
                tr = replay(d, ov)
            except Exception as e:  # a broken recording must not kill the whole night
                print(f"{d} {name}: replay failed: {e}", flush=True)
                continue
            net = sum(t["net"] for t in tr)
            rows.append({"cand": name, "day": d, "unseen": d > since, "trades": len(tr),
                         "wins": sum(1 for t in tr if t["net"] > 0), "net": round(net, 2)})
            print(f"{d} {name:<22} {len(tr):>2} trades  net Rs {net:>8,.0f}", flush=True)
    df = pd.DataFrame(rows)
    live = df[df["cand"] == "LIVE"].set_index("day")["net"]
    lines = [f"# Nightly test {date.today()} ({len(days)} recorded days)", "",
             "| Candidate | Trades | Wins | Net Rs | Days + | Unseen days | Unseen net | "
             "vs LIVE (unseen) | Verdict |", "|---|---|---|---|---|---|---|---|---|"]
    summary = []
    for name, g in df.groupby("cand", sort=False):
        u = g[g["unseen"]]
        u_live = live.reindex(u["day"]).sum() if len(u) else 0.0
        beats_total = g["net"].sum() > live.sum()
        beats_unseen = len(u) >= 2 and u["net"].sum() > u_live
        earns = u["net"].sum() >= MIN_PER_DAY * len(u)
        verdict = ("baseline" if name == "LIVE" else
                   "PROPOSE to user" if beats_total and beats_unseen and earns else
                   "better but not profitable" if beats_total and beats_unseen else
                   "not enough unseen days" if len(u) < 2 else "reject for now")
        lines.append(f"| {name} | {g['trades'].sum()} | {g['wins'].sum()} | {g['net'].sum():,.0f} "
                     f"| {(g['net'] > 0).sum()}/{len(g)} | {len(u)} | {u['net'].sum():,.0f} | "
                     f"{u['net'].sum() - u_live:+,.0f} | {verdict} |")
        summary.append(f"{name} {g['net'].sum():+,.0f} ({verdict})")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{date.today()}.md").write_text("\n".join(lines) + "\n", "utf-8")
    df.to_csv(OUT / f"{date.today()}.csv", index=False)
    print("\n".join(lines))
    with open("docs/14-trade-journal.md", "a", encoding="utf-8") as fh:
        fh.write(f"- Nightly test {date.today()} (runs/nightly/{date.today()}.md, "
                 f"{len(days)} days): " + "; ".join(summary) + ".\n")


if __name__ == "__main__":
    main()
