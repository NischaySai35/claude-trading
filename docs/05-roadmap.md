# 05: Roadmap (after the debate)

Assumes one student working about 10–15 hours a week. **Each phase has an exit gate. Do not start the next phase until the gate passes.**

```
Month: 1   2   3   4   5   6   7   8   9  10  11  12  13  14  15  16  17  18+
P0  ████                                                     Foundations
P1      █████                                                Data + replay
P2           ██████                                          Kernel + backtester + risk
P3                 ██████  ← MVP (~month 6)                  Paper trading + watchdog + LLM shadow log
P4                       ██████████                          ML signals (15m / daily)
P5                            ████████ (overlaps P4)         LLM context layer (forward-validated)
P6                                     ████████████████      Live: Stage A → Stage B (VPS)
P7+                                                    ...   Options spreads, more brokers, debate agent
P8+                                                    ...   Productisation (legal first)
```

## Phase 0: Foundations (3–4 weeks)

- `git init`, plus the repo layout from [02-architecture.md §5](02-architecture.md)
- Tooling: `uv`, `ruff`, `mypy`, `pytest`, `hypothesis`, `pre-commit`, `gitleaks`, and GitHub Actions CI on Ubuntu and Windows
- `packages/core`: msgspec schemas (Tick, Bar, Signal, OrderIntent, RiskDecision, Order, Fill, Position), Clock, event bus, event log, NSE calendar
- `config/costs.yaml`: dated rate versions, including **the 1 Apr 2026 STT rates**
- `config/market_rules.yaml`: lot sizes, freeze quantities, session times, rate limits
- Get Kite Connect API access, then build `kq login`, a manual daily login that stores the token in `keyring`
- Download the instrument master
- ADRs 0001–0010

**Exit gate:** CI is green, `kq login` works, and a tick recorder has captured 5 full sessions with no gaps.

## Phase 1: Data and replay (4–5 weeks)

- WebSocket tick recorder writing to Parquet, a BarBuilder (1m/5m/15m/1d) and a historical backfill (rate-limited)
- NSE end-of-day ingestors: bhavcopy, F&O bhavcopy, bulk/block deals, FII/DII flows, participant OI, ban list
- Data-quality checks, a gap report and a replay feed

**Exit gate:** replayed bars match Kite historical bars on at least 99.5% of bars.

## Phase 2: Kernel, backtester and risk (5–6 weeks)

- Event engine, sim broker, CostModel, SlippageModel and a latency model
- RiskKernel v1, with every check including `EdgeToCostCheck`
- Two rule strategies on 15-minute bars: **opening-range breakout** and **VWAP/ATR mean-reversion** on NIFTY futures
- Baselines: random entry (1,000 runs) and an MA crossover
- A tear-sheet with Deflated Sharpe and PBO, plus golden tests
- vectorbt sweeps, used **to kill ideas only**

**Exit gate:**
- Backtests are deterministic.
- The cost model matches 20 real Zerodha contract notes.
- The rule strategies have a documented result, either positive or negative.

## Phase 3: Paper trading and the MVP (4–6 weeks)

- Paper broker on live ticks, order manager and rate limiter
- Reconciler, the **watchdog process** and a kill switch (file, CLI or Telegram)
- Streamlit dashboard, Telegram alerts and a trade journal
- **LLM shadow logging** (news triage and a macro brief) starts here; it is logged only, never applied

**Exit gate:**
- 20 consecutive sessions without a crash.
- Every paper session replays bit-for-bit.
- The kill-switch drill passes.

## Phase 4: ML signals (8–10 weeks)

- Feature engine covering price/volume, derivatives (basis, OI × price, PCR, VIX) and cross-asset (USDINR, crude, US futures, GIFT Nifty gap)
- Triple-barrier labels with barriers of at least 3× cost
- Purged k-fold CV, walk-forward and CPCV
- LightGBM as a **meta-labeller on the rule strategies**, using MLflow
- A deterministic regime model (VIX/realised-vol percentiles plus trend efficiency) that must earn its place under the 60%-of-folds rule

**Exit gate:** one strategy passes the Research → Paper gate in [02-architecture.md §6.6](02-architecture.md) **and beats all 4 baselines**. A documented negative result is also an acceptable exit.

## Phase 5: LLM context layer (6–8 weeks, overlaps Phase 4)

- News/filings agent (Claude Haiku for triage, Opus for escalation) and a macro/global-cues agent
- Structured JSON outputs validated with pydantic, a budget meter capped at $5/day, and an eval set

**Exit gate:** the forward-only protocol shows a positive effect after at least 60 trading days and at least 100 affected decisions. Otherwise the layer stays logging-only.

## Phase 6: Live (8+ weeks, ongoing)

- A Mumbai VPS with a static IP, registered with Kite
- Live order flow through the Kite adapter, with algo ID/tag and resting SL/GTT orders
- Live reconciliation
- **Stage A:** ₹25k of cash equity for 20 sessions, to test the plumbing only
- **Stage B:** 1 lot, with 2% daily, 5% weekly and 15% total-drawdown retirement limits

**Exit gate:** after 60 live days, the live results track paper within tolerance. After that, size grows by at most 1.5–2× per step.

## Phase 7+: Expansion

Defined-risk option spreads (never naked selling), futures calendar/basis trades, other broker adapters (Upstox, Dhan, Fyers, Angel) and the full Bull/Bear/Risk debate agent (pre-market only).

## Phase 8+: Productisation

**Get legal advice first.** Required routes include SEBI Research Analyst registration (for black-box algos) or white-box empanelment through brokers and exchanges, and Zerodha platform approval. The multi-tenant architecture is in [02-architecture.md §9](02-architecture.md). The platform never stores user passwords or TOTP secrets.

---

## Week 1 checklist (start here)

1. [ ] Read [01-reality-check.md](01-reality-check.md) and [03-debate-and-decisions.md](03-debate-and-decisions.md).
2. [ ] Run `git init`, add `.gitignore` (data/, .env, *.token) and create a GitHub repo (private).
3. [ ] Install `uv`; create `pyproject.toml` as a uv workspace; install ruff, mypy, pytest, hypothesis and pre-commit.
4. [ ] Install Docker Desktop with the WSL2 backend (needed only for Redis at first).
5. [ ] Apply for Kite Connect on the developer console. Check the current pricing and the static-IP requirement.
6. [ ] Write ADR-0001 (event sourcing) and ADR-0007 (timeframe and edge-to-cost rule).
7. [ ] Implement `core/schemas.py` and `config/costs.yaml`, plus a unit test that reproduces one real contract note.
