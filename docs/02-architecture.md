# Architecture Document: "Kite-Quant", an AI-assisted intraday trading system for NSE

> **READ FIRST: the debate round amended this draft.** Where this document conflicts with [03-debate-and-decisions.md](03-debate-and-decisions.md), the debate document wins. The main overrides:
> - **The 1-minute decision clock is gone.** The primary clock is **15-minute bars** (holds of 1 hour to 1 day), plus a **daily-bar positional futures** family. 1-minute and tick data are used for features and execution timing only.
> - **New `EdgeToCostCheck`:** an intent is rejected unless the expected gross move is at least 3× the round-trip cost.
> - **Mandatory broker-side SL/GTT within 2 seconds of every fill.** A new **independent watchdog process** reads broker truth and holds a sticky kill flag.
> - **LLM forward-only validation:** at least 60 trading days of shadow mode. Historical LLM backtests are barred from promotion decisions.
> - **Cuts:** Streamlit only until productisation; no TimescaleDB until needed (Parquet + DuckDB + SQLite); the full debate agent moves to Phase 7.
> - **Live trading runs on a static-IP Mumbai VPS.** The roadmap is re-estimated at 14–20 months to small-capital live trading.

**Status:** Draft v0.1 (Architect agent). **Audience:** a single student developer (Windows 11, Python 3.12, Node 26), with a later productisation path.
**Caveat:** I have flagged every regulatory number, broker limit and tax rate below as **[VERIFY]**. Another agent is checking those values. In the code, every one of them lives in config (`config/market_rules.yaml`, `config/costs.yaml`) and nothing is hard-coded.

---

## 0. Executive summary (the opinionated version)

1. **The system is a deterministic event-driven trading kernel with AI advisors around it.** The kernel (data, features, fast models, risk, execution) is plain Python: deterministic, replayable and unit-tested. LLM agents run on slower clocks (15-minute, daily, event-driven) and produce structured context objects, such as regime, news risk flags and bias. The fast layer uses those as features or gates. An LLM never places, sizes or modifies an order.
2. **Risk is a separate deterministic kernel with absolute veto.** No model, ensemble or agent debate can override a hard limit, the kill switch or the daily loss cap.
3. **One codebase serves backtest, paper and live.** Only the `Clock`, the `DataFeed` and the `BrokerAdapter` are swapped. Every input and decision is written to an append-only event log, so any session can be replayed bit-for-bit.
4. **The goal is positive expectancy after costs, not accuracy.** Indian transaction costs (STT, exchange charges, stamp duty, GST, SEBI fee, brokerage) are modelled from day one. The research process is built to kill strategies early, and most of them will die. The plan treats that as success.
5. **Build a small custom event-driven core rather than adopting nautilus_trader. Use vectorbt plus polars for fast research sweeps.** Section 4 gives the reasons, and the decision is revisited via ADR at the end of Phase 3.
6. **Start with liquid instruments only:** NIFTY/BANKNIFTY index futures and the top ~20 F&O stocks in the cash segment. Options strategies, multi-user SaaS and black-box distribution come much later. Section 9 covers SEBI 2025 compliance gating.

---

## 1. Design principles

| # | Principle | Concrete consequence |
|---|---|---|
| P1 | **Deterministic risk kernel** | `risk/` has no ML, no network calls and no LLM imports; an import-linter rule enforces this. It is pure functions over `(PortfolioState, OrderIntent, Limits) -> Decision`, with property-based tests. |
| P2 | **LLM out of the hot path** | LLM agents publish `ContextSnapshot` events with a `valid_until` timestamp. The hot path reads the latest valid snapshot from memory; if it is stale or missing, it falls back to a neutral prior and **reduces size** rather than blocking. LLM latency can never delay an order. |
| P3 | **Paper first** | `mode: live` requires a signed-off promotion record (`promotions/STRAT_ID.yaml`) that passes the gate criteria in Section 6.6. The CLI refuses live mode without one. |
| P4 | **Everything replayable** | All inputs (ticks, bars, context snapshots, config hashes, model versions) and all outputs (signals, intents, risk decisions, orders, fills) are events with monotonic sequence numbers. Re-running the event log through the same code version gives identical decisions; a CI golden test checks this. |
| P5 | **Same code for backtest, paper and live** | Strategies depend only on Protocols: `Clock`, `DataFeed`, `BrokerAdapter`, `FeatureView`. No `if live:` branches in strategy code. |
| P6 | **Event sourcing** | State such as positions and PnL is a fold over the event log, so it is never mutated ad hoc. The broker's position book is reconciled against the folded state every 60 seconds and at end of day (EOD); any mismatch raises a `ReconciliationBreak` that halts new entries. |
| P7 | **Point-in-time correctness** | Every datum carries `event_time` (when it happened) and `available_time` (when *we* could have known it). Features may only read data with `available_time <= now`. This covers news, FII/DII flows (published after market close), bulk/block deals (published EOD) and option chain snapshots. |
| P8 | **Fail closed** | Stale ticks above a threshold, a lost WebSocket, an invalid access token or a reconciliation break all lead to no new entries. Existing positions are handled by a configured policy (hold with stop orders at the broker, or flatten). |
| P9 | **Costs are first-class** | Every backtest, paper fill and live fill passes through the same `CostModel` and `SlippageModel`. Nobody ever sees a gross-only PnL number in a report. |
| P10 | **Config as code, white-box by default** | Each strategy is a versioned YAML document plus code. Its parameters, rules and model versions are human-readable. This makes it auditable now and makes white-box classification easier later under SEBI rules. |

---

## 2. Layered architecture

