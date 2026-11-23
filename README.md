# Kite-Quant (working name)

An AI-assisted, risk-first research, backtesting, paper-trading and (later) live-trading system for NSE, built on Zerodha Kite Connect. It is a student project for personal use only.

> **What this is NOT:** a "70–90% accurate, always profitable" bot. No such system exists, and in FY26 87.7% of individual F&O traders lost money. The goal is positive expectancy **after costs**, with bounded drawdown, proven by forward testing. A documented "no edge" result also counts as success.

## Planning documents (read in order)

| # | Document | What it covers |
|---|---|---|
| 01 | [docs/01-reality-check.md](docs/01-reality-check.md) | Cost math, SEBI data, LLM/ML pitfalls, legal limits (Skeptic agent) |
| 02 | [docs/02-architecture.md](docs/02-architecture.md) | Full system architecture, agents, stack, interfaces, validation (Architect agent) |
| 03 | [docs/03-debate-and-decisions.md](docs/03-debate-and-decisions.md) | Agent debate outcomes; **binding decisions** |
| 04 | [docs/04-research-ecosystem.md](docs/04-research-ecosystem.md) | Verified facts: Kite API, SEBI rules, costs, open-source repos, data sources (Researcher agent) |
| 05 | [docs/05-roadmap.md](docs/05-roadmap.md) | Phased roadmap, exit gates, week-1 checklist |
| 06 | [docs/06-getting-started.md](docs/06-getting-started.md) | **Install, backtest, paper trade (start here to run it)** |
| 07 | [docs/07-system-guide.md](docs/07-system-guide.md) | Full pipeline, code structure, libraries, safety layers; technical + plain English |
| 09 | [docs/09-plan-v2-control-panel-and-winrate.md](docs/09-plan-v2-control-panel-and-winrate.md) | Control panel + ML win-rate study and results |
| 10 | [docs/10-ai-brain-and-options.md](docs/10-ai-brain-and-options.md) | **AI brain (7-agent Claude debate) + options engine** |
| 11 | [docs/11-smart-pipeline-free.md](docs/11-smart-pipeline-free.md) | **Free intelligence: pipeline speeds, regime detector, daily trend, 10-year results** |
| 12 | [docs/12-options-80pct-research.md](docs/12-options-80pct-research.md) | **80% win-rate research: option scalps fail; VRP iron condor + live planner** |
| 13 | [docs/13-fast-10k-challenge.md](docs/13-fast-10k-challenge.md) | **Rs 10k fast option challenge: expectations + `kq fast` paper trader + today's runbook** |
| 08 | [docs/08-log-and-runbook.md](docs/08-log-and-runbook.md) | What was done each day + the daily paper-trading runbook |

## Core principles

1. **A deterministic kernel with AI advisors around it.** LLMs never place, size or modify orders.
2. **The risk kernel has final veto.** An independent watchdog runs alongside it, and every position always has a broker-side stop-loss resting.
3. **One engine** runs backtest, paper and live. Everything is event-sourced and replayable.
4. **A 15-minute or daily decision clock.** Costs make 1-minute scalping uneconomic.
5. **Paper first.** Promotion gates are strict, and every strategy must beat the random-entry and buy-and-hold baselines.

## Quick start

```powershell
uv sync
uv run pytest                                   # 90 tests
uv run kq costs --price 26000                   # cost of 1 NIFTY futures round trip
uv run kq backtest --baselines 100              # ORB on synthetic data vs random entries
uv run kq paper --replay data/synthetic_nifty_1m.csv
```

Progress tracker: [TODO.md](TODO.md)

## Code map

| Module | What it does |
|---|---|
| `src/kitequant/core/` | types, IST time, JSONL event log |
| `config/*.yaml` + `config.py` | costs (dated), market rules, risk limits |
| `costs.py` | Zerodha + statutory charges |
| `risk.py` | pure risk kernel with final veto |
| `execution/sim_broker.py` | conservative simulated fills, resting stops |
| `engine.py` | one engine for backtest and paper |
| `strategies/` | ORB + baselines (random entry, MA cross) |
| `metrics.py`, `backtest.py` | expectancy, Deflated Sharpe, random-baseline gate |
| `paper.py` | paper session (live ticks or replay), tick recorder |
| `brokers/kite.py` | daily login, instruments, history, tick stream (**no order code**) |
| `watchdog.py`, `safety.py` | watchdog logic, kill switch |
| `apps/dashboard.py` | Streamlit status dashboard + Settings tab |
| `profile.py` | control panel settings + guardrails |
| `ml/` | features, LightGBM meta-filter, walk-forward win-rate study |
| `brain/` | AI brain: context, 7-agent Claude debate, background runner |
| `regime.py` | market regime detector + regime filter |
| `strategies/daily_trend.py` | positional daily trend + random baseline |
| `daily_research.py`, `bench.py` | 10-year daily research harness, speed benchmark |
| `options/` | Black-76 pricing, live option chain, defined-risk payoff/probability |
