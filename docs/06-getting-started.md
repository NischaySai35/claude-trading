# 06: Getting started (install → backtest → paper trading)

Every command below runs from the repo root `d:\claude-trading`.

## 1. Install

```powershell
uv sync                    # core + dev tools
uv sync --extra kite       # + Zerodha kiteconnect (needed for login / fetch / live paper)
uv run pytest              # should print "45 passed"
```

## 2. Try it offline (no Zerodha account needed)

```powershell
uv run kq costs --price 26000                     # what one NIFTY futures round trip costs
uv run kq synth --days 250                        # synthetic data with NO edge by design
uv run kq backtest --data data/synthetic_nifty_1m.csv --baselines 100 --stress
uv run kq paper --replay data/synthetic_nifty_1m.csv   # paper engine on replayed ticks
```

On synthetic data **every strategy should FAIL the gate**. If one passes, something is leaking.

## 3. Connect Zerodha (for real data)

1. Create a Kite Connect app at https://developers.kite.trade. The **Connect plan (₹500/month)** is required for live and historical data; the free Personal plan has no market data.
   Set the redirect URL to `http://127.0.0.1/` (any URL works; you only copy it).
2. Copy `.env.example` to `.env` and fill in `KITE_API_KEY` and `KITE_API_SECRET`. `.env` is gitignored, so **never commit it**.
3. **Every trading morning** (the token expires at 06:00 IST):
   ```powershell
   uv run kq login
   ```
   Log in in the browser, then paste the redirect URL back into the terminal.
   The token is saved to `~/.kitequant/session.json`, outside the repo.

## 4. Get real historical data and backtest it

```powershell
uv run kq fetch --symbol NIFTY-FUT --days 60               # current futures contract, 1-minute bars
uv run kq fetch --symbol NIFTY-FUT --days 700 --index-proxy  # NIFTY 50 index, longer history (no volume)
uv run kq backtest --data data/<file>.csv --baselines 200 --stress
```

Kite has no history for expired futures contracts, so the index proxy is the practical choice for longer research. Its fills ignore the futures basis, so treat its results as optimistic.

## 5. Paper trading (live market, simulated fills)

During market hours (09:15–15:30 IST, Mon–Fri), after `kq login`:

```powershell
uv run kq paper --strategy orb --symbol NIFTY-FUT
```

In a second terminal, start the dashboard (read-only, plus a kill button):

```powershell
uv sync --extra kite --extra dashboard
uv run streamlit run apps/dashboard.py
```

What the paper session does:
- **No orders are ever sent to Zerodha.** Fills are simulated on live ticks with slippage, and every Zerodha charge is applied.
- Every tick is **recorded** to `data/ticks/YYYY-MM-DD.csv`. This builds your own tick history, which Kite does not sell.
- Every decision is logged to `runs/paper/events-*.jsonl`, and the status is in `runs/paper/status.json`.
- Positions are flattened at 15:10. Daily, weekly and drawdown limits come from `config/risk.yaml`.

**Kill switch:** `uv run kq kill` (or the dashboard button) flattens all positions and blocks new trades. `uv run kq unkill` re-arms trading and asks for confirmation.

## 6. Paper → live gate (do NOT skip)

Live trading isn't implemented yet; it's Phase 6. It unlocks only when **all** of these are true:

- [ ] The strategy passed `kq backtest` on **real** data: expectancy > 0, profit factor ≥ 1.2, ≥ 300 trades, beats ≥ 95% of random entries, and survives `--stress`
- [ ] **≥ 30 trading days and ≥ 150 trades** of paper trading, with results consistent with the backtest
- [ ] Zero unexplained events in the logs, and a kill-switch drill passed
- [ ] A Mumbai VPS with a **static IP** is registered with Kite (SEBI rule since 1 Apr 2026)
- [ ] The live adapter and the watchdog runner are built and tested (Phase 6)
- [ ] Capital you can afford to lose completely. Stage A: ₹25k of shares, plumbing only.

If no strategy passes, the honest result is **"no edge found"**. That is still a success: it saved you real money.
