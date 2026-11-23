# 19: Pro-positioning swing: the first buyer edge that survives every check (2026-11-24)

## The road here (same day, data already downloaded)
| Test | Data | Result |
|---|---|---|
| Intraday OI flow (build-ups, writers, volume surge) | REAL option minutes + OI, 60 days | ORB direction +2.3%/trade, but… |
| ORB breakout, one trade a day | REAL options, Aug–Nov 2026 | +40k / 54 days, but… |
| Same ORB rule, 2015–2026 | calibrated model (live VIX) | **0/12 years positive.** Aug–Nov 2026 was a lucky trend window |
| **Participant OI (FII/Pro/Client/DII positioning)** | NSE daily files 2015–2026 | **Pro contrarian: 11/12 years positive** |

## The signal (research/fii_positioning.py)
- NSE publishes, after each close, how many index futures/options each participant group holds.
- **Pro z** = Pro net index futures vs its 60-day mean/std.
- **Contrarian:** Pros very short → NIFTY tends to rise over the next 5–10 days; Pros very long → it tends to fall.
- **Tradeable test** (enter at the NEXT day's open, so no overnight lookahead): top-minus-bottom quintile 5-day return −0.81% (2015–20) / −0.52% (2021–26); 10-day −1.51% / −0.94%.
- **Positive in 11 of 12 years.**
- FII net index options agreeing is a second, independent confirmation.

## As an option strategy (research/positioning_options.py)
- **Entry:** next day 09:20, buy the option in the signal direction, ~10 trading days to expiry, premium ~Rs 140 (1 lot ≈ Rs 8k).
- **Pricing:** Black-76 at 0.85 × live VIX.

| Check | Result |
|---|---|
| Signal vs **random days** (same mechanics), hold 5 d | **+9.7 L vs −1.3 L** (signal beats random by ~Rs 1,000/trade in every exit style) |
| **REAL option prices**, 26DEC monthly, 20 signals (Nov 2025 → Nov 2026) | **+1.3 L to +1.9 L, 55–65% wins.** The model was *lower* than real (not optimistic) |
| One position at a time, Pro + FII confirm, hold 5 d, 2015–26 | **+35k/yr**, 20 trades/yr, win 42%, **avg win +11.0k (~+135%) vs avg loss −5.0k**, 8/12 years positive, max DD −75k |
| Same, with a trailing stop (−25%; after +30% keep half the peak) | +7.2k/yr, 9/12 years positive, max DD −36k |

## Honest risks
- **Losing streaks:** max drawdown −36k to −75k on 1 lot. A Rs 10k account cannot survive that, because 10+ losses in a row have happened.
  - Options: a smaller premium per trade, or more capital before going real.
- The model is an approximation. The real-price check covers 20 trades in 1 year (overlapping signals).
- **Paper-trade it** via `kq pro-signal`.

## Routine
| When | Command |
|---|---|
| Every evening after ~19:00 (NSE publishes participant OI) | `uv run kq pro-signal` → BUY CALL / BUY PUT / NO TRADE |
| Next morning 09:20 on a signal | paper-buy ~10-DTE option, premium ~140, hold ≤ 5 days |

## Sizing for Rs 10k (research/proswing_sizing.py, 96 setups, one position at a time)
**No setup keeps the max drawdown above −Rs 8k.** Losing streaks of 10+ trades are normal for a 40%-win, big-payoff strategy.

**Stops and trails were always worse:** the edge is the occasional large 5-day move, so hold 5 days.

| Premium | Per yr | Avg win | +years | Max DD | Worst yr |
|---|---|---|---|---|---|
| 140 | +35.4k | +131% | 8/12 | −75k | −42k |
| 90 | +28.6k | +163% | 9/12 | −58k | −33k |
| **60 (default)** | **+22.8k** | **+183%** | **9/12** | **−38k** | −23k |
| 40 | +17.0k | +228% | 8/12 | −30k | −16k |

All rows use Pro z ±0.84 + FII confirm, hold 5 days.

**Default: premium ~Rs 60.** Paper-track it against a **Rs 40k notional cushion**, which is what the worst 11-year streak needed.

## Daily scalping with the Pro direction (research/scalp_with_bias.py, 2015–2026, model-priced)
| Daily scalping (+30% / −15%, ≤ 3 trades, 4-DTE ATM) | Per yr | +years |
|---|---|---|
| Either side (candles decide) | −23.5k | 1/12 |
| Against the Pro bias | −22.8k | 1/12 |
| **With the Pro bias** | **+0.9k** | 5/12 |
| With bias, 1 trade, −30% stop, hold to the close | **+4.4k** | 7/12 |

Intraday captures only a slice of a multi-day 0.5–1% drift, so the 5-day swing earns ~5× more. The direction filter is still the biggest single improvement found for the daily brain.

**Now live: `SmartConfig.pro_gate = True`.**
- `kq lab` loads the bias pre-open (`proswing.active_bias`: the latest signal in the last 5 NSE files).
- When the bias is active, every persona trades only in its direction, and the reason is shown on the dashboard.
- 25 Nov 2026: bias **UP** (19 Nov signal, Pro z −0.95, FII options z +2.40), so the brain takes calls only.
