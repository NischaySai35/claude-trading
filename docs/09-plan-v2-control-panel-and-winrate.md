# 09: Plan v2: control panel + the honest route to a higher win rate

## The user's goal
1. A software you **configure**: pick an instrument, strategy, timeframe and risk. Compulsory inputs are required, optional ones have defaults, and you control it from the dashboard.
2. An **80% win rate**.

## What the real data says about 80% (experiment, 2026-11-22)
ORB on 2 years of real NIFTY, with only the target changed (edge-to-cost rule off for the experiment):

| target / stop | trades | win rate (after charges) | per trade | 2y total |
|---|---|---|---|---|
| 2.0 | 473 | 33.2% | −₹760 | −₹3.59L |
| 1.0 | 473 | 50.5% | −₹706 | −₹3.34L |
| 0.5 | 473 | 51.4% | −₹632 | −₹2.99L |
| 0.3 | 473 | 37.0% | −₹697 | −₹3.30L |
| 0.2 | 473 | **0.4%** | −₹661 | −₹3.13L |

A round trip costs about ₹1,003 (about 15 NIFTY points). **Any "win" smaller than about 15 points is a loss after charges.** Shrinking the target can't push the win rate up. Past a point it pushes it down.

**So the only honest route to a high win rate is selectivity:** take only setups whose estimated probability of winning *after charges* is high, and skip the rest. You get fewer trades, each better on average. This is "meta-labelling" (López de Prado). It must be measured **out of sample** (walk-forward), or the number is fiction.

**Commitment:** the software will show the *measured* trade-off ("at confidence ≥ X: N trades, win rate W%, expectancy ₹E") on data the model never saw. It will never claim a win rate it didn't measure that way. If 80% is reachable at some threshold with a positive expectancy and enough trades, the curve will show it. If not, it will show that honestly.

## Work plan (this build)

### A. Control panel (matches the user's vision)
- `config/profile.yaml`: the user's choices.
  - **Compulsory:** instrument, capital, mode.
  - **Optional with defaults:** strategy, timeframe, risk per trade, daily/weekly/drawdown limits, target/stop, ML filter on/off plus minimum confidence.
- **Guardrails** (hard limits in code, not editable):

  | Setting | Allowed range |
  |---|---|
  | risk per trade | 0.25–2% |
  | daily loss | 0.5–5% |
  | weekly loss | ≤ 10% |
  | drawdown | ≤ 25% |
  | timeframe | {1, 3, 5, 10, 15, 30, 60} min (warning below 5) |
  | edge-to-cost | ≥ 2× |

- `kq paper` / `kq backtest` read the profile; command-line flags still override it.
- **Dashboard "Settings" tab:** edit the profile in a form, with validation. Changes apply at the *next* session start, never mid-session. The kill button stays.
- **Instruments:** NIFTY/BANKNIFTY futures, plus liquid stocks for intraday. Equity sizing is by risk and notional (shares), not lots. Options stay out of scope until defined-risk spreads (Phase 7).

### B. Better "brain" (the win-rate route)
- **FeatureTracker:** one feature implementation used by both research and live, computed only from past bars (no look-ahead). Features:
  - opening-range width
  - gap
  - breakout strength
  - time of day
  - prior-day return/range
  - 5-day realised volatility
  - trend vs 20-day average
  - day of week
  - signal direction
- **Meta-labeller:** LightGBM estimates P(trade wins after charges) from those features.
- **Walk-forward evaluation:** train on the past (≥ 1 year), predict the next month, roll forward. Only out-of-sample predictions are scored.
- **`kq research winrate`:** prints the threshold → (trades, win rate, expectancy, total) curve, out of sample.
- **`MetaFilterStrategy`:** wraps any strategy. In paper it only passes signals with P ≥ the profile's `min_confidence`.
- **New primary strategy:** VWAP mean-reversion (fade stretched moves back toward VWAP/TWAP).
- **Promotion rule unchanged:** a filtered strategy goes to paper only if it passes the research gate *out of sample*.

### C. Later (unchanged roadmap)
Telegram alerts; NSE holidays; Parquet storage; regime model; LLM news layer (shadow only); live adapter + watchdog runner + VPS.

## Definition of done for this build
- Profile, guardrails and dashboard settings are working and tested.
- Walk-forward win-rate curve produced on real NIFTY data and reported honestly.
- Tomorrow's paper session still works (all tests green, `kq doctor` passes).

---

## Results of this build (2026-11-22, evening)

### Built
- **Control panel:**
  - `config/profile.yaml` (compulsory: instrument, capital, mode; everything else optional) and `src/kitequant/profile.py`.
  - Hard **guardrails**: a 50%-risk profile is rejected, for example.
  - **Dashboard Settings tab**: edit the profile safely; it applies at the next session.
  - Command-line flags override the profile.
- **Risk:** new `max_trades_per_day` rule. Cash-equity sizing is in shares (by risk and capital), not lots.
- **Brain:**
  - `VwapReversion` strategy.
  - `FeatureTracker` (15 point-in-time features, shared by research and live).
  - LightGBM meta-labeller.
  - `MetaFilterStrategy` (confidence gate).
  - `kq winrate`: walk-forward study plus model saving.
- **Tests:** 55 (profile guardrails, no-look-ahead features, walk-forward trains only on the past, max trades/day).

### Walk-forward win-rate study, real NIFTY, 2 years (only months the model never trained on)

| Strategy | Filter | Trades | Win rate | ₹/trade |
|---|---|---|---|---|
| ORB 1:1 | none | 196 | 52.6% | −498 |
| ORB 1:1 | P ≥ 0.60 | 76 | 57.9% | −308 |
| ORB 1:1 | **P ≥ 0.70** | 33 | **60.6%** | **−168** |
| ORB 2:1 | P ≥ 0.55 | 37 | 43.2% | −200 |
| VWAP reversion | none | 181 | 18.8% | −1,444 |

**Honest reading:**
- The ML filter **does** separate better trades from worse ones out of sample: about +8 points of win rate and roughly 66% smaller losses.
- But the underlying setups have **no positive edge after charges**, so filtering only reduces losses.
- **80% was not reached** at any threshold with enough trades to trust (≥ 30).
- **Nothing passes the gate.** The ML filter stays OFF in the profile.

### What would actually move the needle next (ordered)
1. **Longer holding periods** (daily/positional futures): moves are much larger than the ₹1,003 charge, so costs shrink as a share.
2. **Richer information** the model doesn't have yet: India VIX, futures OI build-up and basis, FII/DII flows, global cues (GIFT Nifty, US futures, USDINR, crude), event calendar. This is the "inter-asset / big player" data from the original vision.
3. **Other instruments:** liquid stocks (cheaper per-trade charges at small size) and defined-risk option spreads (Phase 7).
4. **More data:** every paper day adds real ticks, and more months make the walk-forward more trustworthy.
