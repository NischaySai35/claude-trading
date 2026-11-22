# 12: Can NIFTY options give an 80%+ win rate? (research + what we built)

## The question
"If we start NIFTY options scalping (minutes) now, will we get an 80%+ win rate? If not, why, and what can be done, at any cost?"

## Method
- Kite has no history for expired options, so option prices are **modelled** with Black-76 on the **real** NIFTY path.
- Implied volatility comes from the **real India VIX** (previous close) plus an equity skew.
- **Today's charges are applied to every trade**, plus bid-ask spread.
- Reproduce everything with `uv run kq options-research`.
- Results are approximate. The live paper ledger (below) validates them with **real** option prices.

## Study 1: option-buying scalps (2 years of 1-minute data, 2,962 trades per setting)
Buy an ATM CE or PE at 15-minute marks in the direction of the last 15 minutes. Exit at a premium target, a stop, or after 30 minutes.

| Target | Stop | Win rate | ₹ per trade |
|---|---|---|---|
| 5% | 80% | **61.5%** (best) | −137 |
| 5% | 10% | 52.5% | −139 |
| 20% | 20% | 42.3% | −130 |
| 40% | 40% | 42.8% | −107 |

**All 16 settings lose ₹107–141 per trade. The highest win rate reached is 61.5%.**

**Why:**
- The direction call is about a coin flip at minute scale (competing with co-located HFTs).
- Each round trip costs about ₹70 in charges plus about ₹65 of bid-ask spread per lot. That's almost exactly the loss per trade.
- Pushing the win rate up (tiny target, wide stop) just makes the losses bigger.
- The option buyer also pays time decay.

## Study 2: selling weekly iron condors (10 years, ~520 weeks)
Sell an OTM call and put about *k* standard deviations away, buy wings 300 points further out (so the maximum loss is capped), and hold to expiry.

| Variant | Trades | Win rate | ₹ per trade | 10-year total (1 lot) | Max drawdown |
|---|---|---|---|---|---|
| 1.0 SD, all weeks | 521 | **82.1%** | +196 | +₹1.02L | ₹1.02L |
| 1.5 SD, all weeks | 446 | **91.9%** | **−114** | −₹51k | ₹72k |
| 1.0 SD + regime filter (RANGE/NEUTRAL only) | 307 | 79% | mixed (−189 / +235 by half) | — | — |
| **1.0 SD + VRP filter (VIX/RV > 1.2)** | 346 | **82.9%** | **+195** | **+₹67k** | **₹56k** |
| ↳ first 5 years | 182 | 83.5% | +93 | +₹17k | ₹45k |
| ↳ last 5 years | 164 | 82.3% | +308 | +₹51k | ₹40k |

**What this means:**
1. **An 80%+ win rate is possible in NIFTY options, but only by SELLING premium (defined-risk), never by buying scalps.**
2. **A higher win rate isn't better.** At 92% wins (1.5 SD) the strategy *loses*: the market prices those "safe" premiums so that rare big losses eat everything.
3. **The regime filter failed for condors.** It was a pre-registered hypothesis, so it's rejected, not tuned.
4. **The fear-premium (VRP) filter worked:**
   - The rule: sell only when India VIX is more than 1.2× the actual recent volatility.
   - It's grounded in finance theory (the variance risk premium).
   - It was **positive in both halves** of the decade, with **82–84% win rates**, and it **halved the drawdown**.
5. **The catch, honestly:**
   - Average win is about ₹1,700 and average loss about ₹6,600. **One bad week erases about 4–9 good weeks.**
   - Profit is about ₹6–7k per lot per year, against a ₹40–56k drawdown.
   - That's modest steady income, **not** 2000%-style returns.
   - Model prices aren't real fills.

## What was built

| Command | What it does |
|---|---|
| `uv run kq options-research` | Reproduces both studies |
| `uv run kq condor` | **Plans this week's VRP condor on the live Kite chain**: VIX/RV check, strikes, real premiums, credit, max loss, profit zone, TRADE/SKIP decision |
| `uv run kq condor --paper` | Records the plan in the paper ledger at live prices (only on a trading day, 14:30–15:25) |
| `uv run kq condor --settle` | Settles expired paper condors and shows the running win rate and net |

**Code:** `options/sim.py` (scalp grid + condor backtest), `options/condor.py` (live planner + paper ledger), 6 new tests (83 total).

**First live plan (Sun 22 Nov, from Friday's prices):**
- VIX 17.3% vs realised 13.1%, ratio 1.32: TRADE.
- Sell 26050CE / 25450PE, buy 26350CE / 25150PE.
- Credit ₹1,918/lot; max loss ₹17,582/lot; profit zone 25,420–26,080.
- This expiry (Mon 23 Nov) can't be entered on Sunday, and day-of-expiry entries are excluded. The **first paper entry window is Thu 26 / Fri 27 Nov, 14:30–15:25**, for the next weekly expiry.

## Gate before real money (unchanged rules)
- At least 12 weekly paper condors at real prices.
- Paper win rate and ₹/trade consistent with the backtest.
- Max loss per condor within the risk budget.
- Never naked; always wings.
- **Scalping option buying stays OFF**: it failed in every setting.