```
                         ┌──────────────────────────── SLOW LANE (seconds–hours, async, non-deterministic, sandboxed) ───────────────────────────┐
                         │  News/Sentiment Agent   Macro/Global-Cues Agent   Regime Agent   Flows&BigPlayer Agent   Bull/Bear/Risk Debate (pre-mkt)│
                         │        │                      │                      │                 │                         │                    │
                         │        └──────────────► ContextSnapshot events (schema-validated, valid_until, confidence) ◄───────┘                    │
                         └───────────────────────────────────────────────┬─────────────────────────────────────────────────────────────────────────┘
                                                                         │ (read-only, latest valid; neutral fallback)
 ┌──────────────┐   ┌───────────────────┐   ┌──────────────────────┐    ▼     ┌─────────────────────┐   ┌──────────────────────┐   ┌──────────────────┐
 │ 1. INGESTION │──►│ 2. NORMALIZE/BUS  │──►│ 3. FEATURE ENGINE    │────────► │ 4. SIGNAL MODELS    │──►│ 5. ENSEMBLE / META   │──►│ 6. PORTFOLIO &   │
 │ Kite WS ticks│   │ schema validation │   │ incremental (online) │          │ LightGBM microstruct│   │ weighted, regime-    │   │    RISK KERNEL   │
 │ Kite REST    │   │ instrument master │   │ = batch (replay)     │          │ rule strategies     │   │ gated, meta-label    │   │ hard limits, kill│
 │ NSE EOD files│   │ clock/sequence    │   │ bars 1m/5m, OFI, VWAP│          │ (ORB, VWAP-rev, ...) │   │ (prob. of profit)    │   │ switch, sizing,  │
 │ option chain │   │ in-proc bus +     │   │ OI/IV/PCR, basis,    │          │ each emits Signal   │   │ emits TargetPosition │   │ DD breaker, VETO │
 │ news/RSS     │   │ Redis Streams     │   │ vol profile, corr    │          └─────────────────────┘   └──────────────────────┘   └────────┬─────────┘
 │ global cues  │   │ Event log (append)│   │ Feature store (PIT)  │                                                                       │ OrderIntent
 └──────────────┘   └───────────────────┘   └──────────────────────┘                                                                       ▼
                                                                                                                                  ┌───────────────────┐
 ┌───────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐   │ 7. EXECUTION      │
 │ 8. MONITORING / JOURNAL / DASHBOARD:  event log → Postgres projections → FastAPI → React dashboard; alerts (Telegram);     │◄──│ order manager,    │
 │    daily tear-sheet; trade journal with signal+context attribution; Prometheus metrics; reconciliation reports              │   │ rate limiter, algo│
 └───────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘   │ (limit/peg/IOC),  │
                                                                                                                                 │ BrokerAdapter:    │
                                                                                                                                 │ Kite | Paper | Sim│
                                                                                                                                 └───────────────────┘
```

### Layer responsibilities

**L1 Ingestion.** Adapters:
- `KiteTickerFeed`: WebSocket in `MODE_FULL` for depth on a small set of instruments, `MODE_QUOTE` for the rest. Connection limits per socket are **[VERIFY]**.
- `KiteHistoricalFeed`: REST, rate-limited.
- `NseEodFeed`: bhavcopy, F&O bhavcopy, bulk/block deals, FII/DII provisional data, participant-wise OI.
- `OptionChainSnapshotter`: builds the chain from subscribed option ticks plus instrument master, every 1 minute.
- `GlobalCuesFeed`: GIFT Nifty, ES/NQ futures, Brent, USDINR, DXY, from a data vendor or a delayed free source. Each is tagged with its latency class.
- `NewsFeed`: RSS, exchange announcements, a vendor API.

Every adapter emits raw events and nothing else.

**L2 Normalization and bus.** Normalization covers schema validation (pydantic at the boundary, msgspec structs internally for speed), instrument resolution (token to canonical `InstrumentId`, lot size, tick size, freeze quantity, expiry), timestamping and sequence numbering. It also writes every event to the **event log**. The in-process bus is an asyncio pub/sub; Redis Streams carries events across processes.

**L3 Feature engine.** Each feature is written once as an *incremental* operator (`update(event) -> value`). Batch features are produced by replaying history through the same operators, which removes train/serve skew by construction. Polars implementations exist only as *cross-checks* in tests. Feature families:
- **Microstructure:** order flow imbalance (OFI), depth imbalance, spread, trade sign, VWAP distance, realized volatility, volume z-score.
- **Derivatives:** futures basis and its z-score, OI change × price change (long build-up, short covering and so on), PCR, ATM IV, IV skew, max-pain distance, greeks exposure.
- **Cross-asset:** rolling correlation and beta to NIFTY, BANKNIFTY and USDINR, GIFT Nifty gap.
- **Big-player footprints:** volume profile POC/VAH/VAL, unusual volume, bulk/block deal flags (EOD, so next-day only), participant OI changes.
- **Context:** encoded LLM snapshots (`regime_id`, `news_risk`, `macro_bias`), all with point-in-time timestamps.

**L4 Signal models.** Each produces a `Signal` with direction, strength, horizon, expected return, confidence and model version. Three kinds:
- **Fast ML:** LightGBM classifiers or regressors on 1-minute features with a triple-barrier label. Inference is under 1 ms.
- **Rule-based:** opening range breakout (ORB), VWAP mean reversion, OI build-up momentum, gap fade. These are transparent baselines that ML must beat.
- **Context:** slow LLM-derived signals are *not* directional triggers. They feed L5 as gates and weights.

**L5 Ensemble/meta-model.** It combines signals per instrument using regime-conditioned weights fit offline. A **meta-labelling model** (a second LightGBM) estimates P(trade is profitable after costs | primary signal, features, context), and the trade is skipped if that probability is below a threshold. The output is a `TargetPosition` with a suggested size fraction.

**L6 Portfolio and risk kernel.** This layer converts targets into `OrderIntent`s and runs the `RiskCheck` chain. It owns sizing: volatility-targeted, then capped at fractional Kelly (≤ 0.25 Kelly, with a hard cap on % of capital at risk per trade), and rounded to lot size. It owns the kill switch and drawdown circuit breakers. Its decision is final.

**L7 Execution.** The order manager runs the order state machine, the rate limiter (token bucket below the broker limit, around 10 orders/sec **[VERIFY]**, configured at 5/sec for headroom) and idempotency keys (the broker `tag` field). Execution algorithms are passive limit, peg-to-touch with timeout then cross, IOC, and slicing for freeze quantity. A slippage model, and broker adapters for Kite, Paper and the backtest simulator, complete the layer.

**L8 Monitoring.** Projections of the event log into Postgres feed a live dashboard, the journal, alerting, metrics and the EOD report.

---

## 3. Multi-agent design

"Agent" here means an independently scheduled component with a typed input/output contract. Some agents are deterministic code and some are LLM-backed. **Deterministic agents own every decision path. LLM agents own interpretation of unstructured or slow information.**

### 3.1 Agent roster

