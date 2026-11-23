# 13: The ₹10,000 fast-trading challenge

## What you asked
"No long term. Fast trades, fast money, ₹10k budget, 10% risk per trade, high win rate tomorrow. Prove it."

## Hard constraints of ₹10,000 (from live Kite prices, 22–23 Nov 2026)

| Instrument | Cost of 1 unit | Possible with ₹10k? |
|---|---|---|
| NIFTY futures (1 lot) | ~₹1.5L+ margin | ❌ |
| Iron condor (1 lot) | ₹40k+ margin, max loss ~₹17.6k | ❌ |
| Next-week NIFTY ATM option | ₹16–18k per lot | ❌ |
| **Expiry-day (0DTE) NIFTY ATM option** | **₹5–8k per lot** | ✅ (the only fit) |

So ₹10k can only buy **expiry-day options**. SEBI's FY26 study puts 59% of retail index-option turnover on expiry day, and options cause 92% of retail F&O losses.

## What the 2-year study expects (model-priced, today's charges + spread, ₹10k-sized)
Opening-range breakout → buy ATM CE or PE → premium target/stop:

| Rule | Trades | Win rate | ₹ per trade | Worst day |
|---|---|---|---|---|
| **+5% target / −10% stop (highest win rate; today's default)** | 620 | **61%** | **−₹116** | −₹2,179 |
| +10% / −10% | 618 | 44% | −₹130 | −₹2,179 |
| +20% / −15% | 617 | 41% | −₹165 | −₹3,049 |
| +50% / −20% | 616 | 42% | −₹139 | −₹3,997 |
| Same rules, expiry-day options | ~750 | 38–58% | −₹120 to −₹182 | — |

**Expected outcome for ₹10k:** about 1.2 trades/day × −₹116 ≈ **−₹3,000/month (−30%)**. The win rate sits around 60%, not 80%. The losses come from charges (~₹70) plus spread (~₹65) on every trade, and they're bigger than the average edge.

**Gap risk:** in testing, a sharp one-minute move took an expiry-day option from ₹45 to ₹0.25 straight past the stop, a ₹2,900 loss (29% of ₹10k) despite the "10% risk" rule. On expiry day, the risk limit is a plan, not a guarantee.

## What was built: `kq fast` (PAPER only)
- Streams the NIFTY 50 index + 42 nearest-expiry option contracts from Kite (verified: 43 instruments connected).
- Builds 1-minute index bars and the 09:15–09:30 opening range.
- From 09:30 to 14:30, at each 5-minute close beyond the range, it buys CE (up) or PE (down):
  - **Strike:** the nearest to ATM that fits ₹10k (up to 4 strikes OTM).
  - **Never** a premium below ₹20 (no lottery tickets).
- **Exits:**
  - **Target:** +5%, raised automatically so that a target exit is always a **net win after charges and spread** (a test caught a "win" that lost ₹6).
  - **Stop:** −10%, tightened so the planned loss is ≤ ₹1,000.
  - **Time stop:** 20 minutes; everything is flat by 15:00.
- **Guards:** max 3 trades/day, stop for the day at −₹2,000 (20%), the kill switch is honoured, and quotes older than 2 minutes are ignored.
- **Fills** are simulated at the live bid/ask, with every charge applied.
- Writes a live `runs/fast/status.json` and `runs/fast/trades-YYYY-MM-DD.jsonl`.
- 7 tests (90 total).

## Today's runbook (Mon 23 Nov, NIFTY weekly expiry day)

| Time | Command |
|---|---|
| after 06:00 | `uv run kq login` |
| ~09:00 | `uv run kq doctor` |
| 09:05–09:14 | `uv run kq fast` (₹10k, 10% risk, +5% / −10%). Runs until 15:05 |
| optional, 2nd terminal | `uv run kq paper` (the futures paper session) |
| emergency | `uv run kq kill` |
| after 15:05 | The terminal prints DAY RESULT; details in `runs/fast/` |

Settings can be changed, for example `uv run kq fast --tp 0.10 --sl 0.15 --max-trades 2`.

## How we judge it
**One day proves nothing either way.** A lucky +₹800 day or an unlucky −₹2,000 day is noise. The study needs 600+ trades to say anything. Run it in paper for **at least 20 trading days** and compare the win rate and ₹/trade with the table above. Real money only if paper shows a positive ₹/trade over that period, which the research says is unlikely.
