# 03: Agent debate and final decisions

Four agents worked on this plan:

| Agent | Role |
|---|---|
| **Researcher** | Verified the ecosystem and market facts ([04-research-ecosystem.md](04-research-ecosystem.md)) |
| **Architect** | Designed the system ([02-architecture.md](02-architecture.md)) |
| **Skeptic** | Red-teamed every assumption ([01-reality-check.md](01-reality-check.md)) |
| **Lead** (main session) | Ran the debate and wrote up the decisions |

The Skeptic raised 9 challenges and the Architect answered each one. **If this document conflicts with 02-architecture.md, this document wins.**

## Debate summary

| # | Skeptic's challenge | Architect's verdict | Decision |
|---|---|---|---|
| 1 | 1-minute index-futures scalping costs about 14–15 points per round trip against a typical move of about 10 points | **Conceded** | Trade decisions run on a **15-minute clock** (holds of 1 hour to 1 day), plus a **daily-bar positional futures** family. 1-minute and tick data are used for features and execution timing only. **Option-buying scalps are permanently out of scope.** Primary instruments: NIFTY futures, then BANKNIFTY futures. |
| 2 | Every strategy has losing regimes. Where is the evidence that regime detection works? | **Amended** | Each strategy YAML declares `eligible_regimes`. A simple regime model (VIX percentile, realised-vol percentile, trend efficiency, gap) fits on an expanding window only. A regime gate must improve out-of-sample net expectancy in **at least 60% of walk-forward folds**, otherwise it is removed. Backstop: the drawdown breaker plus a rolling 20-trade expectancy test that **halves size, then demotes the strategy to paper**. |
| 3 | LLM look-ahead: the model's weights already know past outcomes | **Conceded** | Historical LLM backtests are **barred from every promotion decision**. Forward-only protocol: pre-registered hypothesis → frozen model, prompt and schema → shadow mode (logged, not applied) → daily counterfactual replay → **at least 60 trading days and at least 100 affected decisions**, p < 0.1 by block bootstrap. Any version change resets the clock. **Shadow logging starts in Phase 3** so this clock starts early. |
| 4 | What happens to an open position if the WebSocket drops, the token expires or Zerodha is down? | **Conceded** | **Invariant: a broker-side SL-limit (or GTT for NRML) within 2 seconds of every fill.** If that fails, flatten and HALT. The reconciler checks every 60 seconds that no position is unprotected. If the WebSocket drops: no new entries, poll via REST, then a controlled exit after 5 minutes. Intraday trades never hold overnight. An outage runbook covers exiting through the Kite app. Positional trades are sized for a 3-sigma overnight gap. |
| 5 | What stops a runaway order loop? | **Conceded** | An independent **watchdog** process, under 500 lines, that reads broker truth through REST every 5 seconds. It trips when orders per minute, position size or broker MTM cross a limit, when the heartbeat is older than 10 seconds, or after 3 or more consecutive rejects. It then cancels all orders, flattens, sets a sticky KILL flag and sends a Telegram alert. Only a manual CLI command re-arms it. A hard token bucket (2 orders/sec) and a daily order cap are compiled into `brokers.kite`. |
| 6 | LLM cost and fallback | **Specified** | About **$2.5–3 per day** (Haiku for news triage, Opus for escalations and the debate), with prompt caching and the Batches API overnight. **Hard caps: $5 per day and $80 per month.** Fallback: neutral context, size × 0.75, and deterministic do-not-trade rules. **Every strategy must pass its gates with LLMs switched off.** |
| 7 | Capital limits | **Accepted, with an amendment** | **Stage A** (₹25k, 1–5 shares of cash equity, 20 sessions): tests the plumbing only. **Stage B** (1 lot, money you can afford to lose entirely; about ₹2–3L is the realistic margin for 1 NIFTY futures lot): loss limits of **2% daily, 5% weekly and 15% total drawdown, after which the strategy retires to research**, and at most 1% risk per trade. Defined risk only. **Naked option selling is never allowed.** |
| 8 | What baseline must the strategy beat? | **Specified** | ① Do-nothing (Deflated Sharpe > 0.95). ② **Random entry** with the same frequency and stops, run 1,000 times: the strategy must beat the 95th percentile. ③ A simple MA-crossover or opening-range-breakout rule. ④ Buy-and-hold NIFTYBEES, risk-adjusted. **If none is beaten, nothing goes live**, by pre-committed policy. |
| 9 | Where does it run, and is the timeline realistic? | **Conceded** | Development and paper trading run on the laptop. **Live trading runs only on a static-IP Mumbai VPS** (AWS ap-south-1 with an Elastic IP, about ₹1–2k per month) with the IP registered with Kite. Login stays manual and daily. **No market orders.** Every order carries the algo ID and tag. **Timeline: 14–20 months to Stage B**, with an MVP at about month 6. |

## Final decisions (these bind the implementation)

1. **Goal:** positive after-cost expectancy with bounded drawdown. Accuracy targets and profit promises are never stated.
2. **Timeframes:** a 15-minute decision clock and daily positional trades. 1-minute and tick data are for features and execution only.
3. **Instruments:**
   - **Phase 2–6:** NIFTY futures (then BANKNIFTY), plus cash equity for plumbing tests.
   - **Phase 7+:** options as defined-risk debit or credit spreads only.
4. **`EdgeToCostCheck`:** expected gross move must be at least 3× the round-trip cost. Triple-barrier labels use barriers of at least 3× cost.
5. **Risk:** a pure, deterministic risk kernel with final veto, plus an independent watchdog, plus a mandatory resting stop-loss.
6. **LLMs:**
   - Context and risk reduction only. Bounded output (size × [0, 1], a do-not-trade list, features).
   - Validated forward only.
   - Cheap, capped and optional.
7. **ML:**
   - LightGBM and logistic baselines with meta-labelling on top of rule strategies.
   - Purged CV, walk-forward, Deflated Sharpe and PBO, with every trial logged.
   - Deep learning only if it beats the baselines out of sample.
8. **One engine** for backtest, paper and live. Event-sourced and replayable.
9. **Compliance:** personal use only, white-box, own account, static IP, algo ID, manual daily 2FA. **Distribution needs legal advice and SEBI/broker routes first.**
10. **Honesty clause:** a documented "no edge" result counts as success.

## ADRs to write in Phase 0 (in `docs/adr/`)

| ADR | Decision |
|---|---|
| 0001 | Event-sourced core with an append-only Arrow/Parquet log |
| 0002 | LLMs restricted to bounded, schema-validated, risk-reducing context |
| 0003 | Custom event-driven kernel; vectorbt for research only; nautilus_trader revisited at Phase 3 |
| 0004 | Parquet + DuckDB research lake; SQLite or Postgres for operational state |
| 0005 | Pure risk kernel with final veto, enforced by import-linter |
| 0006 | Claude model selection and cost budget |
| 0007 | Decision timeframe and edge-to-cost rule |
| 0008 | Watchdog and the resting-SL invariant |
| 0009 | LLM forward-validation protocol |
| 0010 | Micro-live capital policy |