| Agent | Type | Timescale | Consumes | Produces | Latency budget |
|---|---|---|---|---|---|
| **MarketDataAgent** | deterministic | tick | Kite WS | `Tick`, `DepthSnapshot` | < 5 ms ingest to bus |
| **BarBuilder** | deterministic | 1m / 5m | ticks | `Bar` (OHLCV, VWAP, buy/sell volume estimate) | < 10 ms after bar close |
| **OptionsChainAgent** | deterministic | 1m | option ticks, instrument master | `ChainSnapshot` (OI, IV via Black-76, greeks, PCR, max pain) | < 500 ms |
| **FeatureAgent** | deterministic | tick / 1m | bars, chain, context | `FeatureVector` | < 20 ms |
| **AlphaAgents** (one per strategy) | ML / rules | 1m / 5m | `FeatureVector` | `Signal` | < 10 ms each |
| **EnsembleAgent** | deterministic + ML | 1m | signals, context | `TargetPosition` | < 10 ms |
| **RiskKernel** | deterministic | per intent plus 1 s heartbeat | intents, portfolio state, limits, market state | `RiskDecision` (approve / resize / reject / HALT) | < 2 ms |
| **ExecutionAgent** | deterministic | event | approved intents, order updates | `Order`, `Fill` | broker round trip; the internal part is < 5 ms |
| **ReconcilerAgent** | deterministic | 60 s and EOD | broker positions/orders, folded state | `ReconciliationReport`, `ReconciliationBreak` | n/a |
| **NewsSentimentAgent** | LLM (cheap model for triage, stronger model for escalation) | event-driven, debounced 1–5 min | news items, filings, corporate actions | `NewsContext{instrument, event_type, sentiment[-1,1], severity, novelty, valid_until}` | 2–30 s (off path) |
| **MacroCuesAgent** | LLM + deterministic calculator | pre-open (08:30–09:10 IST), then every 15 min | GIFT Nifty, US futures, crude, USDINR, DXY, VIX, prior FII/DII | `MacroContext{gap_expectation, risk_on_off, notes}` | < 60 s |
| **RegimeAgent** | **deterministic first** (HMM or clustering on realized vol, trend, VIX, breadth); an LLM only narrates | 15 min | bars, VIX, breadth | `RegimeContext{regime_id, probs}` | < 1 s |
| **FlowsBigPlayerAgent** | deterministic computation + LLM summary | daily (EOD) / pre-open | bulk/block deals, participant OI, FII/DII, delivery % | `FlowContext{instrument_bias, notable_events}` | minutes |
| **ResearchDebate** (Bull, Bear, RiskManager, Judge) | LLM | **pre-open and once mid-day only** | all context objects plus the overnight tear-sheet | `DailyPlan{allowed_instruments, bias, size_multiplier ∈ [0, 1], do_not_trade_list, rationale}` | 2–5 min |
| **JournalCoachAgent** | LLM | post-close | event log, trades | human-readable review and hypotheses for research (never auto-applied) | n/a |

### 3.2 How LLM output enters the system

- Every LLM agent returns **schema-constrained JSON** via structured outputs. The orchestrator validates it again with pydantic and rejects malformed output, which means falling back to the neutral context.
- Every context object carries `produced_at`, `available_time`, `valid_until`, `model_id`, `prompt_hash`, `input_hash` and `confidence`. All of it is logged as an event so backtests can replay the *recorded* context exactly. Historical backtests can also regenerate context with the same prompt over archived news; the result is tagged `context_source=regenerated` because of look-ahead risk (Section 6.4).
- **LLM influence is bounded by construction.** Context can do three things:
  - multiply size by a factor in `[0, 1]`, so it can only *reduce* risk, never lever up;
  - add instruments to a do-not-trade list;
  - act as a feature input to models that were trained with that feature.

  It can never create an order on its own.

### 3.3 Disagreement resolution

1. **Between alpha signals (fast lane):** a regime-conditioned weighted vote. Weights come from rolling out-of-sample performance (an exponentially decayed information ratio per regime) and are refit weekly offline, not online. If opposing signals have similar strength, the net is near zero and no trade happens. A meta-labeller then filters the result.
2. **Between slow context agents:** take the most conservative value. If News flags high severity for an instrument while Macro says risk-on, the do-not-trade flag wins. Size multipliers combine by `min()`.
3. **Debate pattern (inspired by TradingAgents):** the Bull and Bear researchers each argue from the same evidence pack for N=2 rounds. The RiskManager LLM critiques both. The Judge produces the `DailyPlan`. The `size_multiplier` is then **clamped by deterministic rules**: for example, a VIX above its 90th percentile caps the multiplier at 0.5. The plan is advisory, bounded and logged.
4. **Final veto:** the RiskKernel. No agent output, however confident, bypasses `RiskCheck`. Risk decisions cannot be overridden from the dashboard during a session except by tightening.

### 3.4 Timescale summary

- **Tick:** ingest, depth features, stop/target monitoring, kill-switch heartbeat.
- **1 min:** bars, features, signals, ensemble, intents (the main decision clock).
- **5 min:** secondary strategies, chain-derived features.
- **15 min:** regime and macro refresh.
- **Event-driven:** news.
- **Daily:** debate plan, flows, model retrain checks, reconciliation, tear-sheet.

---

## 4. Tech stack (recommendations, with alternatives)

