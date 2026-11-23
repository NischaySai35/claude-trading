# 08: Project log and daily runbook

## Log

### 2026-11-22 (Sun): planning + MVP build + Zerodha connected
- **Planning:** Researcher, Architect and Skeptic agents ran, plus a debate round. Docs 01–05 written.
- **Built** the Phase 0–3 MVP: engine, risk kernel, cost model, sim broker, ORB and baselines, metrics (PSR/DSR), backtester with random-entry gate, paper session, Kite adapter (login, rollover, history, ticks; no orders), kill switch, watchdog logic, dashboard, CI, 10 ADRs, 46 tests.
- **Bugs found and fixed by testing:**
  - Weekly and total-drawdown limits were configured but not enforced. Now enforced.
  - Max-drawdown % was calculated wrongly.
  - Paper status writes were slow.
  - The resolver would have traded the **expiring** Nov contract on expiry day. A 3-day rollover rule was added, so it now uses NIFTY26DECFUT.
- **Zerodha:**
  - Kite Connect app created.
  - `kq doctor`: all checks passed. Lot sizes (65 / 30) and tick sizes (0.1 / 0.2) match the config.
  - Kite 1-minute data runs until about 15:39 (closing session), which the engine ignores after its 15:10 flatten.
- **Real-data results** (see docs/07 §7):
  - ORB and MA-cross both FAIL on 2 years of real NIFTY data.
  - Charges were about 81% of ORB's loss.
  - Paper replay matches the backtest (34 vs 34 trades).

### 2026-11-22 (Sun, late): plan v2
- Built the control panel (profile + guardrails + dashboard Settings), max trades/day, VWAP strategy, ML meta-labeller, and the `kq winrate` walk-forward study. 55 tests.
- **80% win-rate experiment:**
  - Shrinking targets *lowers* the after-charge win rate (0.4% at a 0.2× target).
  - The ML filter raises it by about 8 points out of sample (ORB 1:1: 52.6% → 60.6%) but expectancy stays negative.
  - Not deployed; the ML filter stays OFF.

### 2026-11-22 (Sun, night): AI brain + options engine (docs/10)
- 7-agent Claude Opus 5.5 debate (3 analysts, bull, bear, risk, judge), structured outputs, shared cached prefix, refusal fallback, daily $ budget, neutral fallback.
- Modes off/shadow/apply; apply can only shrink or block entries.
- Options: Black-76/IV, live chain verified on real Kite data (PCR 1.05, max pain 25,650, OI walls 26,000 / 25,500, VIX 17.32), defined-risk payoff/probability tool. "2000%" = about a 3% move in 3 days, roughly 0.3% implied odds.
- 69 tests. Brain needs ANTHROPIC_API_KEY to run live debates.

### 2026-11-22 (Sun, late night): free smartness (docs/11)
- User parked the paid Claude brain (cost). Built: `kq bench` (full decision ~50 µs), regime detector, positional mode, DailyTrend + random baseline, 10y daily data, `kq daily`.
- Regime-gated long-only daily trend is positive in both 5-year halves (PF 2.55 / 1.78). It is the best candidate so far but too few trades (~47) to trust yet. Buy-and-hold earned more in absolute terms.
- 77 tests.

### 2026-11-22 (Sun, ~midnight): options 80% research (docs/12)
- Option-buying scalps: every target/stop setting loses (charges plus spread ≈ the loss per trade); max win rate 61.5%.
- Weekly iron condors: an 80%+ win rate is achievable only by selling defined-risk premium. A higher win rate is not better (92% win = losing). The VRP filter (VIX/RV>1.2) was positive in both halves, 82–84% win rate.
- Built the live `kq condor` planner and paper ledger. First live plan: TRADE (ratio 1.32), credit ₹1,918, max loss ₹17,582/lot.
- 83 tests.

### 2026-11-23 (Mon, ~01:00): Rs 10k fast challenge (docs/13)
- Rs 10k only fits expiry-day options. The 2y study of the exact rules: best 61% win rate, -Rs 116/trade.
- Built the `kq fast` PAPER trader; live connection verified (43 instruments).
- Tests caught two flaws: lottery strikes, and a TARGET exit that lost money after charges. Both fixed. Gap risk on 0DTE documented.
- 90 tests.

### Next session: 2026-11-23 (Mon), first live paper session
- **Expiry day:** the Nov contract expires today. We trade **DEC** (rollover rule), but index volatility may be unusual.
- **This is a systems test, not a profit test.** ORB already failed the research gate.

## Daily runbook (every trading day)

| Time (IST) | Step | Command |
|---|---|---|
| after 06:00 | Log in (the token expires at 06:00) | `uv run kq login` |
| ~09:00 | Health check: must say ALL CHECKS PASSED | `uv run kq doctor` |
| ~09:05 | Start the dashboard (second terminal) | `uv run streamlit run apps/dashboard.py` |
| 09:05–09:14 | Start paper trading (runs until 15:31 by itself) | `uv run kq paper` |
| during day | Watch the dashboard. Emergency stop if needed | `uv run kq kill` |
| after 15:31 | Review the summary line, `runs/paper/status.json`, `runs/paper/events-*.jsonl` | — |
| Thu/Fri 14:30-15:25 | Weekly VRP condor paper entry (if TRADE) | `uv run kq condor --paper` |
| day after expiry | Settle paper condors | `uv run kq condor --settle` |
| evening | Ticks are saved to `data/ticks/YYYY-MM-DD.csv` (your own tick history) | — |

**If something breaks:**
- *Token error:* run `kq login`.
- *No ticks after 09:16:* check internet, then restart `kq paper`.
- *Doctor reports a lot-size mismatch:* update `config/market_rules.yaml`.
- *Laptop sleeps:* set Windows power to "never sleep" during market hours.

## What comes after the first paper week
1. Add the NSE holiday calendar, and Parquet + DuckDB storage.
2. Phase 4 research: VWAP mean-reversion, daily-bar positional futures, regime filter, LightGBM meta-labeller, walk-forward and purged CV. All must pass the gate on real data.
3. Telegram alerts, and reconnect tests under real disconnects.
4. LLM shadow logging (Phase 5). Only after the above.
