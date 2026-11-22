"""Runs the AI brain in the background during a paper session.

Modes:
- off:    nothing runs.
- shadow: the debate runs and every plan is logged with its timestamp, but trading is not
          affected. This is how the brain is FORWARD-validated (ADR-0009).
- apply:  the latest fresh plan becomes a ContextGate, which can only shrink or block entries.

The debate never blocks the trading loop: it runs on a worker thread, and the engine reads
whatever the latest plan is (or none).
"""
# REUSE-CHECKED: runner|shadow across repo -> none; glues brain/agents.py into paper.py

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime, time, timedelta
from pathlib import Path

from kitequant.brain.agents import Brain, DebateResult, TradePlan
from kitequant.brain.context import build_context
from kitequant.core.types import Bar, ContextGate

MODES = ("off", "shadow", "apply")


class BrainRunner:
    def __init__(
        self,
        brain: Brain,
        symbol: str,
        mode: str,
        every_min: int,
        history: list[Bar],
        log_path: Path,
        extras_fn: Callable[[], dict[str, str]] | None = None,
        window: tuple[time, time] = (time(9, 20), time(14, 45)),
    ) -> None:
        if mode not in MODES:
            raise ValueError(f"brain mode must be one of {MODES}")
        self.brain, self.symbol, self.mode = brain, symbol, mode
        self.every = timedelta(minutes=every_min)
        self.history = list(history)
        self.log_path = log_path
        self.extras_fn = extras_fn
        self.window = window
        self.latest: tuple[datetime, TradePlan] | None = None
        self.last_run: datetime | None = None
        self.runs = 0
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def add_bar(self, bar: Bar) -> None:
        with self._lock:
            self.history.append(bar)

    def maybe_run(self, now: datetime, wait: bool = False) -> None:
        if self.mode == "off":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        t = now.time()
        if not (self.window[0] <= t <= self.window[1]):
            return
        if self.last_run is not None and now - self.last_run < self.every:
            return
        self.last_run = now
        with self._lock:
            snapshot = list(self.history)
        self._thread = threading.Thread(target=self._run, args=(now, snapshot), daemon=True)
        self._thread.start()
        if wait:
            self._thread.join()

    def _run(self, now: datetime, bars: list[Bar]) -> None:
        try:
            extras = self.extras_fn() if self.extras_fn else {}
        except Exception as exc:
            extras = {"error": f"extras failed: {exc}"}
        try:
            ctx = build_context(bars, now, self.symbol, extras)
            res = self.brain.debate(ctx)
        except Exception as exc:
            self._log(now, None, f"context failed: {exc}")
            return
        self.latest = (now, res.plan)
        self.runs += 1
        self._log(now, res, res.error)

    def _log(self, now: datetime, res: DebateResult | None, error: str | None) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rec: dict[str, object] = {"ts": now.isoformat(), "mode": self.mode, "error": error}
        if res is not None:
            rec.update(
                plan=res.plan.model_dump(),
                raw_plan=res.raw_plan.model_dump() if res.raw_plan else None,
                analysts={k: v.model_dump() for k, v in res.analysts.items()},
                bull=res.bull.model_dump() if res.bull else None,
                bear=res.bear.model_dump() if res.bear else None,
                risk=res.risk.model_dump() if res.risk else None,
                cost_usd=round(res.usage.cost_usd, 4),
                calls=res.usage.calls,
            )
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")

    def gate(self, now: datetime | None = None) -> ContextGate | None:
        """Only in 'apply' mode, and only with a fresh plan (< 2x the run interval)."""
        if self.mode != "apply" or self.latest is None:
            return None
        ts, plan = self.latest
        if now is not None and now - ts > 2 * self.every:
            return None
        return ContextGate(plan.size_multiplier, plan.do_not_trade, source="brain")

    def status(self) -> dict[str, object]:
        if self.latest is None:
            return {"mode": self.mode, "runs": self.runs, "plan": None}
        ts, p = self.latest
        return {
            "mode": self.mode,
            "runs": self.runs,
            "as_of": ts.isoformat(),
            "bias": p.bias,
            "conviction": p.conviction,
            "regime": p.regime,
            "size_multiplier": p.size_multiplier,
            "do_not_trade": p.do_not_trade,
            "options_idea": p.options_idea.structure,
            "reasoning": p.reasoning,
        }