| Concern | Choice | Why | Alternatives considered |
|---|---|---|---|
| Language/runtime | Python 3.12, `asyncio`, `uv` for env/deps | One language for research and live; uv is fast and gives a reproducible lockfile | Poetry (slower), conda (heavy) |
| Broker SDK | `pykiteconnect` (KiteConnect REST + KiteTicker), wrapped behind `BrokerAdapter` | Official SDK | Direct HTTP; unnecessary |
| Internal schemas | `msgspec.Struct` (hot path), `pydantic v2` (config, LLM I/O, API boundary) | msgspec is roughly 10x faster to serialize; pydantic gives good validation errors | dataclasses only |
| Event bus | **In-process asyncio bus** for the trading kernel (single process = deterministic ordering); **Redis Streams** to fan out to dashboard and slow agents | Kafka and NATS are overkill for one user, while Redis is trivial in Docker | NATS JetStream (good later), ZeroMQ |
| Event log | Append-only **Arrow IPC/Parquet** segments per session (`data/events/YYYY-MM-DD/*.arrow`), plus copies of fills and orders in Postgres | Cheap, replayable, columnar, analysable with DuckDB | EventStoreDB (overkill) |
| Tick/bar storage | **Parquet partitioned by date/instrument plus DuckDB** for research. **TimescaleDB** (Postgres) for operational state, projections and recent bars for the dashboard | DuckDB on Parquet is the fastest path for a student on a laptop; Timescale handles relational and time-series needs in one DB | QuestDB, ClickHouse (both good, both one more thing to run) |
| Feature store | **Custom, code-defined** (`features/` registry with versioned feature sets, incremental operators, Parquet materialization keyed by `(instrument, ts, feature_set_version)`) | Feast and similar tools solve multi-team problems we don't have; *one implementation of each feature* is what matters | Feast (later, if SaaS) |
| ML | LightGBM (primary), scikit-learn (pipelines, calibration), `optuna` (tuning with purged CV), `mlflow` (local file backend) for experiment tracking and model registry | Gradient-boosted trees win on tabular microstructure features with small, noisy data; they are fast and interpretable with SHAP | XGBoost/CatBoost (fine). Deep learning (LSTM/Transformers) only after GBM baselines are exhausted |
| Research backtesting | **vectorbt** (open-source) plus polars for parameter sweeps and quick kills | Thousands of variants in seconds; good for falsifying ideas | backtesting.py (simpler, slower) |
| Validation backtesting | **Custom event-driven engine (`kernel/`)**, the same code as live | See the discussion below | nautilus_trader, backtrader (stale), zipline-reloaded (daily-bar oriented) |
| LLM | **Claude API via the official `anthropic` Python SDK.** `claude-opus-5-5` for the debate and judge, regime narration and escalations; `claude-haiku-5-5` for high-volume news triage. Structured outputs (`output_config.format`) for JSON, prompt caching for the stable system prompts and evidence templates, and the Message Batches API for overnight bulk re-scoring of archived news (lower cost) | Strong reasoning for slow layers; caching and batching keep costs low; structured output gives schema-safe integration | Local models via Ollama for offline sentiment (optional fallback) |
| Scheduling | **APScheduler** inside the orchestrator process (IST timezone, exchange calendar aware) for intraday jobs; Windows Task Scheduler or cron in WSL for pre-market start and EOD batch | Simple and in-process | Prefect/Dagster (later, for research pipelines) |
| Dashboard | **Phase 1–3: Streamlit** (read-only, fast to build). **Phase 4+: FastAPI + React (Vite, TypeScript, TanStack Query, lightweight-charts)** with WebSocket push | Streamlit gets you visibility in a day. The React app is the eventual product UI and uses your Node toolchain | Grafana for metrics (also run it) |
| Observability | `structlog` (JSON logs), Prometheus client plus Grafana, OpenTelemetry traces later | Standard and free | Loki for logs |
| Alerts | Telegram bot (kill switch, breaks, daily PnL) | Free and instant on phone | Email |
| Config | YAML plus pydantic-settings, layered: `base.yaml` → `env/{backtest,paper,live}.yaml` → strategy YAML. The config hash is logged in every event | Reproducibility | Hydra (more power than needed) |
| Secrets | Phase 0–4: `.env` (gitignored) plus the **Windows Credential Manager via `keyring`** for the Kite API secret; access token stored encrypted at rest and refreshed daily. Phase 6+: a cloud KMS or HashiCorp Vault | Never commit keys; the daily token is short-lived anyway | — |
| Containers | Docker Desktop with the **WSL2 backend**: Postgres/Timescale, Redis, Grafana, Prometheus, MLflow | These services run poorly or not at all natively on Windows | Native installs (avoid) |

### Backtester decision: custom vs nautilus_trader vs vectorbt

- **vectorbt** is a vectorized research tool, not an event simulator. It cannot faithfully model order state, partial fills, rate limits, risk checks, intraday auto square-off or LLM context arriving asynchronously. **Use it to kill ideas, never to promote them.**
- **nautilus_trader** is excellent: a Rust core, a true event-driven engine with backtest/live parity and nanosecond clocks. The costs for this project are:
  - there is no maintained Zerodha/Kite adapter, so you would write and maintain one against its adapter internals;
  - Indian specifics (lot/freeze quantity, MIS auto square-off, STT schedule, exchange circuit limits, weekly expiry calendars) need custom modelling anyway;
  - the learning curve is steep, and its abstractions change between releases;
  - debugging across the Rust/Cython boundary is hard for a student.
- **Custom**: a deliberately small (~3–5k LOC) event-driven kernel with a virtual clock, a priority queue of events, the Protocols in Section 5, a fill simulator (bar or tick based, with queue-position approximation for limit orders) and the cost model. You understand every line. It is replay-tested, and it *is* the live engine.

**Recommendation:** go custom, behind interfaces that are deliberately similar to nautilus concepts (Clock, DataEngine, ExecutionClient, Strategy, RiskEngine). Write ADR-0003 now, and revisit it at the end of Phase 3. If the kernel becomes a maintenance burden, migrate by writing a nautilus `ExecutionClient`/`DataClient` for Kite while reusing strategy logic.

---

## 5. Repository structure, module boundaries, interfaces and schemas

### 5.1 Monorepo layout

