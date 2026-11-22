# 07: System guide (full pipeline, architecture, tools), technical + plain English

Each section has a **plain-English** explanation (🟢) and a **technical** explanation (🔧).

---

## 1. What the system is

🟢 **Plain English:** A program that watches NIFTY prices, decides when a trade *might* be worth taking, checks that decision against strict safety rules, and records what *would* have happened. For now it never sends real orders. It's like a flight simulator for trading: same controls, no real plane.

🔧 **Technical:** An event-driven trading engine in Python 3.12. One `Engine` class serves backtest (historical bars), paper (live Kite ticks or replayed ticks) and later live trading. Only the data feed and the broker adapter are swapped. A pure, deterministic risk kernel has final veto over every order. Every event is written to an append-only JSONL log.

---

## 2. The pipeline (what happens to one price update)

```
 ZERODHA KITE                         YOUR LAPTOP (kitequant)
 ────────────                         ─────────────────────────────────────────────────────────────
 WebSocket ticks ──► KiteTickStream ──► Tick ──► SimBroker (fills resting stops/targets on every tick)
 (live prices)       brokers/kite.py      │            │
                                          │            ▼ fills ──► Portfolio (PnL net of every charge)
                                          ▼
                                   TickBarBuilder ──► 1-minute bar
                                   data/bars.py             │
                                                            ▼
                                   Engine._safety():  kill switch? daily loss? 15:10 flatten?
                                   engine.py                │ (if unsafe: flatten everything, stop)
                                                            ▼
                                   BarAggregator ──► 15-minute "decision" bar
                                                            │
                                                            ▼
                                   Strategy (e.g. ORB) ──► Signal  "go long, stop X, target Y"
                                   strategies/                │
                                                            ▼
                                   OrderIntent (lot size, stop, target)
                                                            │
                                                            ▼
                                   RiskKernel.evaluate() ──► APPROVE / RESIZE / REJECT / HALT
                                   risk.py  (pure rules, final veto)
                                                            │ approved only
                                                            ▼
                                   SimBroker.submit() ──► fills at the NEXT price (+ slippage)
                                   execution/sim_broker.py   + resting stop-loss placed immediately
                                                            │
                                   EventLog (every step) ◄──┘──► status.json ──► Dashboard
                                   core/eventlog.py                              apps/dashboard.py
```

🟢 **Plain English, step by step:**
1. **Prices arrive** from Zerodha several times a second.
2. Each price is checked against your **open stop-loss and target**. If either is hit, the trade closes.
3. Prices are grouped into **1-minute candles**, then **15-minute candles**.
4. **Safety check** on every candle: Is the kill switch on? Have we lost too much today? Is it past 15:10? If any of these is true, close everything and stop.
5. Every 15 minutes the **strategy** looks at the chart and may say "buy here, stop-loss there, target there."
6. The **risk manager** (strict rules, no AI) checks that idea against every limit:
   - Is the risk at most 1% of capital?
   - Is there a stop-loss?
   - Will the target pay at least 3× the charges?
   - Is it inside trading hours?
   - Are we under the order and position limits?

   It can approve, shrink or reject the trade.
7. Approved trades are **filled at the next price, not the current one**, with some slippage. This keeps the simulation honest.
8. **Every Zerodha charge** (brokerage, STT, exchange, SEBI, stamp duty, GST) is subtracted from the fill.
9. Everything is **logged**, and the dashboard shows it live.

---

## 3. Code structure (where each piece lives)

