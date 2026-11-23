# 20: The user's daily money rules, tested (2026-11-24)

**Rules (user, compulsory; all % of capital so they scale with the budget):**
- **Max loss 2.5% per day** (Rs 250 on 10k).
- **Aim ≥ 5% per day** (Rs 500); bigger is better.
- **Size up on strong signals.**

## Intraday with a hard 2.5% daily cap (research/daily_rules.py, Pro-bias days, 2015–2026, model-priced)
- Every trade's stop is sized to the budget left before the cap. Model results:
  - The cap holds, apart from 1-minute overshoots of a few rupees.
  - After the ~Rs 92 toll, Rs 250 leaves a **5–10% stop on the option**. Normal noise hits it on ~80% of traded days.
- **All 19 setups lose** (−4.7k to −12k/yr), on 10k and on 25k/40k too:
  - premiums 12–50;
  - 1 lot or 1/2/3 lots by strength;
  - 2–4 trades a day.
- Days ≥ +5% happen on 5–25% of traded days.
- The only positive intraday setup (docs/19: 1 trade, −30% stop, hold to the close, +4.4k/yr) does not fit a hard daily cap of this size.
- **Kept anyway because the user made it compulsory** (`lab.BASE`: daily_loss_pct 0.025, day_aim_pct 0.05, floor max(4%, 60% of peak)). Paper trading will show its real cost.

## Sizing by signal strength (Pro swing, premium ~60, hold 5 days)
| Pro z | Trades | Win% | Avg Rs/trade | 2015–20 | 2021–26 |
|---|---|---|---|---|---|
| 0.84–1.28 | 134 | 37% | +1,315 | +1,483 | +1,179 |
| 1.28–1.65 | 54 | 37% | −206 | −978 | +459 |
| **≥ 1.65** | 60 | 42% | **+1,767** | +795 | +2,562 |

| Sizing | Per yr | Max DD | +yrs |
|---|---|---|---|
| 1 lot | +22.8k | −38k | 9/12 |
| 1/2/3 by strength | +40.1k | −71k | 8/12 |
| skip weak, 1/2 lots | +17.3k | −35k | 7/12 |

- More lots means more profit **and** proportionally more drawdown.
- Only the ≥ 1.65 bucket is clearly better, so `kq pro-signal` now says **2 lots when |Pro z| ≥ 1.65**.

## "Premium = risk" tickets (research/capped_tickets.py)
Buy an option so cheap that the whole premium + ~Rs 45 costs fits the cap, so no stop is needed.

| Variant | Per yr | +yrs | Worst | Fits Rs 250 cap? |
|---|---|---|---|---|
| Intraday, Pro-bias days, premium 3–6, DTE 1/4 | −5k to −11k | 0–2/12 | −278 to −588 | prem 3 only |
| 5-day Pro swing, premium 3 | +0.4k | 6/12 | −271 | ✅ (about breakeven) |
| 5-day Pro swing, premium 6 | +1.4k | 7/12 | −521 | ❌ |
| 5-day Pro swing, premium 12 | +4.1k (+25.9k / +23.0k by half) | 7/12 | −970 | ✅ on Rs 40k (2.5% = 1,000) |

Far-OTM puts are model-optimistic (skew), but calls at premium 12 are still +12.9k.

**Verdict:**
- Cheap tickets lose intraday: they need a big move within hours.
- On the 5-day swing they are positive but small.
- Under a 2.5% daily cap the swing is the only positive structure, and it scales with capital (Rs 40k → premium ~12).

## MAX-30: "30% every day at any cost" (research/max30.py)
**Rules:** whole account into one Pro-direction option each bias day, exit at +30% of the account or 15:15, no stop, compounding. A fresh Rs 10k account starts every month, 2015–2026 (143 accounts).

| Vehicle | Days hitting +30% | Accounts blown (< Rs 2k) | Median time to blow-up | Mean day |
|---|---|---|---|---|
| 0-DTE ATM | **53%** | **100%** | 8 days | −18% (median +32%) |
| 4-DTE ATM | 32% | 98% | 50 days | −2.3% |
| 0-DTE cheap (~15) | 52% | 100% | 5 days | −25.6% |

**+30% days are common. But the other days lose 60–100%, so the account is gone within weeks.**
- Example: +30%, +30%, −90% turns Rs 10k into Rs 1.7k.
- Real 0-DTE premiums are richer than this model, so reality is worse.
