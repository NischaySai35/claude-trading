# 22: Working backwards from the winners (2016–2026, research/oracle_days.py, oracle_straddle.py)

**Question (user):** with hindsight, which option trade made 30%+ each day? Could we have seen it coming, and how do we wire that into the brain?

## Hindsight (buy the ATM option at 09:45, model-priced, nearest expiry)
- 2,684 days. The CE hit +30% before −25% on **28%** of days, the PE on **34%**, at least one side on **62%**.
- The best side's best gain from 09:45 had a **median of +43%**.
- **So a 30% trade existed on most days. The problem is knowing which side, at 09:45.**

## What was knowable at 09:45 (~35 clues)
- Overnight US/global moves, Pro/FII positioning, gap, the first-30-min NIFTY/BANKNIFTY move and range, breadth and dispersion of the 50 stocks at 09:44, VIX level/change, the prior day's shape, DTE, weekday.
- **Most useful (walk-forward LightGBM gain):** DTE, prior-day range, USD/INR overnight, first-30-min range vs normal, FII options z, VIX, stock dispersion, first-30-min range, 5-day return, Pro z, US 10y yield, crude.
- These mostly predict **how big** the day will be, not **which way**.

## Out-of-sample 2018–2026 (model trained only on earlier years)
| Rule | Days traded | +30% hit | Avg/trade | Rs/yr | 2018–21 / 2022–26 |
|---|---|---|---|---|---|
| Always buy CE / PE | 100% | 31% / 36% | −4.3% / −2.6% | | |
| Model side, p > 0.50 | 17% | **46%** | +1.6% | +0.7k | −4.6k / +10.4k |
| Model side, p > 0.55 | 10% | **47%** | +2.6% | +1.4k | −5.4k / +18.2k |
| Straddle on the top 10% "big" days | 10% | 17–25% | −2.7% to −5.1% | −12k to −16k | both negative |
| Pro bias only, buy at 09:45 (1 day) | 33% | 35% | −2.6% | −23.9k | 0/9 years |
| Pro bias + model agree (p > 0.5) | 4% | 44% | +0.2% | −1.5k | 2/9 years |

## What it teaches
1. **Opportunity is everywhere; direction is the bottleneck.**
   - 09:45 knowledge lifts the +30% hit rate from ~31% to ~47% on the most confident 10% of days.
   - That is not enough to pay for the −25% losers consistently, and it isn't stable in 2018–21.
2. **"Big day" signals are already priced in.** Straddles lose even on the days predicted to be biggest.
3. **The Pro edge is multi-day.** As a one-day trade it loses every year; as a 5-day swing it wins (docs/19).
4. **Not wired into the brain:** no rule here is positive in both halves.
5. The remaining untested information is **intraday order flow** (bid/ask depth, live OI), recorded by `kq record` since 23 Nov. It is the only source of direction information after 09:45 that candles do not already show.