```
d:\claude-trading\
├─ config\                    ← all numbers live here, never in code
│  ├─ costs.yaml              Zerodha + tax rates, dated (pre/post 1-Apr-2026 STT)
│  ├─ market_rules.yaml       session times, lot/tick/freeze sizes, broker limits
│  └─ risk.yaml               capital, loss limits, risk per trade, edge-to-cost
├─ src\kitequant\
│  ├─ core\
│  │  ├─ types.py             data shapes: Bar, Tick, Signal, OrderIntent, Fill, Trade…
│  │  ├─ timeutil.py          Indian time (IST) helpers
│  │  └─ eventlog.py          append-only JSONL audit log
│  ├─ config.py               loads the YAML files; limits can only be tightened
│  ├─ costs.py                charges calculator (₹1,003 per NIFTY futures round trip)
│  ├─ risk.py                 RISK KERNEL: pure rules, final veto
│  ├─ portfolio.py            positions, PnL net of costs, drawdown, weekly PnL
│  ├─ engine.py               ENGINE: one class for backtest + paper (+ live later)
│  ├─ execution\sim_broker.py simulated fills, slippage, resting stops
│  ├─ strategies\
│  │  ├─ base.py              the Strategy interface
│  │  ├─ orb.py               Opening Range Breakout
│  │  └─ baselines.py         Random entry + moving-average cross (benchmarks)
│  ├─ data\
│  │  ├─ bars.py              CSV I/O, resampling, tick→bar builder
│  │  └─ synthetic.py         fake no-edge data for testing
│  ├─ metrics.py              expectancy, profit factor, Sharpe, drawdown, PSR, Deflated Sharpe
│  ├─ backtest.py             runs backtests + random baselines, prints the verdict
│  ├─ paper.py                paper session: live/replayed ticks, tick recorder, status.json
│  ├─ brokers\kite.py         Zerodha: login, instruments, rollover, history, live ticks (NO orders)
│  ├─ watchdog.py             independent "second pair of eyes" rules (runner comes in Phase 6)
│  ├─ safety.py               kill switch file (runs/KILL)
│  └─ cli.py                  the `kq` command
├─ apps\dashboard.py          Streamlit live status page + kill button
├─ tests\                     46 automated tests
├─ docs\                      plans, research, decisions (ADRs), guides (this file)
├─ data\    (gitignored)      downloaded bars, recorded ticks
└─ runs\    (gitignored)      event logs, status.json, KILL flag
```

**Dependency rule:** `risk.py` imports nothing that does I/O, ML or AI. Strategies never see the broker. Only `brokers/kite.py` talks to Zerodha.

---

## 4. Libraries and tools

| Tool | 🟢 What it is for, in plain words | 🔧 Technical role |
|---|---|---|
| **Python 3.12** | The programming language | Runtime. `asyncio`-free, single-threaded engine for determinism |
| **uv** | Installs everything with one command | Package/env manager, lockfile `uv.lock` |
| **kiteconnect** (official Zerodha SDK) | Talks to Zerodha | REST (login, instruments, history) + `KiteTicker` WebSocket |
| **PyYAML** | Reads the settings files | Config loading |
| **pytest** | Runs the automatic checks | Unit/integration tests (46) |
| **hypothesis** | Throws thousands of random cases at the risk rules | Property-based testing of risk invariants |
| **ruff** | Keeps the code tidy, catches mistakes | Linter + formatter |
| **mypy (strict)** | Catches type mistakes before running | Static type checker |
| **pre-commit + gitleaks** | Stops secrets being committed | Git hooks |
| **GitHub Actions** | Runs the checks automatically online | CI on Ubuntu + Windows |
| **Streamlit** | The live web dashboard | `apps/dashboard.py` (optional extra) |
| **git** | Saves every version of the code | Version control |
| Python standard library | Maths and statistics | `statistics.NormalDist` for PSR/DSR, `csv`, `json`, `dataclasses` |

**Deliberately not used yet:** pandas, numpy, ML libraries (LightGBM arrives in Phase 4), databases (CSV files are enough for now), LLM/Claude API (Phase 5, shadow mode only).

---

## 5. Safety design: the layers that protect your money

| Layer | 🟢 Plain English | 🔧 Where |
|---|---|---|
| Paper only | No order code exists yet | `brokers/kite.py` has no `place_order` |
| Risk kernel | A strict rule-checker with final say on every trade | `risk.py` |
| Stop-loss always | Every trade has an exit price from the first second | `SimBroker.brackets` |
| Daily limit | Lose 2% today → stop for the day | `daily_loss_breached` + sticky `halted` |
| Weekly limit | Lose 5% this week → no new trades this week | `week_net_pnl` |
| Drawdown limit | Down 15% from the peak → strategy retired | `drawdown_pct` |
| Edge vs cost | Skip trades whose target can't pay 3× the charges | `EdgeToCost` in `risk.py` |
| Time rules | No entries before 09:30 or after 14:45; close all at 15:10 | `market_rules.yaml` |
| Kill switch | One command closes everything and blocks trading | `kq kill`, `runs/KILL` |
| Watchdog | A separate program that double-checks the broker's real positions | `watchdog.py` (runner in Phase 6) |
| Limits only tighten | Rules can be made stricter while running, never looser | `RiskLimits.tightened()` |
| Rollover | Never trade a contract in its last 3 days | `pick_future()` |

