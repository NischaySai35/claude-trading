# TODO / progress tracker

Status: `[x]` done, `[~]` partly done, `[ ]` not started. The phases and their gates are in [docs/05-roadmap.md](docs/05-roadmap.md).
How to run everything: [docs/06-getting-started.md](docs/06-getting-started.md)

## Phase 0: Foundations
- [x] git init, .gitignore, pyproject (uv), ruff, mypy --strict, pytest, hypothesis, pre-commit config
- [x] GitHub Actions CI (Ubuntu + Windows)
- [x] ADRs 0001–0010 (`docs/adr/`)
- [x] `config/costs.yaml` (dated versions incl. Apr-2026 STT), `market_rules.yaml`, `risk.yaml`
- [x] Core types, IST time helpers, config loader, JSONL event log
- [ ] NSE holiday calendar (currently weekdays only)

## Phase 1: Data
- [x] CSV bar I/O, validation, resampler, incremental `BarAggregator`
- [x] Synthetic no-edge data generator
- [x] Tick → 1m bar builder
- [x] `kq fetch` Kite historical (chunked, rate-limited, index-proxy option)
- [x] Tick recorder during paper sessions (`data/ticks/`)
- [ ] Parquet + DuckDB storage; NSE EOD ingestors (bhavcopy, FII/DII, OI, ban list)
- [ ] Data-quality / gap report; check replayed bars against Kite history

## Phase 2: Kernel, backtester, risk
- [x] Cost model + tests vs worked examples (fut ≈ ₹1,003, opt ≈ ₹70, eq ≈ ₹83)
- [x] Risk kernel: kill switch, session window, daily-loss HALT (sticky), weekly loss, max-DD retirement, stop required, per-trade risk sizing, exposure, lots/freeze, fat-finger, rate caps, loss-streak cooldown, **edge-to-cost ≥ 3×**
- [x] Property-based tests: approved qty never breaks limits
- [x] Portfolio accounting (net of costs; reconciles with trades)
- [x] Sim broker: next-bar fills, slippage, resting SL/target, stop-first, gap fills
- [x] Engine shared by backtest + paper; EOD flatten; deterministic
- [x] Strategies: ORB; baselines: random entry, MA cross
- [x] Metrics: expectancy, PF, Sharpe, max DD, PSR, Deflated Sharpe; random-baseline percentile; gate verdict
- [ ] VWAP mean-reversion strategy; walk-forward splitter; purged k-fold CV; PBO (CSCV)
- [ ] Contract-note check: 20 real Zerodha contract notes vs the cost model (**needs your notes**)

## Phase 3: Paper trading
- [x] `kq login` (manual daily, token stored outside the repo, 06:00 expiry rule)
- [x] Kite live tick stream (KiteTicker → queue → engine), heartbeats
- [x] Paper session + `kq paper` (live or `--replay`), status.json, event log
- [x] Kill switch file + `kq kill` / `kq unkill`
- [x] Watchdog decision logic (pure, tested)
- [x] Streamlit dashboard (read-only + kill button)
- [x] Kite Connect app + `.env` + `kq login` + `kq doctor` (all checks passed 2026-11-22)
- [x] Futures rollover (skip contracts within 3 days of expiry)
- [x] Real-data backtests: ORB and MA-cross FAIL on 2y NIFTY (docs/07 §7); paper replay matches backtest
- [x] **First live-market paper session: Mon 2026-11-23** (brain +Rs 2,254 live; full-day replay negative; docs/14)
- [ ] Telegram alerts
- [x] Reconnect/stale-feed handling test under real disconnects (real outage 13:45-13:55 on 23 Nov: all feeds auto-reconnected)
- [ ] LLM shadow logging (news/macro); logged only, never applied

## Plan v2 (docs/09): control panel + win-rate route
- [x] `config/profile.yaml` + guardrails + CLI integration (flags override)
- [x] Dashboard Settings tab (validated, applies next session)
- [x] max_trades_per_day; equity sizing by shares
- [x] VWAP mean-reversion strategy
- [x] FeatureTracker + LightGBM meta-labeller + MetaFilterStrategy
- [x] `kq winrate` walk-forward study; result: filter helps (+8pp win rate) but no edge after charges; 80% not reached
- [ ] Daily/positional futures strategy (bigger moves vs charges)
- [ ] Extra data: India VIX, futures OI/basis, FII/DII, GIFT Nifty, USDINR, crude, event calendar
- [ ] Liquid stocks universe + fetch/backtest
- [ ] Re-run winrate as paper data accumulates

## AI brain + options (docs/10)
- [x] Brain: point-in-time context, 7-agent Claude debate (structured outputs, caching, fallback), clamp, budget
- [x] Brain runner in paper (off / shadow / apply); engine ContextGate (only shrinks/blocks)
- [x] Options: Black-76, IV, live chain (PCR, max pain, OI walls), defined-risk payoff + probabilities
- [x] `kq brain`, `kq chain`, `kq option-idea`; profile `brain:` settings
- [ ] (PARKED by user: cost) Claude brain shadow mode; cheaper option later = once-daily Haiku brief
- [ ] News feed (NSE announcements, event calendar), global cues, FII/DII for the brain
- [ ] Brain memory/journal; auto-price the judge's options idea and log EV
- [ ] Record option chain every 5 min during paper sessions

