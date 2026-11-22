"""Point-in-time market context for the AI brain.

Everything is computed only from bars with ts < as_of (no future data). Optional extras
(India VIX, futures basis, option-chain summary, news headlines, event calendar) are passed in
by the caller when available; missing extras are stated explicitly, so the model never assumes them.
"""
# REUSE-CHECKED: context|snapshot across repo -> ml/features.py computes per-signal vectors;
# this builds the human-readable multi-timeframe brief the LLM agents read

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, time

from kitequant.core.types import Bar
from kitequant.data.bars import resample


@dataclass
class MarketContext:
    symbol: str
    as_of: datetime
    text: str
    facts: dict[str, float] = field(default_factory=dict)


def daily_bars(bars: list[Bar]) -> list[Bar]:
    """One bar per calendar date (robust to sessions with extra closing-auction minutes)."""
    out: list[Bar] = []
    for b in bars:
        if out and out[-1].ts.date() == b.ts.date():
            d = out[-1]
            out[-1] = Bar(
                d.symbol,
                d.ts,
                d.minutes + b.minutes,
                d.open,
                max(d.high, b.high),
                min(d.low, b.low),
                b.close,
                d.volume + b.volume,
            )
        else:
            out.append(Bar(b.symbol, b.ts, b.minutes, b.open, b.high, b.low, b.close, b.volume))
    return out


def _pct(a: float, b: float) -> float:
    return (a / b - 1) * 100 if b else math.nan


def build_context(
    bars_1m: list[Bar],
    as_of: datetime,
    symbol: str,
    extras: dict[str, str] | None = None,
    news: list[str] | None = None,
) -> MarketContext:
    past = [b for b in bars_1m if b.end <= as_of and b.symbol == symbol]
    if len(past) < 400:
        raise ValueError("need at least ~1 day of 1-minute bars before as_of")
    daily = daily_bars(past)
    today = as_of.date()
    hist = [d for d in daily if d.ts.date() < today][-20:]
    intraday = [b for b in past if b.ts.date() == today]
    facts: dict[str, float] = {}
    lines = [f"Instrument: {symbol}   As of: {as_of:%Y-%m-%d %H:%M} IST"]

    if hist:
        closes = [d.close for d in hist]
        rets = [_pct(closes[i], closes[i - 1]) for i in range(1, len(closes))]
        last = hist[-1]
        facts["prev_close"] = last.close
        sd = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / max(1, len(rets) - 1)) ** 0.5
        facts["daily_vol_pct_20d"] = sd
        ma5 = sum(closes[-5:]) / min(5, len(closes))
        ma20 = sum(closes) / len(closes)
        lines += [
            "",
            "DAILY (last 20 sessions, oldest -> newest):",
            "  closes: " + ", ".join(f"{c:,.0f}" for c in closes),
            f"  20d realised daily vol: {sd:.2f}%   5d MA {ma5:,.0f}   20d MA {ma20:,.0f}",
            f"  20d high {max(d.high for d in hist):,.0f}  20d low {min(d.low for d in hist):,.0f}",
            f"  previous session: O {last.open:,.0f} H {last.high:,.0f} L {last.low:,.0f} "
            f"C {last.close:,.0f} ({_pct(last.close, last.open):+.2f}% open->close)",
        ]

    if intraday:
        o = intraday[0].open
        hi = max(b.high for b in intraday)
        lo = min(b.low for b in intraday)
        last_px = intraday[-1].close
        w = [(b.volume if b.volume > 0 else 1.0) for b in intraday]
        vwap = sum(
            (b.high + b.low + b.close) / 3 * x for b, x in zip(intraday, w, strict=True)
        ) / sum(w)
        or_bars = intraday[:15]
        bars15 = resample(intraday, 15, time(9, 15))
        facts.update(last=last_px, day_open=o, vwap=vwap)
        gap = _pct(o, facts["prev_close"]) if "prev_close" in facts else math.nan
        lines += [
            "",
            "TODAY so far:",
            f"  open {o:,.1f} (gap {gap:+.2f}%)  high {hi:,.1f}  low {lo:,.1f}  last {last_px:,.1f}"
            f"  ({_pct(last_px, o):+.2f}% from open)",
            f"  VWAP {vwap:,.1f} (last is {_pct(last_px, vwap):+.2f}% vs VWAP)",
            f"  opening range (first 15 min): {max(b.high for b in or_bars):,.1f} / "
            f"{min(b.low for b in or_bars):,.1f}",
            "  15-min closes: " + ", ".join(f"{b.close:,.0f}" for b in bars15[-16:]),
        ]
    else:
        lines += ["", "TODAY: market not yet open (pre-market brief)."]

    lines += ["", "OTHER DATA:"]
    extras = extras or {}
    for key in (
        "india_vix",
        "futures_basis",
        "option_chain",
        "global_cues",
        "fii_dii",
        "event_calendar",
    ):
        lines.append(f"  {key}: {extras.get(key, 'NOT AVAILABLE - do not assume a value')}")
    lines += ["", "NEWS HEADLINES (with timestamps):"]
    lines += [f"  - {h}" for h in (news or [])] or ["  NONE PROVIDED - do not invent news."]
    return MarketContext(symbol, as_of, "\n".join(lines), facts)
