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