```
kite-quant/
├─ pyproject.toml              # uv workspace root; ruff, mypy, pytest config
├─ uv.lock
├─ docker/compose.yaml         # timescale, redis, grafana, prometheus, mlflow
├─ config/
│  ├─ base.yaml  env/{backtest,paper,live}.yaml
│  ├─ market_rules.yaml        # [VERIFY] lot sizes source, freeze qty, session times, rate limits
│  ├─ costs.yaml               # [VERIFY] STT/exchange/SEBI/stamp/GST/brokerage by segment, dated versions
│  └─ strategies/*.yaml        # white-box strategy configs
├─ docs/adr/0001-*.md          # architecture decision records
├─ packages/
│  ├─ core/        # schemas (msgspec), ids, enums, clock, event bus, event log, calendar (NSE holidays/expiries)
│  ├─ data/        # feeds: kite_ticker, kite_hist, nse_eod, option_chain, global_cues, news; instrument master
│  ├─ features/    # incremental operators, feature registry, materializer, PIT joins
│  ├─ models/      # training pipelines, labeling (triple barrier), purged CV, registry wrappers, inference
│  ├─ strategies/  # rule strategies + ML strategies implementing Strategy protocol
│  ├─ ensemble/    # weighting, meta-labeler
│  ├─ risk/        # pure, no I/O: checks, sizing, kill switch, breakers   (import-linted: no ML/LLM/network)
│  ├─ execution/   # order manager, rate limiter, algos, cost & slippage models
│  ├─ brokers/     # BrokerAdapter impls: kite/, paper/, sim/ (backtest)
│  ├─ agents/      # LLM agents: prompts/, schemas/, orchestrator, claude client wrapper, evals/
│  ├─ kernel/      # engine wiring: backtest runner, paper/live runner (same Engine class)
│  ├─ research/    # vectorbt sweeps, notebooks helpers, reports (tear sheets, DSR)
│  └─ api/         # FastAPI: read models, websocket push, control endpoints (tighten-only)
├─ apps/
│  ├─ dashboard-streamlit/
│  └─ web/                     # React + TS (Phase 4+)
├─ cli/kq.py                   # `kq login`, `kq backtest`, `kq paper`, `kq live`, `kq replay`, `kq kill`
├─ tests/{unit,property,replay,golden,integration}/
├─ data/  (gitignored)         # parquet lake, event logs, mlflow artifacts
└─ promotions/                 # signed paper→live promotion records
```

**Dependency rule (enforced with `import-linter`):** `core` ← `data`, `features`, `risk`, `execution` ← `strategies`, `ensemble` ← `kernel` ← `cli`/`api`. In addition:
- `risk` imports only `core`;
- `agents` may import `core` only and communicates exclusively through events;
- `brokers.kite` is the only module that imports `kiteconnect`.

### 5.2 Core schemas (msgspec, abridged)

```python
class Tick(Struct, frozen=True):
    instrument: InstrumentId; ts_exchange: int; ts_recv: int  # ns epoch
    ltp: Decimal; ltq: int; volume: int; oi: int | None
    bid: tuple[Level, ...]; ask: tuple[Level, ...]           # up to 5 levels in full mode
    seq: int

class Bar(Struct, frozen=True):
    instrument: InstrumentId; tf: Literal["1m","5m","15m","1d"]
    start: int; end: int; o: Decimal; h: Decimal; l: Decimal; c: Decimal
    volume: int; vwap: Decimal; buy_vol_est: int; sell_vol_est: int; oi: int | None
    available_time: int                                       # = end + build latency

class Signal(Struct, frozen=True):
    signal_id: str; strategy_id: str; model_version: str; instrument: InstrumentId
    ts: int; direction: Literal[-1,0,1]; strength: float      # [0,1]
    horizon_s: int; exp_return_bps: float; confidence: float
    features_ref: str                                         # hash of feature vector for audit

class OrderIntent(Struct, frozen=True):
    intent_id: str; source_signal_ids: tuple[str, ...]; instrument: InstrumentId
    side: Side; qty: int; product: Literal["MIS","NRML","CNC"]
    limit_price: Decimal | None; stop_loss: Decimal; take_profit: Decimal | None
    max_slippage_bps: float; time_in_force_s: int; exec_algo: str; ts: int

class RiskDecision(Struct, frozen=True):
    intent_id: str; verdict: Literal["APPROVE","RESIZE","REJECT","HALT"]
    approved_qty: int; reasons: tuple[str, ...]; limits_snapshot_hash: str

class Order(Struct):
    client_order_id: str; broker_order_id: str | None; intent_id: str
    instrument: InstrumentId; side: Side; qty: int; filled_qty: int
    order_type: Literal["LIMIT","MARKET","SL","SL-M"]; price: Decimal | None
    trigger: Decimal | None; status: OrderStatus; tag: str; ts_created: int; ts_updated: int

class Fill(Struct, frozen=True):
    fill_id: str; client_order_id: str; instrument: InstrumentId; side: Side
    qty: int; price: Decimal; ts: int; costs: CostBreakdown   # stt, exch, sebi, stamp, gst, brokerage

class Position(Struct):
    instrument: InstrumentId; qty: int; avg_price: Decimal
    realized_pnl_net: Decimal; unrealized_pnl: Decimal; opened_ts: int; strategy_id: str
```

Prices use `Decimal` at the order and fill boundary and `float64` inside features and models. Conversion is explicit and rounded to tick size.

### 5.3 Key interfaces (Protocols)

```python
class Clock(Protocol):
    def now_ns(self) -> int: ...
    def schedule(self, at_ns: int, cb: Callable[[], None]) -> Handle: ...

class DataFeed(Protocol):
    async def subscribe(self, instruments: Sequence[InstrumentId], mode: FeedMode) -> None: ...
    def events(self) -> AsyncIterator[Tick | Bar | ChainSnapshot]: ...
    @property
    def health(self) -> FeedHealth: ...          # last_tick_age, connected, gaps

class BrokerAdapter(Protocol):
    name: str
    async def connect(self, creds: BrokerCredentials) -> None: ...
    async def place_order(self, req: OrderRequest) -> BrokerAck: ...      # idempotent via client tag
    async def modify_order(self, broker_order_id: str, changes: OrderChanges) -> BrokerAck: ...
    async def cancel_order(self, broker_order_id: str) -> BrokerAck: ...
    async def positions(self) -> list[BrokerPosition]: ...
    async def orders(self) -> list[BrokerOrder]: ...
    async def margins(self) -> Margins: ...
    def order_updates(self) -> AsyncIterator[OrderUpdate]: ...           # postbacks / WS order updates
    def capabilities(self) -> BrokerCapabilities: ...                    # rate limits, order types, products

class Strategy(Protocol):
    strategy_id: str; version: str
    def required_features(self) -> FeatureSetSpec: ...
    def on_features(self, fv: FeatureVector, ctx: ContextView) -> Sequence[Signal]: ...
    def on_fill(self, fill: Fill) -> None: ...

class RiskCheck(Protocol):
    name: str
    def check(self, intent: OrderIntent, state: PortfolioState,
              market: MarketState, limits: RiskLimits) -> CheckResult: ...  # pure, no I/O

class ExecutionAlgo(Protocol):
    name: str
    def start(self, intent: OrderIntent, book: BookView) -> list[OrderAction]: ...
    def on_update(self, upd: OrderUpdate | Tick, now_ns: int) -> list[OrderAction]: ...

class CostModel(Protocol):
    def costs(self, instrument: InstrumentId, side: Side, qty: int,
              price: Decimal, product: str, trade_date: date) -> CostBreakdown: ...

class SlippageModel(Protocol):
    def expected_fill(self, order: Order, book: BookView, vol: float) -> FillEstimate: ...

class ContextAgent(Protocol):          # LLM side; runs in agents process
    agent_id: str; schedule: Schedule
    async def run(self, inputs: AgentInputs) -> ContextSnapshot: ...
```

