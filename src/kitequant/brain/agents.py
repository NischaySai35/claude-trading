"""The AI brain: a multi-agent Claude debate that turns market context into a trade plan.

Pipeline (one "debate"):
  1. Three analysts in parallel: Market structure, Derivatives & volatility, News & macro.
  2. Bull and Bear researchers argue from the analysts' reports.
  3. The Risk manager critiques both and caps the size.
  4. The Judge (highest effort) writes the final structured TradePlan.
  5. Deterministic clamp: the plan can only REDUCE risk (size_multiplier <= risk cap <= 1;
     any do_not_trade wins). The pure RiskKernel still has final veto on every order.

Safety and honesty by construction (ADR-0002, ADR-0009):
- Outputs are schema-validated (structured outputs via `messages.parse`).
- The brain never places orders. It runs in SHADOW mode until forward-validated.
- A daily dollar budget is enforced; on any failure the plan falls back to neutral.
"""
# REUSE-CHECKED: agents|debate|anthropic across repo -> none; consumes brain/context.py

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from kitequant.brain.context import MarketContext

MODEL = "claude-opus-5-5"
# USD per 1M tokens (claude-opus-5-5): input, output, cache read, cache write (5-min TTL = 1.25x)
PRICE = {"in": 4.00, "out": 20.00, "cache_read": 0.20, "cache_write": 5.00}


# ------------------------------------------------------------------ schemas
class AnalystReport(BaseModel):
    stance: Literal["bullish", "bearish", "neutral"]
    confidence: float = Field(ge=0, le=1)
    key_points: list[str]
    risks: list[str]


class Argument(BaseModel):
    thesis: str
    evidence: list[str]
    invalidation: str = Field(description="What price action would prove this side wrong")


class RiskView(BaseModel):
    risk_level: Literal["low", "medium", "high", "extreme"]
    size_multiplier_cap: float = Field(ge=0, le=1)
    do_not_trade: bool
    reasons: list[str]


class OptionsIdea(BaseModel):
    structure: Literal["none", "long_call", "long_put", "bull_call_spread", "bear_put_spread"]
    rationale: str
    max_loss_pct_of_capital: float = Field(ge=0, le=2)


class TradePlan(BaseModel):
    bias: Literal["long", "short", "flat"]
    conviction: float = Field(ge=0, le=1)
    regime: Literal["trend_up", "trend_down", "range", "volatile", "unclear"]
    size_multiplier: float = Field(ge=0, le=1)
    do_not_trade: bool
    allowed_strategies: list[Literal["orb", "vwap_revert", "macross"]]
    support: float | None
    resistance: float | None
    options_idea: OptionsIdea
    reasoning: str
    invalidation: str


NEUTRAL = TradePlan(
    bias="flat",
    conviction=0.0,
    regime="unclear",
    size_multiplier=0.75,
    do_not_trade=False,
    allowed_strategies=["orb", "vwap_revert", "macross"],
    support=None,
    resistance=None,
    options_idea=OptionsIdea(
        structure="none", rationale="brain unavailable", max_loss_pct_of_capital=0
    ),
    reasoning="Fallback: brain unavailable or over budget. Neutral plan, size reduced.",
    invalidation="n/a",
)

BASE_SYSTEM = """You are part of a disciplined trading research desk analysing Indian index \
futures (NSE). Ground every claim in the MARKET CONTEXT below; if data is marked NOT AVAILABLE, \
say so and never invent numbers, news or levels. You do not know the future: express \
probabilities, not certainties. Round-trip charges for one NIFTY futures lot are about \
Rs 1,000 (~15 index points), so small expected moves are not worth trading. Capital \
preservation beats activity: "no trade" is a valid, often correct, answer.

MARKET CONTEXT
==============
"""

ROLE_PROMPTS = {
    "market": "Role: MARKET-STRUCTURE ANALYST. Assess trend, momentum, key levels, VWAP "
    "position, opening range and volatility regime from price action only.",
    "derivatives": "Role: DERIVATIVES & VOLATILITY ANALYST. Assess India VIX, futures basis, "
    "option-chain positioning (PCR, max pain, OI walls, IV) if available. If not "
    "available, say what you cannot judge and lower your confidence.",
    "news": "Role: NEWS & MACRO ANALYST. Assess headlines, event calendar, global cues and "
    "flows if available. Scheduled high-impact events (RBI, CPI, Fed, results, expiry) "
    "argue for smaller size. If nothing is provided, return neutral with low confidence.",
}


