# 11: Making the software smarter without paid AI

The Claude-API brain (docs/10) is parked because of its ~$2–5/day running cost. Its code stays in `brain/`, off by default. This round adds intelligence that costs **₹0 to run**.

## 1. The pipeline: branches, timescales, speeds (measured with `kq bench`)

```
                       ┌────────────── FAST BRANCH (every tick, microseconds) ──────────────┐
 Kite tick ──► TickBarBuilder (2.3 µs) ──► SimBroker stops/targets ──► Portfolio mark-to-market
                       │                                                │
                       │                                   safety: kill switch, daily-loss HALT,
                       │                                   15:10 flatten (intraday only)
                       ▼
            ┌───── DECISION BRANCH (every 15-min bar, or every daily close) ─────┐
            │  Strategy (ORB / VWAP / MA / DailyTrend)                            │
            │    └─► RegimeFilter (TREND/RANGE/HIGH_VOL, decided pre-open)        │
            │    └─► ML meta-filter (LightGBM, 30 µs)          [optional]         │
            │    └─► ContextGate (AI brain plan)                [optional, off]   │
            │  ──► RiskKernel (11 rules + costs, 14 µs) ──► order (sim)           │
            └─────────────────────────────────────────────────────────────────────┘
                       ▼
            ┌───── SLOW BRANCH (daily / pre-open) ─────┐
            │  Regime classifier (VIX pct, trend eff.) │
            │  Data download, research, reports        │
            └──────────────────────────────────────────┘
```

| Stage | Measured per operation | Throughput |
|---|---|---|
| Tick → 1-min bar | 2.3 µs | 443k/s |
| Cost model (one leg) | 2.5 µs | 408k/s |
| Risk kernel (11 rules + costs) | 14 µs | 71k/s |
| LightGBM meta-filter (1 signal) | 30 µs | 33k/s |
| Full engine on 1-min bars | 7.9 µs per bar | 126k bars/s |
| *For comparison:* Zerodha round trip | 50–300 ms | — |
| *For comparison:* Claude 7-agent debate | ~60 s | — |
| *For comparison:* local LLM 7–8B on a laptop CPU | ~5–15 tokens/s, ~5–20 s per short answer | — |
| *For comparison:* FinBERT news sentiment on CPU | ~20–50 ms per headline | — |

🟢 **Plain English:** One full decision (price arrives, strategy, ML check, risk check) takes about **0.05 milliseconds**. The software is thousands of times faster than the broker's network, so speed isn't what limits it. The *quality of the decisions* is.

## 2. Built this round (all free to run)

| Piece | 🟢 What it does | 🔧 Where |
|---|---|---|
| **Speed benchmark** | Measures every stage on your laptop | `kq bench`, `bench.py` |
| **Regime detector** | Reads the market's "mood" each morning from data up to yesterday: trending up or down, choppy, or high-volatility (India VIX percentile) | `regime.py`, `kq regime` |
| **Regime filter** | Lets a strategy trade only in the moods it suits | `RegimeFilterStrategy` |
| **Positional mode** | Holds trades for days (no 15:10 square-off); stops rest overnight; entries fill at the next day's open | `Engine(holding="positional")` |
| **Daily trend strategy** | 20-day breakout, ATR stop, 3R target, 10-day channel exit, 30-day max hold. Rules fixed in advance, not tuned | `strategies/daily_trend.py` |
| **Random daily baseline** | Same exits, random entries: tests whether the entry has an edge | `RandomDaily` |
| **10 years of free data** | NIFTY and India VIX daily from Kite (2,478 days) | `data/*_daily_10y.csv` |
| **Research harness** | 10-year test, today's charges on every trade, half-by-half stability check, regime variants, 200 random baselines | `kq daily`, `daily_research.py` |

## 3. Results (real NIFTY, 2016–2026, today's charges on every trade)

| Test | Trades | Win% | Avg R | PF | Net (1 lot) |
|---|---|---|---|---|---|
| Daily trend, both sides | 114 | 32% | +0.09 | 1.04 | +₹73k (64th percentile vs random) |
| Random entries, same exits (median) | 106 | 26% | −0.01 | 0.99 | −₹17k |
| Daily trend, long-only | 68 | 40% | +0.16 | 1.25 | +₹2.32L |
| Regime-gated (skip RANGE and HIGH_VOL), both sides | 69 | 39% | +0.36 | 1.32 | +₹3.14L |
| **Regime-gated long-only, first 5 years** | 25 | 52% | +0.53 | 2.55 | +₹2.89L |
| **Regime-gated long-only, last 5 years** | 22 | 45% | +0.40 | 1.78 | +₹2.43L |
| *Buy and hold 1 lot, 10 years (reference)* | — | — | — | — | *+₹11.6L* |

**What this means:**
- **Holding for days fixes the cost problem.** Charges went from ~80% of intraday losses to a small slice of daily-trade P&L.
- **The regime filter helps** (it raised the win rate from 32% to 39% and the profit factor from 1.04 to 1.32). The filter rule was chosen before testing, not fitted.
- **Regime-gated long-only is the first candidate that's positive in both halves of the decade.** This is the most promising result so far.
- **Caveats:**
  - Only about 47 trades in 10 years, far below the 300 needed for statistical confidence.
  - Simply holding NIFTY earned more in absolute rupees (the strategy is in the market only part of the time).
- **Capital reality:** a 2-ATR stop on NIFTY futures is about 400 points × 65 ≈ ₹26k of risk per lot. At 2% risk per trade that needs about **₹13L capital**.
  - For smaller accounts, the realistic vehicle is a **defined-risk bull call spread on the same signal** (max loss about ₹4–5k).
  - That's the next build (see §5).

## 4. If AI comes back later: what's cheap or free

| Option | Cost | Speed | Good for |
|---|---|---|---|
| FinBERT (local, open-source) | ₹0 | ~20–50 ms per headline on CPU | News sentiment score as an ML feature |
| Local LLM via Ollama (7–8B model) | ₹0 (electricity) | ~5–20 s per short answer on CPU | Pre-market news summary, once a day |
| Claude Haiku 5.5, once per day | ~$0.01–0.05/day | seconds | Daily brief + event flags |
| Claude Opus 5.5, 7-agent hourly debate (built, parked) | ~$2–5/day | ~60 s | Full desk reasoning |

The brain code already supports choosing the model and interval, so a **once-a-day pre-market brief** would cost cents, not dollars, when you want it.

## 5. Next build (ordered by expected value)
1. **Trend signal → bull call spread** for small capital: same regime-gated daily signal, executed as a defined-risk option spread priced on the live chain. Starts in paper.
2. **Persistent paper portfolio:** positional trades survive overnight between `kq paper` sessions (needed to paper-trade the daily strategy).
3. **Longer history and more instruments** (BANKNIFTY, liquid stocks) to reach 300+ trades and test robustness.
4. **Free data features:** FII/DII flows, participant OI, global cues (US futures, USDINR, crude) for the regime and ML layers.
5. **Regime-gated intraday ORB test** (pre-registered: ORB allowed only in TREND regimes) on the 2-year 1-minute data.
