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