## Free smartness (docs/11)
- [x] `kq bench` pipeline speeds (full decision ~50 µs)
- [x] Regime detector + RegimeFilterStrategy; `kq regime` live (Mon 23 Nov: TREND_UP)
- [x] Positional holding mode in engine/risk; daily bars stamped 09:15
- [x] DailyTrend + RandomDaily baseline; 10y NIFTY/VIX daily data; `kq daily` harness
- [x] Result: regime-gated long-only positive in both halves (PF 2.55 / 1.78) but only ~47 trades
- [ ] Trend signal -> bull call spread (small-capital vehicle), paper first
- [ ] Persistent paper portfolio across sessions (for positional paper trading)
- [ ] More instruments/history for 300+ trades; FII/DII + global-cue features
- [ ] Pre-registered test: ORB gated to TREND regimes (2y 1m data)

## Options 80% research (docs/12)
- [x] Option-buying scalp grid (2y 1m): all 16 settings lose; max win rate 61.5%
- [x] Weekly iron condor backtest (10y): 1 SD = 82% win; VRP filter (VIX/RV>1.2) positive both halves, DD halved
- [x] `kq condor` live planner on real chain; paper ledger (`--paper`, `--settle`); `kq options-research`
- [ ] Paper-trade VRP condors weekly (first window Thu 26 / Fri 27 Nov, 14:30-15:25); target 12+ weeks
- [ ] Auto-schedule condor planning in the paper session; record option chain snapshots every 5 min

## Rs 10k fast challenge (docs/13)
- [x] Affordability check: Rs 10k only fits expiry-day options
- [x] 2y study of the exact rules: best 61% win rate, -Rs 116/trade
- [x] `kq fast` live PAPER trader (index + 42 options), min premium, cost-covering target, guards; 7 tests
- [ ] Run `kq fast` in paper for 20+ trading days; compare with the study

## Phase 4+ (after the paper gates pass)
- [ ] Feature engine, triple-barrier labels, LightGBM meta-labeller, regime gate
- [ ] Kite live order adapter (LIMIT/market_protection, tag, resting SL-limit/GTT ≤ 2 s) + watchdog runner
- [ ] Mumbai static-IP VPS deployment
- [ ] Live Stage A (₹25k cash equity, plumbing) → Stage B (1 lot)

## Options brain + lab + data lake (docs/14, docs/15), 2026-11-23
- [x] `kq smart`: 16-signal adaptive brain, gates H1/H4/H6/H7, opening guard, whipsaw gate, index stop, profit lock, day lock
- [x] Restart-safe: trades, cooldown and day peak restored; lock-safe status writes
- [x] Brain lab: 4 personas on one websocket (`kq lab`); real-option replay (`kq lab-replay`); model-priced many-day ranking (`kq lab-synth`)
- [x] Full-market recorder (`kq record`): 159 instruments with depth + OI
- [x] Data lake (`kq download`): Kite minute 2015+, futures, options, daily all NSE; NSE bhavcopies + participant OI 2015+; 42 global series
- [x] Pre-open context: FII positioning + global cues (no look-ahead, staleness guards)
- [ ] 470-day lab-synth ranking (running 23 Nov evening) -> pick settings by Rs/trade and drawdown, not by one day
- [ ] Fit signal weights with walk-forward ML on lake data + logged decisions (`runs/*/decisions-*.jsonl`)
- [ ] Debit spreads (cut theta) and a regime switch (trend day: buy options; range day: spreads/stand aside)
- [ ] Order-book imbalance signal (depth now recorded); open positions surviving restarts; Telegram alerts; holiday calendar
- [ ] Futures paper session: restore open positions after restart (lost a +Rs 1,670 short on 23 Nov)
- [ ] Event calendar (RBI, budget, results, expiry) as a gate

## Evening 2026-11-23: vehicle + ML + real-premium research (docs/15, 16, 17)
- [x] Debit spreads (worse: double costs), next-week singles (least-bad buyer), credit spreads with model prices (inconclusive: model underprices 0DTE)
- [x] ML v2 (breadth, sectors, PCR, FII, global): IC 0.043 -> 0.051; 30-min horizon best (60/120 min worse)
- [x] Ablation: hand-weighted FII/global factors hurt the rule brain (-26k) -> off by default
- [x] Real-premium backtest from NSE bhavcopies (6.2M option closes): trend credit spread + VRP, 1 DTE positive in BOTH halves
- [x] `kq sell-weekly` paper planner + ledger (tests)
- [ ] Paper-trade sell-weekly for 12+ entries; NSE holiday calendar for the entry-day rule
- [ ] Repair the two 502 gaps in the minute lake; per-instrument data-quality report