### 5.4 Risk checks, executed in order with short-circuit on REJECT or HALT

1. `KillSwitchCheck`: manual, file-flag or Telegram command; also auto-trips on a reconciliation break or feed staleness.
2. `SessionCheck`: no entries before 09:20 or after a configurable cutoff such as 15:00. A flatten routine runs before the broker's MIS auto square-off time **[VERIFY]**.
3. `DailyLossCheck`: realized plus unrealized net PnL ≤ −X% of capital (start at 1%) leads to HALT for the day.
4. `DrawdownBreaker`: a rolling 5-day or 20-day drawdown above a threshold halves size; a larger threshold pauses the strategy until a manual review.
5. `PerTradeRiskCheck`: `(entry − stop) × qty ≤ 0.25–0.5% of capital`, and a stop must be present.
6. `ExposureCheck`: gross and net notional caps, per-instrument and per-sector caps, correlation-adjusted exposure.
7. `OrderSanityCheck`: price within ±N ticks of LTP and inside circuit bands, quantity ≤ freeze quantity, lot multiple, fat-finger notional cap.
8. `RateCheck`: orders per second and per day are below the configured fraction of the broker/SEBI threshold **[VERIFY]**.
9. `MarginCheck`: required margin < available × 0.8.
10. `KellyCapCheck`: size ≤ min(vol-target size, 0.25 × Kelly from the rolling out-of-sample edge estimate). It is never larger than the size the vol target suggests.
11. `LossStreakCheck`: N consecutive losses lead to a cooldown of M minutes.

---

## 6. Research and validation methodology

### 6.1 Labelling and targets
- Use **triple-barrier labels** (take-profit, stop and time barriers scaled by volatility) on 1-minute bars. Barriers are set *net of round-trip costs*, so a "win" must clear costs.
- Use **meta-labelling** for the second stage: the primary signal gives the side and the meta-model decides whether to trade.
- Use sample-uniqueness weights, because overlapping labels violate the i.i.d. assumption.

### 6.2 Cross-validation
- **Purged k-fold CV with an embargo** (López de Prado): purge training samples whose label windows overlap the test fold, and embargo about 1 trading day after each test fold.
- **Walk-forward** for final evaluation: rolling train windows of 6–12 months, test windows of 1 month, with retraining cadence matched to production (weekly or monthly).
- **Combinatorial purged CV (CPCV)** gives a *distribution* of out-of-sample Sharpe ratios rather than a single number.
- Reserve a **final holdout** of the most recent 3 months, touched once per strategy family. Log every time it is touched.

### 6.3 Realistic simulation
- **Cost model:** segment-specific and date-versioned (STT, exchange transaction charges, SEBI turnover fee, stamp duty on the buy side, GST on brokerage plus exchange charges, brokerage) **[VERIFY all rates; they changed in Oct 2024 and possibly in later budgets]**. Versioning by date matters because backtests across a rate change must apply the rate in force at the time.
- **Slippage model:**
  - Market orders cross the spread plus an impact term `k·σ·sqrt(qty/ADV_1m)`.
  - Limit orders fill only if price trades *through* the limit, or touches it with sufficient traded volume (a queue approximation).
  - Partial fills are modelled.
- **Latency model:** the decision happens at bar close plus feature latency plus 200–500 ms broker latency. Orders never fill at the close price of the bar that generated the signal.
- **Indian microstructure specifics:** price bands and circuits, MIS auto square-off, F&O ban-list days (no new positions), expiry-day behaviour, lot-size changes over history, and a holiday/special-session calendar.
- **Sensitivity analysis:** every promoted strategy must stay profitable at **1.5× costs and 2× slippage**. If it dies under that stress, it has no edge.

### 6.4 Bias guards
- **Look-ahead:** enforce the `available_time` discipline in the PIT join (P7). Unit tests inject "future poison" values and assert they never reach features. A *shift test* (features shifted +1 bar must degrade performance) is run as a sanity check.
- **LLM look-ahead:** LLMs have training-data knowledge of past market outcomes, so regenerated historical context can leak hindsight. Mitigations: (a) prefer *recorded live* context for evaluation; (b) for regenerated context, run outcome-blind prompts that contain only the article text and timestamp, never a price path; (c) measure context-feature value only on data after the model's training cutoff, or on paper-trading logs.
- **Survivorship:** keep historical F&O constituent lists and instrument masters by date, and use delisted or merged symbols in the universe on their historical dates.
- **Data snooping:** keep an experiment registry in MLflow that counts every variant tried, feeding the deflated Sharpe ratio (DSR).

### 6.5 Metrics (all net of costs)
- **Expectancy per trade** (₹ and in R-multiples): `E = p·avgWin − (1−p)·avgLoss`. This is the primary metric.
- Profit factor (target > 1.3 net), hit rate, avg win / avg loss, Sharpe and Sortino (daily returns), max drawdown and its duration, Calmar, turnover, cost/gross-PnL ratio (red flag if > 50%), capacity (PnL vs participation rate), and fill rate and slippage vs model.
- **Deflated Sharpe ratio** (Bailey & López de Prado) correcting for the number of trials, skew and kurtosis; require DSR > 0.95. Also report the Probabilistic Sharpe Ratio and the Probability of Backtest Overfitting from CPCV.

### 6.6 Promotion gates
- **Research → Paper:** walk-forward net Sharpe > 1.0, profit factor > 1.2, DSR > 0.95, survives the cost stress test, at least 300 out-of-sample trades, and no single month contributing more than 30% of PnL.
- **Paper → Live (tiny):** at least 30 trading days *and* at least 150 trades in paper; paper net expectancy within the 1σ band of the backtest expectancy; realized slippage ≤ 1.25× the model; zero unresolved reconciliation breaks; kill-switch drill passed; daily loss limit never breached due to a bug.
- **Live tiny → Live scaled:** 60 days at minimum size (1 lot or the smallest quantity), live vs paper divergence within tolerance, then size steps of at most 2× per month subject to the drawdown breaker.
- **Automatic demotion:** a rolling 20-day live expectancy below zero at the 90% confidence level, or a drawdown above 1.5× the backtest maximum, demotes the strategy to paper.