---

## 6. How we know a strategy is good (the gate)

🟢 **Plain English:** A strategy has to show it beats **luck** and **charges**, over many trades, before it gets paper time. It has to show the same in paper trading before it gets any real money.

🔧 **Technical:**

**Research gate (`backtest.py: gate_verdict`):**
- at least 300 trades
- expectancy above 0 after costs
- profit factor at least 1.2
- beats at least 95% of 100–200 random-entry runs
- Deflated Sharpe at least 0.95
- survives 2× slippage (`--stress`)

**Paper gate:**
- at least 30 days and at least 150 trades
- results consistent with the backtest
- zero incidents

**Live gate:** static-IP VPS, live adapter plus watchdog runner, Stage A (₹25k) before Stage B (1 lot).

---

## 7. Results so far (22 Nov 2026)

| Test | Data | Trades | Net | Charges | Verdict |
|---|---|---|---|---|---|
| ORB | synthetic, 250 days | 241 | ₹−2.71L (→ capped at 15% DD after fix) | ₹2.72L | FAIL (expected) |
| ORB | **real NIFTY index, 2 years** | 473 | **₹−3.59L** | ₹2.91L | **FAIL** (57th pct vs random) |
| MA cross | real NIFTY index, 2 years | 517 | ₹−3.44L | ₹3.16L | FAIL |
| ORB | real NIFTY Dec futures, 36 days | 34 | ₹−10.2k (gross **+₹21k**) | ₹31.3k | FAIL (charges flipped it) |
| Paper replay vs backtest | same 36 days | 34 vs 34 | ₹−10.4k vs ₹−10.2k | equal | ✅ engine consistent |

**Meaning:** the *system* works. These two simple *strategies* don't beat charges. That's the expected first result. The next job is finding a real edge (Phase 4), not going live.

---

## 8. Command cheat-sheet

| Command | What it does |
|---|---|
| `uv run kq login` | Daily Zerodha login (after 06:00) |
| `uv run kq doctor` | Read-only health check of the whole Zerodha connection |
| `uv run kq costs --price 26000` | Charges for one trade |
| `uv run kq fetch --symbol NIFTY-FUT --days 730 --index-proxy` | Download 2 years of minute data |
| `uv run kq backtest --data FILE --research --baselines 200 --stress` | Test a strategy honestly |
| `uv run kq paper` | Live paper trading (market hours) |
| `uv run kq paper --replay FILE` | Paper engine on old data (any time) |
| `uv run streamlit run apps/dashboard.py` | Live dashboard |
| `uv run kq kill` / `uv run kq unkill` | Emergency stop / re-arm |
| `uv run pytest` | Run all 46 tests |


---

## 9. Update: control panel and ML filter (plan v2, see docs/09)

🟢 **Plain English:**
- You now set your choices in **`config/profile.yaml`** or the dashboard **Settings** tab: instrument, capital, strategy, timeframe, risk %, loss stops, trades per day, ML filter.
- Unsafe values are refused. For example, risk per trade is capped at 2% and the daily stop at 5%.
- The new **ML filter** scores each trade idea from 0 to 1 ("how likely is this to win after charges?") and can skip low-scoring ones.

🔧 **Technical:**
- `profile.py`: `Profile` dataclass, `GUARDRAILS`, `validate()`, `risk_limits()`. `cli.resolve_profile()` merges profile and flags (strict in paper, warn-only in research).
- `ml/features.py`: `FeatureTracker`, 15 point-in-time features.
- `ml/meta.py`: `RecordingStrategy`, `MetaModel` (LightGBM, small trees, L2), `MetaFilterStrategy`.
- `ml/winrate.py`: monthly expanding walk-forward and threshold table.
- New strategy `strategies/vwap.py`. New libraries: **lightgbm, numpy** (scipy pulled in).

| New command | What it does |
|---|---|
| `uv run kq winrate --data FILE --strategy orb --rr 1` | Out-of-sample win-rate vs confidence table |
| `uv run kq winrate ... --save models/meta_orb.txt` | Also save the final model |
| `uv run kq paper --profile FILE` | Paper trading with a specific profile |
