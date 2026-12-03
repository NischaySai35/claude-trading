# 17: Real-premium backtest of weekly option selling (2026-11-23)

## Why
Every intraday option-*buying* test lost after costs (docs/15). The model-priced replays also price 0DTE options from VIX, a 30-day vol, so they **underprice** expiry options. That flatters buyers and penalises sellers. This test uses no model at all.

## Data and method (`kq real-sell` engine: src/kitequant/options/realbt.py)
- **Premiums:** actual NSE closing prices of every NIFTY option from the F&O bhavcopies, 2,933 trading days, 6.2M rows (`data/lake/derived/nifty_opt_eod.parquet`). Weekly expiries start in 2019.
- **Entry:** at the close, `dte` trading days before expiry.
- **Exit:** at expiry, at intrinsic value on NIFTY's expiry close (or at a real later close if a stop triggers).
- **Costs:** Zerodha charges per leg (today's schedule) + 0.5 pt slippage per leg per side.
- P&L for 65 qty.

## Results, 2019-02 → 2026-11 (one run, 9 variants)
| Variant | Trades | Win% | Net Rs | Rs/trade | Max DD |
|---|---|---|---|---|---|
| condor 1 SD, 100 wing, 2 DTE | 402 | 78% | −13,518 | −34 | −60,651 |
| + VRP filter (VIX/RV > 1.2) | 229 | 79% | −4,754 | −21 | −47,316 |
| + stop at 2× credit | 402 | 75% | +11,210 | +28 | −50,133 |
| condor 0.75 SD | 404 | 68% | +522 | +1 | −65,910 |
| condor 1.5 SD | 396 | 90% | −25,666 | −65 | −37,755 |
| condor 200 wing, 4 DTE | 397 | 80% | −29,822 | −75 | −62,101 |
| condor 1 DTE | 403 | 78% | +16,929 | +42 | −42,223 |
| put spread 0.75 SD | 404 | 84% | +3,710 | +9 | −35,946 |
| trend spread 0.75 SD + VRP | 231 | 84% | +6,778 | +29 | −22,336 |

## Split-half check (a real edge must work in both halves)
| Variant | 2019–2022 | 2023–2026 |
|---|---|---|
| **trend spread + VRP, 1 DTE** | **+22,801** (118 trades, 87%, DD −8.2k) | **+31,465** (115, 87%, DD −10.4k) |
| trend spread, 1 DTE | +9,211 | +24,975 |
| condor 1 DTE | −20,880 | +37,809 |
| condor 2 DTE + stop | −17,190 | +28,400 |
| trend + VRP, 2 DTE | +12,061 | −5,284 |

## Adopted for paper trading: `kq sell-weekly` (src/kitequant/options/weekly.py)
**Rule:**
1. At the close on the trading day before expiry, sell a protected credit spread **in the 20-day trend direction** (up → put spread, down → call spread).
2. Short strike ≈ 0.75 × the expected move away, with a 100-pt wing.
3. **Only if VIX > 1.2 × realised 20-day vol.**
4. Hold to expiry.

**Why it should work:** seller's side (decay pays us) + trend direction + only when options are overpriced.

**Risks:**
- The worst single trade was about −Rs 6,000. Max drawdown was about −Rs 10k, close to the whole Rs 10k capital.
- It was selected from ~16 variants. The split-half check limits, but does not remove, selection bias.
- **Paper-trade it for 12+ entries before trusting it.**

## Routine
| When | Command |
|---|---|
| Day before each expiry, 15:15–15:25 | `uv run kq sell-weekly --paper` (prints TRADE/SKIP; records a TRADE) |
| Day after expiry | `uv run kq sell-weekly --settle` |

## Robustness grid (64 neighbouring settings, 1 DTE trend spread)
- **49 of 64 are positive in BOTH halves; 59 of 64 are positive overall.** The edge is a broad region, not a lucky point.
- **Wing:** wider earns more (average total 50 → +6k, 100 → +37k, 150 → +61k), but it also carries more max loss and margin.
- **Strike distance:** 0.5–1.0 SD all work with 100/150 wings.
- **VRP filter:** 1.2 is best (+46k average), but it isn't monotonic (1.1 is below no filter). Treat it as a mild bonus.
- **Trend length:** 20–40 days works (40 days: +25.1k / +31.3k). 5 days fails in 2019–22 (noise, not trend).

## Account simulation (bootstrap of the 233 real trades, 10,000 one-year paths, 1 lot)
| Capital | P(lose half) | P(blow-up: below ~Rs 6.5k margin) | Median year | 5% year | 95% year |
|---|---|---|---|---|---|
| Rs 10,000 | 25% | **35%** | +7.3k | −7.2k | +18.4k |
| Rs 15,000 | 14% | 11% | +7.6k | −7.5k | +18.4k |
| **Rs 25,000** | 4% | **0.7%** | +7.6k | −7.3k | +18.5k |
| Rs 50,000 | 0% | 0% | +7.5k | −7.0k | +18.4k |

Capital is a cushion, not a multiplier (1 lot earns ~Rs 7.5k a typical year). **Minimum safe size ≈ Rs 25k**, and only after paper proof. The bootstrap assumes independent trades, but real losses cluster, so the true risk is higher.

## Walk-forward virtual paper trading (72 settings, re-picked every year on past data only)
Every year from 2021 on, pick the setting with the best P&L **on the earlier years only**, then trade it blind that year.

| Year | Picked (past data only) | Out-of-sample Rs | Default (d1 0.75SD w100 VRP t20) | Grid median |
|---|---|---|---|---|
| 2021 | 2 DTE 0.75SD w100 VRP t20 | −3,603 | −2,847 | −3,989 |
| 2022 | 2 DTE 0.75SD w100 VRP t20 | −6,858 | +13,293 | +2,484 |
| 2023 | 1 DTE 0.75SD w100 VRP t40 | +13,437 | +7,930 | +4,001 |
| 2024 | 1 DTE 0.75SD w100 VRP t40 | +18,918 | +22,217 | +5,055 |
| 2025 | 1 DTE 0.5SD w100 VRP t40 | −15,680 | +37 | −2,318 |
| 2026 | 1 DTE 0.75SD w100 VRP t20 | +1,372 | +1,372 | +1,420 |
| **Total** | | **+7,586** | +42,002 (*hindsight*) | +6,653 |

**Lessons:**
1. **Picking the "best" setting each year overfits.** Honest re-picking earned +7.6k in 6 years, far below the hindsight +42k. Treat the real expected edge as **small: roughly +1k to +7k a year per lot**, not +7.5k a typical year.
2. **Only two choices are structural:** enter **1 DTE** (median total +20.9k vs −4.6k for 2 DTE) and use a **100-pt wing** (+22.4k vs −2.7k for 50). **All 18 settings with 1 DTE + 100 wing are positive in total** (+21k to +57k over 2019–26).
3. The VRP filter, trend length and strike distance mostly decide *which years* are good. They are noise-level knobs, so they stay at the defaults and are not re-tuned.
4. Bad years: 2020–21 and 2025 (the median 1 DTE / 100-wing setting was negative). Expect losing years.

## NSE holidays
`kq sell-weekly` now skips NSE holidays (`config/nse_holidays.csv`, refreshed from NSE's official list by `options.weekly.refresh_holidays()`). Example: Tue 24 Nov 2026 is a holiday, so that week's expiry moved to Mon 23 Nov. The next entry is **Mon 30 Nov, 15:15–15:25** (expiry Tue 1 Dec).

## Intraday exit rules (research/sell_intraday_exits.py)
**Method:**
- Replay the 233 real trades minute by minute on NIFTY's actual expiry-day path.
- Price each leg with Black-76 at its own implied vol, solved from its real NSE entry close.
- Stress test: vol raised 30% (vol rises on big moves).
- Early exits pay exit charges plus 0.5 pt/leg slippage.

| Rule | Net (IV ×1.0) | Net (IV ×1.3) | 2019–22 / 2023–26 (×1.3) | Worst | Exited early |
|---|---|---|---|---|---|
| **hold to expiry** | **+54.4k** | **+54.4k** | +22.9k / +31.6k | −5.9k | 0% |
| stop 3× credit | +35.6k | +30.7k | +13.9k / +16.9k | −4.4k | 25% |
| stop 2× credit | +16.4k | −19.2k | | −2.3k | 47% |
| index stop at short strike | +12.9k | +4.0k | | −2.1k | 32% |
| take profit 80% | +13.8k | +13.8k | | −5.9k | 82% |
| take profit 50% | −9.6k | −28.4k | | −5.9k | 85% |

**Account risk, 30 trades/yr, IV ×1.3:**

| Rule | Rs 10k blow-up | Rs 25k blow-up | Median year |
|---|---|---|---|
| hold | 35% | 0.8% | +6.2k–7.8k |
| stop 3× | 33.5% | 0.1% | +3.4k–4.3k |

**Verdict: keep hold-to-expiry.**
- On expiry day most spreads expire worthless, so take-profits only pay exit costs.
- Stops sell at the worst moment and give up recoveries.
- The 3× stop is the only robust alternative. It roughly halves profit and barely lowers the Rs 10k risk.
- The capital is what fixes the risk, not the stop.

## Choosing the side: trend vs fixed vs ML (research/sell_side_ml.py)
For each entry day we have **both** real outcomes (the put spread and the call spread), so every side rule is scored exactly.

**Fixed sides:**

| Rule | Total | 2019–22 | 2023–26 |
|---|---|---|---|
| **20-day trend** | **+54.4k** | **+22.9k** | **+31.6k** |
| condor (both sides) | +40.2k | +9.0k | +31.2k |
| always put spread | +31.0k | +13.5k | +17.5k |
| always call spread | +9.3k | −4.5k | +13.8k |

**Walk-forward ML** (retrained each January on earlier years only; 17 daily NIFTY/VIX features; target = next-day direction):

| Rule | Total | 2019–22 | 2023–26 |
|---|---|---|---|
| logistic | +45.4k | +6.7k | +38.7k |
| LightGBM | +42.0k | +28.2k | +13.8k |
| trade only when confident | +17.7k to +22.2k | | |
| trend + ML must agree | +34.4k to +43.8k | | |

**Next-day direction hit rate:** trend 52.4%, logistic 51.1%, LightGBM 50.6%. Tomorrow's direction is essentially unpredictable from daily data.

**Verdict: keep the 20-day trend.**
- It isn't a direction forecast. It puts the short strike on the side the market is drifting away from, where big moves are less likely.
- ML adds nothing here, and filters only cut good trades.

## Out-of-market test: SENSEX weeklies (BSE, Feb 2024 → Nov 2026; research/sell_sensex.py)
**Data:** `kq download bse` (712 UDiFF bhavcopies, 335k SENSEX option rows, 167 expiries).

**The NIFTY rule unchanged, scaled to SENSEX:** 300-pt wing, 20 qty, 1.5-pt slippage. The data checks out: daily-return correlation with NIFTY is 0.984, and the credit is 15% of the wing (vs NIFTY's 14%).

| | Trades | Win% | Net | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|
| SENSEX rule | 74 | 76% | **−21.1k** | −19.7k | −4.9k | +3.6k |
| SENSEX neighbourhood (18 settings) | | | **0/18 positive** (−13k to −48k) | | | |
| NIFTY rule, same dates | 76 | 87% | +22.8k | +21.3k | +0.0k | +1.4k |
| NIFTY + SENSEX combined | 150 | 81% | +1.7k | | | |

**What this teaches (an important warning):**
- The same market on a different expiry weekday flipped a +21k year into −20k. SENSEX trades lost over half the wing in 16/74 trades, versus 7/76 on NIFTY.
- So a large part of NIFTY's result depends on *which* days happened to be entry days. It is not a universal "sell 1-DTE spreads" law.
- NIFTY itself made only +1.4k across 2025–26 (2024 carried it).
- **Not adding SENSEX.** The NIFTY rule stays a paper-trading *hypothesis* with a small, fragile edge. Live paper results now matter more than any further backtest.

## Daily (overnight) selling, tested 2 Dec 2026 (research/daily_seller.py)
The user wanted a seller that profits on most DAYS. Test: at EVERY close, sell a defined-risk spread on the nearest expiry ≥ d trading days away; buy it back at the next close (or settle if the next day is the expiry). Real NSE closes, today's charges, 0.5 pt slippage per leg per side, 2019-02 → 2026-11, 72 variants (trend spread / condor × sd 0.5/0.75/1.0 × wing 50/100 × d 1/2/3 × VRP off/1.2). Log: logs/research_daily_seller.log; table: runs/today/daily_seller.csv.
- **Result: 0/72 positive in both halves; all 36 trend-spread variants lose in total.** The best was trend sd0.75 w100 d1 VRP 1.2: 1,116 trades, 64% win, **−52,860** (−47/trade).
- **Why:** paying the entry AND exit spread on 2–4 legs every day (about 2 pts × 65 + charges) costs more than one night of theta. The weekly 1-DTE seller works because it pays costs once and lets the options EXPIRE (no exit cost) on the highest-theta day.
- Condor rows show impossible losses (−32.6k on a 50-wing condor) from stale closes on illiquid strikes; condor results are excluded, not trusted. Trend-spread worst trades match their max loss, so those rows look sound.
- **Verdict:** a daily seller is rejected. The seller brain stays the weekly 1-DTE trend + VRP spread (kq sell-weekly).