---

## 7. Phased roadmap (one student, roughly 10–15 hours/week)

| Phase | Deliverables | Exit criteria | Est. |
|---|---|---|---|
| **0. Foundations** | Repo skeleton, uv, ruff/mypy/pytest/pre-commit, CI, Docker compose (Timescale, Redis), `core` schemas, event log, NSE calendar, `kq login` (daily Kite login flow → token stored), instrument master download, ADRs 0001–0005 | `kq login` works; CI is green; a tick recorder captures a full session to Parquet for 5 days without gaps | 3–4 wks |
| **1. Data and replay** | Tick recorder (WS), BarBuilder, historical backfill (Kite historical, rate-limited), NSE EOD ingestors (bhavcopy, F&O, bulk/block, FII/DII, participant OI), data quality checks, replay feed | Replayed bars match Kite historical 1-minute bars within tolerance on ≥ 99.5% of bars; the gap report is clean | 4–5 wks |
| **2. Kernel and backtester** | Event engine, virtual clock, sim broker, cost model, slippage model, RiskKernel v1 (checks 1–9), two rule strategies (ORB and VWAP reversion), tear-sheet, golden backtests | Golden tests are deterministic, and the cost model matches the Zerodha contract-note breakup on 20 real sample trades | 5–6 wks |
| **3. Paper trading** | Paper broker on live ticks, order manager, rate limiter, reconciler (paper), Streamlit dashboard, Telegram alerts, kill switch, the journal | 20 consecutive sessions without a crash; replay of each paper session reproduces decisions exactly; ADR revisiting the backtester decision | 4–6 wks |
| **4. ML signals** | Feature engine (microstructure, derivatives, cross-asset), triple-barrier labels, purged CV, LightGBM alpha, meta-labeller, MLflow registry, ensemble v1, options chain snapshotter and chain features (as *features* for index futures trading, not options trading) | At least one ML strategy passes the Research → Paper gate and runs in paper; or a documented negative result with rule strategies kept as the baseline | 8–10 wks |
| **5. LLM context layer** | Agents process; NewsSentiment (Haiku triage, Opus escalation), MacroCues, Regime (deterministic HMM plus narration), Flows; debate DailyPlan; structured outputs and schema validation; prompt/version registry; an LLM eval set (labelled news → expected flags) | Context features show incremental out-of-sample value in paper (an A/B with context on vs off on size multipliers); LLM cost/day is tracked; a stale-context fallback is tested | 6–8 wks |
| **6. Live (tiny)** | Kite adapter for orders (postbacks/WS order updates, idempotent tags), live reconciliation, static-IP setup if required **[VERIFY: SEBI framework/broker requirements]**, FastAPI + React dashboard v1 | Paper → Live gate passed; 60 live days at minimum size; live/paper divergence report | 8+ wks, ongoing |
| **7+. Expansion** | Options strategies (defined-risk spreads first, never naked selling), futures basis/calendar trades, multi-broker adapters, Prefect pipelines | Separate gates per strategy family | — |
| **8+. Productisation** | Section 9 | Legal/compliance sign-off | — |

