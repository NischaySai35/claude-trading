# 01: Reality check (Skeptic agent's findings)

> Read this before anything else. It is why the plan looks the way it does.
> Figures were checked by the agents as of **Nov 2026**. Re-check them against primary sources (SEBI, NSE, the Zerodha brokerage calculator and Kite docs) before relying on them in code. All of them live in `config/costs.yaml` and `config/market_rules.yaml`, never hard-coded.

## 1. "70–90% accuracy, always profitable" is the wrong goal

**Expectancy, not win rate, decides profit:**

`E = p × AvgWin − (1 − p) × AvgLoss − Costs`

| Strategy | Win rate | Avg win | Avg loss | Cost | Expectancy |
|---|---|---|---|---|---|
| "Accurate" scalper | 85% | ₹300 | ₹2,000 | ₹60 | **−₹105 / trade** |
| Trend follower | 35% | ₹3,000 | ₹1,000 | ₹60 | **+₹340 / trade** |
| OTM option seller | 90% | ₹500 | ₹6,000 | ₹60 | **−₹210 / trade** |

- A high win rate is easy to fake. Tight targets, wide stops or naked option selling all produce one, together with rare large losses.
- No strategy profits in every regime. Momentum loses in ranges, mean-reversion loses in trends, and volatility-selling loses in shocks. A strategy with no losing regime would be arbitrage, and co-located HFT firms take those in microseconds.
- Edges decay. Published anomalies lose a large share of their returns after publication (McLean & Pontiff, 2016). Selling the same signal to many users makes the decay faster.

**Rule:** this project never states or advertises an accuracy number. Targets are out-of-sample, after-cost expectancy with confidence intervals, plus drawdown limits.

## 2. Scalping costs in India (after the Budget 2026-27 STT hike, from 1 Apr 2026)

STT is now **0.05% on the futures sell side** and **0.15% on the options sell premium**. Brokerage is ₹20 per order (F&O). GST is 18% on brokerage plus exchange and SEBI charges. Exchange transaction charges are about 0.035% of premium (options), about 0.0017% (futures) and about 0.003% (cash). Stamp duty applies on the buy side.

| Trade | All-in round trip | Typical 1-minute move | Verdict |
|---|---|---|---|
| 1 lot NIFTY futures (about ₹16L notional) | **about ₹950, roughly 14–15 index points** | about 10 points | Costs exceed the typical move |
| 1 lot NIFTY ATM option at ₹100 | about ₹1.1–1.3 per unit including spread | about ₹5 of premium | Needs a **~62% win rate just to break even** |
| ₹1L large-cap equity intraday | about 0.10–0.13% | about 0.08% (1σ) | Costs exceed the typical move |

**Conclusion: 1-minute scalping is close to mathematically dead for retail traders.** The primary decision timeframe moves to **15-minute bars with holds of 1 hour to 1 day**, plus **1–5 day positional** futures trades.

## 3. The base rate

- **FY25:** about **91%** of individual F&O traders lost money; aggregate net loss about ₹1.06 lakh crore (SEBI study).
- **FY26:** **87.7%** lost money; aggregate loss about ₹91,685 crore.
- **Intraday cash, FY23:** **71%** lost money, and **76%** of traders under 30 lost money. Among people making more than 500 trades a year, the loss rate was **80%**. Trading costs added another 57% on top of losses.

"We use AI" does not explain why this system would land in the 9–12% minority. Many of the losing traders already use bots and indicators.

## 4. Speed

- **Retail path** (home or VPS → Zerodha OMS → RMS → exchange): **tens to hundreds of milliseconds**, with jitter at the open and on expiry days.
- **Co-located HFT:** **microseconds**.
- The Kite WebSocket sends **5-level depth snapshots**, not true tick-by-tick data. Order-flow and queue features are therefore only approximations.

## 5. LLMs and multi-agent systems: where they help, and where they hurt

**Where they hurt:**
- **Too slow for the hot path.** One LLM call takes seconds. A multi-agent debate takes 10–60 seconds.
- **Non-deterministic and prone to hallucination.** Results can't be reproduced or audited.
- **Look-ahead contamination.** The model already "knows" how 2022–2025 turned out, so backtesting an LLM on historical news measures memory, not skill. See "Profit Mirage" (arXiv 2510.07920), arXiv 2605.24564 (up to 67% of returns vanish once memorised dates are suppressed), and Look-Ahead-Bench (arXiv 2601.13770). Filtering inputs by date does **not** fix this, because the knowledge is in the weights.
- **Prompt injection.** Crafted news or social-media text could steer an agent that is able to place orders.

**Where they help:**
- Triage of NSE/BSE filings: material or not, which tickers are affected.
- Risk flags around events.
- A daily regime brief for the human trader.
- Journalling and post-mortems.
- Research assistance and writing code and tests.

**Rule:** an LLM never places, sizes or modifies an order. It can only *reduce* risk: lower size, or put a stock on a do-not-trade list. It can also supply features to models that are validated **forward only**.