@dataclass
class Usage:
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def cost_usd(self) -> float:
        return (
            self.input_tokens * PRICE["in"]
            + self.output_tokens * PRICE["out"]
            + self.cache_read * PRICE["cache_read"]
            + self.cache_write * PRICE["cache_write"]
        ) / 1e6

    def add(self, u: Any) -> None:
        with self._lock:
            self._add(u)

    def _add(self, u: Any) -> None:
        self.calls += 1
        self.input_tokens += int(getattr(u, "input_tokens", 0) or 0)
        self.output_tokens += int(getattr(u, "output_tokens", 0) or 0)
        self.cache_read += int(getattr(u, "cache_read_input_tokens", 0) or 0)
        self.cache_write += int(getattr(u, "cache_creation_input_tokens", 0) or 0)


class Budget:
    """Daily USD cap persisted to disk, so restarts can't overspend."""

    def __init__(self, daily_usd: float, path: Path = Path("runs") / "brain_budget.json") -> None:
        self.daily_usd = daily_usd
        self.path = path

    def spent_today(self) -> float:
        if not self.path.exists():
            return 0.0
        data = json.loads(self.path.read_text("utf-8"))
        return float(data.get(date.today().isoformat(), 0.0))

    def can_spend(self, estimate: float) -> bool:
        return self.spent_today() + estimate <= self.daily_usd

    def record(self, usd: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        key = date.today().isoformat()
        data[key] = round(float(data.get(key, 0.0)) + usd, 4)
        self.path.write_text(json.dumps(data, indent=2), "utf-8")


@dataclass
class DebateResult:
    plan: TradePlan
    raw_plan: TradePlan | None
    analysts: dict[str, AnalystReport]
    bull: Argument | None
    bear: Argument | None
    risk: RiskView | None
    usage: Usage
    error: str | None = None


def clamp(plan: TradePlan, risk: RiskView) -> TradePlan:
    """Deterministic: the brain may only reduce risk."""
    dnt = plan.do_not_trade or risk.do_not_trade
    mult = 0.0 if dnt else min(plan.size_multiplier, risk.size_multiplier_cap, 1.0)
    return plan.model_copy(update={"do_not_trade": dnt, "size_multiplier": mult})


ParseFn = Callable[..., Any]


class Brain:
    """Runs the debate. `parse_fn` defaults to the Anthropic SDK; tests inject a fake."""

    def __init__(
        self,
        parse_fn: ParseFn | None = None,
        budget: Budget | None = None,
        analyst_effort: str = "low",
        judge_effort: str = "high",
        est_cost_usd: float = 0.6,
    ) -> None:
        self._parse = parse_fn or self._sdk_parse_fn()
        self.budget = budget or Budget(5.0)
        self.analyst_effort = analyst_effort
        self.judge_effort = judge_effort
        self.est_cost_usd = est_cost_usd

    @staticmethod
    def _sdk_parse_fn() -> ParseFn:
        import anthropic

        client = anthropic.Anthropic()

        def parse(**kwargs: Any) -> Any:
            # Server-side refusal fallback (default routing), per Anthropic guidance for Opus 5.5.
            return client.beta.messages.parse(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )

        return parse

    # ------------------------------------------------------------------ calls
    def _ask(
        self,
        ctx: MarketContext,
        role_prompt: str,
        schema: type[BaseModel],
        effort: str,
        usage: Usage,
    ) -> Any:
        resp = self._parse(
            model=MODEL,
            max_tokens=8000,
            # Stable prefix (instructions + context) is cached and shared by all 7 calls.
            system=[
                {
                    "type": "text",
                    "text": BASE_SYSTEM + ctx.text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            messages=[{"role": "user", "content": role_prompt}],
            output_format=schema,
        )
        usage.add(getattr(resp, "usage", None))
        if getattr(resp, "stop_reason", None) == "refusal":
            raise RuntimeError("model refused")
        out = getattr(resp, "parsed_output", None)
        if out is None:
            raise RuntimeError("no structured output returned")
        return out

    def debate(self, ctx: MarketContext) -> DebateResult:
        usage = Usage()
        if not self.budget.can_spend(self.est_cost_usd):
            return DebateResult(NEUTRAL, None, {}, None, None, None, usage, "daily budget reached")
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = {
                    k: pool.submit(self._ask, ctx, p, AnalystReport, self.analyst_effort, usage)
                    for k, p in ROLE_PROMPTS.items()
                }
                analysts: dict[str, AnalystReport] = {k: f.result() for k, f in futs.items()}
            reports = json.dumps({k: v.model_dump() for k, v in analysts.items()}, indent=1)
            with ThreadPoolExecutor(max_workers=2) as pool:
                fb = pool.submit(
                    self._ask,
                    ctx,
                    "Role: BULL RESEARCHER. Make the strongest "
                    "honest case for going LONG now, using the analyst reports:\n" + reports,
                    Argument,
                    self.analyst_effort,
                    usage,
                )
                fr = pool.submit(
                    self._ask,
                    ctx,
                    "Role: BEAR RESEARCHER. Make the strongest "
                    "honest case for going SHORT or staying out now, using the "
                    "analyst reports:\n" + reports,
                    Argument,
                    self.analyst_effort,
                    usage,
                )
                bull, bear = fb.result(), fr.result()
            debate_txt = json.dumps(
                {
                    "analysts": json.loads(reports),
                    "bull": bull.model_dump(),
                    "bear": bear.model_dump(),
                },
                indent=1,
            )
            risk = self._ask(
                ctx,
                "Role: RISK MANAGER. Critique both sides. Decide the maximum "
                "position size multiplier (0-1) and whether to stand aside "
                "entirely:\n" + debate_txt,
                RiskView,
                self.analyst_effort,
                usage,
            )
            raw = self._ask(
                ctx,
                "Role: HEAD TRADER / JUDGE. Weigh the full debate and the risk "
                "view. Produce the trade plan for the rest of the session. Options "
                "ideas must be defined-risk (long options or debit spreads), max "
                "loss <= 1% of capital, and only when the expected move clearly "
                "justifies it; otherwise structure='none'.\n"
                + debate_txt
                + "\nRISK VIEW:\n"
                + risk.model_dump_json(indent=1),
                TradePlan,
                self.judge_effort,
                usage,
            )
            return DebateResult(clamp(raw, risk), raw, analysts, bull, bear, risk, usage)
        except Exception as exc:
            return DebateResult(
                NEUTRAL, None, {}, None, None, None, usage, f"{type(exc).__name__}: {exc}"
            )
        finally:
            if usage.calls:
                self.budget.record(usage.cost_usd)


def format_debate(r: DebateResult) -> str:
    lines = []
    for k, a in r.analysts.items():
        lines.append(
            f"[{k} analyst] {a.stance} ({a.confidence:.0%}): " + "; ".join(a.key_points[:3])
        )
    if r.bull:
        lines.append(f"[bull] {r.bull.thesis}")
    if r.bear:
        lines.append(f"[bear] {r.bear.thesis}")
    if r.risk:
        lines.append(
            f"[risk] {r.risk.risk_level}, size cap {r.risk.size_multiplier_cap:.2f}, "
            f"stand aside={r.risk.do_not_trade}: " + "; ".join(r.risk.reasons[:3])
        )
    p = r.plan
    lines += [
        "",
        f"PLAN: bias={p.bias} conviction={p.conviction:.0%} regime={p.regime} "
        f"size x{p.size_multiplier:.2f} do_not_trade={p.do_not_trade}",
        f"  levels: support {p.support}  resistance {p.resistance}",
        f"  strategies allowed: {', '.join(p.allowed_strategies) or 'none'}",
        f"  options idea: {p.options_idea.structure} ({p.options_idea.max_loss_pct_of_capital}% "
        f"max loss) - {p.options_idea.rationale}",
        f"  reasoning: {p.reasoning}",
        f"  invalidation: {p.invalidation}",
        f"  cost: {r.usage.calls} calls, ${r.usage.cost_usd:.3f}"
        + (f"  ERROR: {r.error}" if r.error else ""),
    ]
    return "\n".join(lines)