**Not built until later:** options strategies (Phase 7+), multi-user/SaaS (Phase 8+), any LLM in the execution path (never), deep learning models (only after GBM baselines plateau), HFT/sub-second strategies (the infrastructure and costs don't support them), and black-box distribution to others (requires RA registration **[VERIFY]**).

**Honest expectation setting:** pure 1-minute scalping in the cash segment is the hardest place to beat costs. Plan for the first strategy that survives to be a 5–15 minute holding-period index-futures strategy with context gating, not a sub-minute scalper.

---

## 8. Software engineering practices

- **Git workflow:** trunk-based. `main` is protected; short-lived `feat/*` branches merge via PR, even when working solo. Conventional Commits; tagged releases (`v0.3.0`). A live deployment is always a tagged commit, and the event log records the git SHA.
- **Testing pyramid:**
  - **Unit** (pytest): cost model against contract notes, bar builder, every risk check, order state machine.
  - **Property-based** (`hypothesis`):
    - risk invariants, e.g. "an approved quantity never exceeds any limit" and "a HALT is sticky for the session";
    - position folding equals the broker-style netting;
    - incremental feature == batch feature for random event streams;
    - rounding to tick and lot size.
  - **Replay/integration:** recorded sessions replayed through the full kernel; assert identical decisions and the same hash of the decision stream.
  - **Golden backtests:** a fixed dataset and config give a fixed tear-sheet. Any diff fails CI unless the golden file is explicitly updated in the PR with a justification.
  - **Contract tests** for `BrokerAdapter`: one suite run against Paper, Sim and (manually, in a sandbox account or with tiny orders) Kite.
  - **LLM evals:** a frozen set of labelled news and macro scenarios, scored on schema validity, flag accuracy and stability across reruns. They run nightly or on prompt changes, not on every PR, because of cost.
  - **Chaos drills:** kill the WebSocket, expire the token, inject a stale feed, inject a duplicate fill. The system must fail closed.
- **CI (GitHub Actions):** ruff (lint and format), mypy `--strict` on `core`, `risk` and `execution` (pyright in VS Code for the editor), import-linter, unit and property tests, replay and golden tests on a small fixture dataset, and `pip-audit`. A matrix of ubuntu-latest plus windows-latest catches path and line-ending issues.
- **Pre-commit:** ruff, ruff-format, mypy (changed files), `detect-secrets` or `gitleaks`, end-of-file fixer, and a check that blocks large data files.
- **Logging and observability:**
  - structlog JSON with `session_id`, `event_seq`, `strategy_id`, `intent_id` and `order_id` correlation keys.
  - Prometheus metrics: tick lag, bar latency, decision latency p50/p99, orders/sec, reject reasons, PnL, LLM latency/cost/failure rate.
  - Grafana dashboards, and alerts on tick lag above 3 s, reconciliation breaks and approaching the daily loss limit.
- **ADRs:** in `docs/adr/` (MADR template). Initial ADRs: 0001 event sourcing; 0002 LLM out of the hot path; 0003 custom kernel vs nautilus; 0004 storage (Parquet/DuckDB + Timescale); 0005 risk kernel purity; 0006 Claude model selection and cost budget.
- **Secrets:**
  - the Kite API key/secret live in `keyring` (Windows Credential Manager); the daily access token is encrypted at rest;
  - the Anthropic key is an environment variable from `.env` (gitignored);
  - never log tokens, and a structlog processor redacts them;
  - rotate the API secret if it is ever exposed.
- **Windows-specific notes:**
  - Run Timescale, Redis, Grafana and MLflow in **Docker Desktop with the WSL2 backend**.
  - Keep the repo and the Parquet lake on the **WSL2 ext4 filesystem** if the Python process runs in WSL. The DrvFs (`/mnt/d`) boundary is slow for many small files. Alternatively, run Python natively on Windows and only the services in Docker, and pick one consistently.
  - asyncio on Windows uses the Proactor loop. Do not use `uvloop`, which is Linux-only.
  - Disable sleep/hibernation during market hours, set Windows Update active hours, and sync time via NTP. Clock skew matters for latency metrics.
  - For live trading with static-IP requirements **[VERIFY]**, a small Linux VPS in Mumbai (AWS ap-south-1 or similar) with a static IP will likely replace the laptop at Phase 6. The Docker compose setup makes that move easy.
  - Set `PYTHONUTF8=1`, and use `pathlib` everywhere.

---

## 9. Productisation path and compliance architecture (LATER PHASE, Phase 8+)

> Nothing in this section is built before a single-user system has a live track record. Get legal advice on SEBI's algo framework, RA/IA regulations and broker empanelment before you have a single external user. **[VERIFY all regulatory specifics.]**

**Regulatory posture to design for:**
- Under the 2025 retail algo framework, algos are routed through the broker's API with broker oversight. Algos above an orders-per-second threshold need exchange registration and an algo ID, and static IP whitelisting applies **[VERIFY]**.
- Providers of *black-box* algos (logic not disclosed to the user) must be SEBI-registered Research Analysts and must maintain research reports. *White-box* algos (logic fully disclosed and replicable) have lighter obligations **[VERIFY]**.
- Algo providers are expected to be **empanelled with brokers/exchanges** **[VERIFY]**.

**Architecture choices that keep options open:**
1. **White-box by default.** Strategies are declarative YAML plus open code. The product lets each user see, configure and own their parameters. The product is a tool or platform the user operates, not a signal service.
2. **Multi-tenant boundary:**
   - a `tenant_id` on every event and table, with Postgres row-level security;
   - a per-tenant event log and encryption keys;
   - per-tenant RiskKernel instances with *platform-imposed floor limits* that a user can tighten but not loosen.
3. **Per-user broker credentials:** OAuth-style broker login per user (Kite's login flow redirects with a request token). Access tokens are stored encrypted with per-tenant data keys (envelope encryption via KMS), scoped and expired daily. The platform never stores user passwords or TOTP seeds.
4. **BrokerAdapter registry:** Zerodha first; Upstox, Angel, Dhan and Fyers via the same Protocol and the same contract test suite.
5. **Execution topology:** orders originate from infrastructure whose static IPs are registered with each user's broker as required **[VERIFY]**. Use a per-tenant or pooled egress strategy that matches broker rules. Rate limits apply both per user and globally.
6. **Audit logs:** an immutable, append-only, hash-chained audit trail of every config change, strategy version, signal, risk decision, order and user action, plus algo/strategy IDs and order tags per exchange requirements. The retention period follows regulation **[VERIFY]**; plan for at least 5 years. The existing event-sourced design already provides most of this.
7. **LLM in a multi-user setting:** context agents run once, centrally, per market, not per user, to control cost. Their output is shared market context. Per-user personalisation happens only in deterministic layers. Any LLM-generated text shown to users is labelled as informational and is not advice.
8. **Ops for SaaS:** a move to managed Postgres, NATS JetStream or Kafka if fan-out demands it, Kubernetes or ECS, SOC2-style controls, incident runbooks, a status page, and per-tenant kill switches plus a global kill switch.

---

## Appendix A: Daily operating timeline (IST)

- **07:45** `kq login` (manual Kite login + TOTP, which the daily token requires; do not automate around it in a way that breaches broker terms **[VERIFY]**). Then download the instrument master, run health checks and confirm the risk limits are loaded.
- **08:30–09:10** MacroCues, Flows and the debate produce the `DailyPlan`; the human reviews it in the dashboard (it is advisory).
- **09:15** Feeds go live. The engine observes only until 09:20 or later, then trading runs on the 1-minute decision clock.
- **Every 15 minutes:** regime/macro refresh. **Continuously:** news. **Every 60 s:** reconciliation.
- **~15:00 to the cutoff:** no new entries; the flatten routine runs before the broker auto square-off **[VERIFY]**.
- **15:45+** EOD reconciliation against the contract note, tear-sheet, JournalCoach review, data archival, nightly LLM evals and batch rescoring, and the retrain check (weekly).

## Appendix B: First five ADR titles to write this week

1. ADR-0001: Event-sourced core with an append-only Arrow log
2. ADR-0002: LLMs restricted to bounded, schema-validated context; risk-reducing only
3. ADR-0003: Custom event-driven kernel; vectorbt for research; nautilus revisited at Phase 3
4. ADR-0004: Parquet + DuckDB research lake; TimescaleDB for operational state
5. ADR-0005: Risk kernel is pure, import-isolated and has final veto

---

### Critical files for implementation

The project directory `d:\claude-trading` is currently empty, so these are the files to create first, in this order:

- d:\claude-trading\packages\core\schemas.py (Tick, Bar, Signal, OrderIntent, RiskDecision, Order, Fill, Position)
- d:\claude-trading\packages\brokers\base.py (the BrokerAdapter, DataFeed, Clock, CostModel and SlippageModel Protocols)
- d:\claude-trading\packages\risk\kernel.py (the RiskCheck chain, kill switch and sizing; pure, no I/O)
- d:\claude-trading\packages\kernel\engine.py (one Engine class shared by backtest, paper and live)
- d:\claude-trading\config\costs.yaml and d:\claude-trading\config\market_rules.yaml (the [VERIFY] numbers, versioned by date)