## 6. ML pitfalls the pipeline must defend against

- **Overfitting and multiple testing.** Testing roughly 45 configurations on 5 years of daily data is almost guaranteed to produce an in-sample Sharpe of about 1 by luck alone (Bailey et al., 2014). Every trial must be logged, and promotion requires a **Deflated Sharpe Ratio** and a **Probability of Backtest Overfitting (PBO)** check.
- **Non-stationarity.** The market's rules changed in 2024–2026: lot sizes, weekly expiries, STT twice, and the algo framework. Old data comes from a different market.
- **Label leakage.** Common sources are full-sample normalisation, filling at the same bar's close, overlapping labels (use purged k-fold with an embargo) and wrong news timestamps.
- **Survivorship bias.** Use point-in-time F&O lists and instrument masters, not today's lists.
- **Model choice.** Gradient-boosted trees usually beat deep nets on tabular financial features (Grinsztajn et al., NeurIPS 2022). Start with logistic regression and LightGBM.

## 7. "Big player mindset", news and emotion: what is real

- **Measurable but slow** (end-of-day, useful as daily regime filters):
  - FII/DII flows and participant-wise OI
  - PCR, India VIX and the IV skew
  - Bulk and block deals, delivery %
  - Filings with exact timestamps
- **Not achievable at retail scale:**
  - Reading big players' intent intraday. Their orders are sliced and hidden on purpose.
  - Using social-media "emotion" as a 1-minute signal.
  - Trading on headlines. Machines price news within seconds, so a free RSS feed arrives too late.
- **Realistic use of news:** risk control. Cut size or sit out around RBI, CPI, Fed and earnings announcements, and around unexpected filings.

## 8. Legal and regulatory constraints (India)

SEBI's 4 Feb 2025 retail algo framework is **fully in force since 1 Apr 2026**:
- API trading only through the broker, with a **static IP** whitelisted even below the threshold.
- Exchange registration above **10 orders/sec per exchange**.
- An **algo ID on every order**.
- A **daily 2FA login**.
- Market orders converted to market-protection orders.
- **Black-box algo providers must be SEBI-registered Research Analysts.** An "AI decides" product is a black box by definition.
- Algo providers are empanelled with exchanges through brokers.

**Distributing this to other people as a product means a regulated business**, with RA/IA rules, empanelment and Zerodha platform approval. Never collect other people's passwords or TOTP secrets: that breaks broker terms and creates DPDP Act and security liability. Never advertise accuracy or assured profits; SEBI acts against this.

**Phase 1–6 scope: personal use only, your own account, white-box, under 10 orders/sec, static IP, manual daily login.**

## 9. What counts as success instead

- Out-of-sample **net expectancy** above 0, with a confidence interval
- **Profit factor** above 1.2–1.3 after costs
- **Deflated Sharpe** above 0.95 and **PBO** below 0.2
- Beating the random-entry, simple-rule and buy-and-hold-NIFTYBEES **baselines**
- A small, bounded gap between live and modelled slippage
- **Zero** operational incidents: no unprotected positions and no runaway orders
- **A documented negative result ("no edge after costs at timeframe X") is a successful research outcome.** It also costs less than losing real money.

## Sources

- SEBI FY25 F&O study: https://www.business-standard.com/markets/news/net-losses-of-traders-in-fo-widens-in-fy25-sebi-study-125070701221_1.html
- FY26 87.7% figure: https://www.businesstoday.in/personal-finance/story/87-7-of-fo-traders-lost-money-in-fy26-despite-sebi-curbs-why-retail-investors-keep-losing-567419-2026-11-14
- SEBI intraday study: https://www.sebi.gov.in/media-and-notifications/press-releases/jul-2024/sebi-study-finds-that-7-out-of-10-individual-intraday-traders-in-equity-cash-segment-make-losses_84948.html
- SEBI algo framework extension: https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html
- Zerodha explainer: https://zerodha.com/z-connect/business-updates/explaining-the-latest-sebi-algo-trading-regulations
- Fyers, April 2026 rules: https://support.fyers.in/portal/en/kb/articles/what-are-the-new-sebi-rules-for-retail-algo-trading-from-april-01-2026
- STT hike: https://www.businesstoday.in/markets/story/stt-hike-on-fo-trades-to-take-effect-from-april-1-trading-costs-to-rise-522428-2026-03-26
- Exchange charges: https://zerodha.com/marketintel/bulletin/391488/revision-in-transactions-charges-from-1st-october-2024
- Profit Mirage: https://arxiv.org/abs/2510.07920v1 · Look-Ahead-Bench: https://arxiv.org/pdf/2601.13770 · https://arxiv.org/abs/2605.24564
- From memory, not re-fetched: Bailey & López de Prado (Deflated Sharpe, 2014); Bailey et al. (PBO, 2014/2017); Harvey, Liu & Zhu (2016); McLean & Pontiff (2016); Grinsztajn et al. (2022)
