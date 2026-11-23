# 15: The options brain, the brain lab and the data lake (built 2026-11-23)

Everything here is **paper trading**. No order code exists. Every fill is simulated from live or historical prices.

## 1. The options brain (`kq smart`, src/kitequant/smartopt.py)
It trades NIFTY expiry-day (0DTE) options with Rs 10,000. It buys **one lot (65)** of a CALL (betting NIFTY goes up) or a PUT (betting it goes down). It does no option selling and no hedging. A defined-risk spread is on the roadmap.

### 16 signals (each −1 bearish … +1 bullish)
| Signal | Source | Measures |
|---|---|---|
| orb | NIFTY 1-min | position vs the 09:15–09:30 range |
| trend | NIFTY 1-min | EMA9 vs EMA21 |
| momentum | NIFTY 1-min | last 5-min move |
| session | NIFTY 1-min | price vs today's average |
| oi | option chain (90 s poll) | PCR and room to the call/put OI walls |
| flow | option ticks | ATM call vs put premium change |
| maxpain | option chain | expiry-afternoon pull toward max pain |
| oi_flow | option chain | fresh put writing (+) vs call writing (−), ~10 min |
| iv_trend | option ticks | rising ATM IV = fear (−) |
| bank | NIFTY BANK ticks | confirmation from banks (~35% of NIFTY) |
| levels | Kite daily | room to yesterday's H/L/C and round 100s |
| futoi | NIFTY future ticks | OI build-up: long build-up / short covering / short build-up / long unwinding |
| vwap | NIFTY future ticks | futures price vs its real volume-weighted average |
| breadth | 50 stock ticks | share of the 50 stocks above their open + top-10 heavyweight push |
| global | Yahoo (pre-open) | last US close, US VIX, crude, USD/INR |
| fii | NSE participant OI (pre-open) | FII index-futures long share + its change |

**Weights:**
- Start from priors, then adapt every minute toward the signals that predicted the NIFTY move 5 minutes later (bounded 0.2–2.5×).
- In the lab, half of yesterday's learned weights carry over to the next day.

### Gates (a trade needs |score| ≥ 0.40, or ≥ 0.55 after 13:30, AND no gate)
- **Opening guard:** no entries before 09:45. On the 23 Nov replay, the 09:36 whipsaw cost Rs 2,694.
- **Whipsaw:** blocks a trade if a recent 1-min bar of 2.5+ base-ATR went against the trade.
- **Chasing / climax (H1):** price too far from its average, or a huge last-5-min range.
- **Chop (H4):** too many crossings of the 21-min average.
- **Core agreement (H7):** at least one of range/trend/session must agree.
- **Room (H6):** skip if an OI wall or key level is closer than 60% of the planned move.
- **Other gates:** wide spread, VIX jump (stricter), cooldown, daily loss stop (35%), day profit lock (arms at +Rs 2,000, stops if the day falls to half its peak).

### Option, size and exits
- **Strike:** delta ≈ 0.50 using live IV (Black-76), affordable, tight spread. Always 1 lot.
- **Stop:** on the NIFTY level (1.2× ATR, converted to premium with delta and gamma). There's also a hard premium stop at the Rs 2,500 cap.
- **Target:** the IV-implied 30-min move (between 1.2× and 2× risk).
- **After +1R:** a profit lock that keeps 50% of the peak, plus a 1-ATR trail.
- **Other exits:** a stall exit, a 30-min time stop, and a flat at 15:00.

## 2. The brain lab (`kq lab`, `kq lab-replay`, `kq lab-synth`; src/kitequant/lab.py, labsynth.py)
| Persona | Style |
|---|---|
| **balanced** | THE main brain (settings above) |
| aggressive | threshold 0.30, 35% risk, 3R target, no chop filter, 3-min cooldown |
| deep | at least 8 of 16 signals must agree, 35% risk, 2.5R target, 40-min hold |
| contrarian | arms on a stretched 15-min move (2+ base-ATR), fades it on the next reversal bar |

- **`kq lab`:** all personas live on ONE websocket (Kite allows 3). Streams NIFTY, NIFTY BANK, the NIFTY future, 50 stocks and about 50 options.
- **`kq lab-replay DAY`:** real minute history (index, bank, VIX, options with OI, future with OI, 50 stocks). It only works for days whose option contracts are still listed, i.e. days we record from now on.
- **`kq lab-synth --start --end`:** **model-priced** options (Black-76 + VIX skew) over hundreds of days from the data lake. **Use it to rank settings, not to forecast rupees.**

### First evidence (23 Nov, real-option replay of the full day)
| Persona | v1 | +guards/futures/breadth | +H6/H7/contrarian fix |
|---|---|---|---|
| deep | −1,670 | +332 | **+1,446** |
| contrarian | 0 trades | 0 trades | **+1,440** |
| aggressive | −5,881 | −1,984 | −566 |
| balanced | −3,726 | −3,688 | −3,688 |

**One day proves nothing.** The live +Rs 2,254 started at 10:06, after the 09:36 whipsaw. The full-day replay of the same brain lost money. Judge only on many days (lab-synth) plus 20+ live lab days.

### Many-day evidence: 467 days (Jan 2025 → 20 Nov 2026), model-priced 0DTE options
| Persona | Trades | Win % | Net Rs | Rs/trade | Max DD |
|---|---|---|---|---|---|
| deep | 1,226 | 47% | −74,182 | −61 | −88,494 |
| balanced | 1,993 | 44% | −1,10,188 | −55 | −1,30,050 |
| contrarian | 2,042 | 43% | −1,37,903 | −68 | −1,42,761 |
| aggressive | 4,589 | 45% | −2,52,092 | −55 | −2,91,997 |

