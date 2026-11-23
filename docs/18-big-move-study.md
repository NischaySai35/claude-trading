# 18: Big-move study: when does an option gain +30% before it loses 15%? (2026-11-24)

**Goal (user):** only take trades that aim for 30%+ on the premium. Before building any model, study 2019–2026 to understand what comes before big option moves.

## Method
- **Calibration** (research/bigmove_calibrate.py): real NSE closing ATM premiums vs India VIX. **Real ATM IV ≈ 0.85 × VIX** when time is measured in trading days. The ratio is stable across DTE 1–5 and both halves.
- **Labels** (research/bigmove_study.py): every 5 minutes, 09:20–14:30, 2019-03 → 2026-11.
  - 119,939 entry moments × CE and PE = 239,878 trades.
  - ATM option priced by Black-76 at 0.85 × VIX, time to the nearest weekly expiry.
  - Walk NIFTY's real minute path for 60 min. WIN = +30% before −15%; otherwise the stop or the 60-min end.
  - Return is net of Rs 92 friction.
- **Patterns** (research/bigmove_patterns.py, bigmove_combos.py): win rate and expected return per condition and per 3-way combination. A pattern counts only if it holds in 2019–22 AND 2023–26.

## What I learned
1. **Base rate:**
   - A random ATM option hits +30% first only **14.4%** of the time, and −15% first 45%.
   - The mean return is **−3.2% per trade** (−3.3% / −3.1% by half).
   - The cause is time decay plus friction: realised intraday moves are smaller than what options price in. This is the same volatility risk premium that pays the sellers in docs/17.
2. **Big moves are predictable, but option prices already include them.** Wins rise sharply with:

   | Condition | Win rate | Mean return |
   |---|---|---|
   | 0DTE | 24.6% | −6.3% |
   | Active last 30 min (high range vs normal) | 18.6% | −2.4% vs quiet −4.0% |
   | Wide day so far | 18.0% | |
   | First 40 minutes | 17.7% | |
   | Strong 15-min momentum | 17–18% | |

   **But losses rise just as fast.** These conditions predict *bigger* moves, not *one-sided* ones.
3. **Direction is not predictable from price patterns at 15–60 min.**
   - Strong momentum "with" and "against" the option score the same (17.8% vs 16.9%).
   - BANKNIFTY-lead and gap effects are symmetric too.
   - The only weak directional edge: buy in the direction of an opening-range break (−2.7% vs −4.4% against it).
4. **0DTE buying is the worst place** (−6% a trade). Real 0DTE premiums are even richer than this model, so reality is worse.
5. **Best setups found** (all ≈ breakeven, none positive in both halves):
   - First 40 minutes on a wide-range day, buying against strong momentum: −0.07% / −0.18%, 26.5% win.
   - First 40 minutes on a wide day, still inside the opening range: +0.50% / −0.27%.
   - 3+ DTE options on a wide day after an opening-range break in the trade's direction: −0.13% / −0.44% (12k trades).

## Conclusions for the "30%+ only" brain
- Public price, volatility and time patterns get the 30% hunter to **about breakeven**, not to profit. The market already prices what these candles show.
- The near-breakeven zone (opening hour, wide days, breakout direction, 3+ DTE options, which decay slower) is the **starting filter**. An edge must come on top of it from information that is *not* in candles:
  - **order-book imbalance and live option-chain OI build-up** (`kq record` captures both since 23 Nov);
  - real-time futures basis.
- Next: once 2–4 weeks of recorded ticks exist, test whether order flow turns the near-breakeven setups positive, **using real option prices**.