**Diagnosis:**
- Friction is about Rs 92 per round trip (about Rs 60 charges + about Rs 32 spread). Net is −Rs 55, so the **gross edge is about +Rs 37/trade**.
- The signals carry a small real edge, but friction is 2.5× bigger. More trades means more losses (aggressive is the worst).
- Every persona loses in most quarters.

**Caveats:**
- Model prices: every day is treated as 0DTE, so gamma and decay are overstated.
- No OI, futures or breadth inputs in this test.

**Implications (next experiments):**
1. Far fewer, higher-conviction trades (threshold 0.5–0.7).
2. Hold for bigger moves (rr 3, longer hold) so each trade's move dwarfs the Rs 92.
3. Enter with limit orders inside the spread.
4. Defined-risk premium **selling** (the weekly condor was the only positive-expectancy setup in docs/12).
5. Walk-forward ML weights to grow the gross edge.

### Threshold sweep + out-of-sample check (model-priced)
| Setting | 2025-01..2026-11 (selected here) | 2023-01..2024-12 (unseen) |
|---|---|---|
| balanced, threshold 0.40 (current) | −1,10,188 (1,993 trades) | −1,75,776 (2,075 trades) |
| balanced 0.50 | — | −88,662 (910) |
| balanced 0.55 | **+7,486** (439, +17/trade) | **−16,560** (469, −35/trade) |
| balanced 0.60 | — | −15,146 (164) |
| deep 0.55 | +4,003 (212) | −17,919 (244) |
| 0.70 | 0 trades | — |
| 3R target / 60-min hold alone | worse (−1,32,696) | — |

**Verdict:**
- The 2025–26 profit at 0.55 was selection luck. It did not survive unseen years.
- **Robust lesson:** a higher threshold cuts losses about 10× in both periods. Fewer trades means less friction.
- But no setting of this intraday 0DTE option-buying design is reliably profitable after costs.

**Decisions:**
- (a) Default the threshold to 0.55 for live paper. It's the robust loss-reducer, not a profit claim.
- (b) Main research shifts to:
  1. walk-forward ML weights on the lake (grow the gross edge);
  2. defined-risk premium selling (weekly condor, docs/12);
  3. daily trend (docs/11).
- Keep live paper logging: real OI/breadth/futures inputs were missing from this test.

### ML persona (Qlib-style LightGBM, docs/16), 2023-01..2026-11, model-priced, 958 days
- **Model quality:** out-of-sample 2019–2026 (130k decision points), IC +0.043. At |score| ≥ 0.2 the direction hit 55.3%, capturing +8 NIFTY pts per 30 min (friction ≈ 3 pts).
- **Replay result:**

| Persona | Trades | Net Rs | Rs/trade | By year 2023 / 24 / 25 / 26 |
|---|---|---|---|---|
| balanced (threshold 0.55) | 908 | −9,074 | −10 | −19.2k / +2.6k / +2.9k / +4.6k |
| ml (threshold 0.20) | 357 | −21,719 | −61 | −1.3k / −9.4k / +0.2k / −11.3k |
| deep (threshold 0.35) | 2,467 | −1,42,865 | −58 | all negative |

**Reading:**
- The ML model predicts the index (a real IC), but 0DTE option buying with these exits gives the edge back to theta plus friction.
- **balanced at 0.55 is close to breakeven and positive in 3 of the 4 years.**
- **Next:**
  - express the ML / balanced signal through a cheaper vehicle (debit spreads, next-week options with less theta);
  - add the ML probability as a *filter* on balanced (meta-labeling) instead of a standalone score.

## 3. The data lake (`kq download …`, src/kitequant/datalake.py, data/lake/)
| Source | What | History |
|---|---|---|
| Kite minute | 19 key indices, 50 NIFTY stocks, ~120 other NSE indices | 1-min back to **2015** |
| Kite futures | continuous NIFTY / BANKNIFTY / FINNIFTY / MIDCPNIFTY, 1-min and daily with OI | max |
| Kite options | every live NIFTY/BANKNIFTY contract within ±12% of spot, 1-min with OI | contract life |
| Kite daily | every NSE equity (~2,000) | 15y |
| NSE archives | F&O bhavcopy (every contract EOD + OI), equity bhavcopy, participant OI and volume (FII/DII/Pro/Client) | **2015 →** |
| Yahoo | 42 global series: US/EU/Asia indices + futures, VIX, yields, crude, gold, FX, crypto | daily max, hourly 2y |

Plus the **live recorder** (`kq record`): about 159 instruments with 5-level depth and OI, written to data/raw/YYYY-MM-DD/.

Downloads are resumable. Re-run the same command to continue. `uv run kq download nse|kite|global`.

## 4. Daily runbook (from 24 Nov)
| Time | Command |
|---|---|
| after 06:00 | `uv run kq login` (manual 2FA) |
| ~09:00 | `uv run kq doctor` |
| 09:05 | `uv run kq record` (terminal 1, full-market recorder) |
| 09:05 | `uv run kq lab` (terminal 2, all 4 personas, paper) |
| 09:05 | `uv run streamlit run apps/dashboard.py` → tabs "Rs 10k options brain" / "Brain lab" |
| evening | `uv run kq lab-replay YYYY-MM-DD` (real-option replay of the day), review journal docs/14 |
| day before expiry, 15:15–15:25 | `uv run kq sell-weekly --paper` (real-premium-validated trend credit spread, docs/17) |
| day after expiry | `uv run kq sell-weekly --settle` |

Kite allows 3 websockets. lab + record + (paper futures OR smart) is the maximum.
