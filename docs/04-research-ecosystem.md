# 04: Verified research and ecosystem (Researcher agent, as of 22 Nov 2026)

Every claim here was checked against the web. **UNVERIFIED** marks anything that could not be confirmed from a primary source. Rules and rates change often, so re-check them before coding them into `config/`.

## 1. Zerodha Kite Connect

**Plans**
- **Personal (free):** orders, GTT, portfolio. **No live data or historical data.**
- **Connect (₹500/month per app):** adds WebSocket streaming and historical candles; the historical add-on is no longer charged separately. From Nov 2026, Developer Credits renew the plan if your monthly brokerage is ₹500 or more. ([pricing](https://support.zerodha.com/category/trading-and-markets/kite-api/articles/what-are-the-charges-for-kite-apis))

**Login** ([docs](https://kite.trade/docs/connect/v3/user/))
1. Browser login with password and TOTP.
2. You receive a `request_token`.
3. Call `/session/token` with `checksum = SHA256(api_key + request_token + api_secret)`.
4. You receive an `access_token`, which **expires at 06:00 the next day**.

Zerodha **does not endorse auto-login**, so plan on one manual login every morning.

**WebSocket** ([docs](https://kite.trade/docs/connect/v3/websocket/))
- 3,000 instruments per connection, 3 connections per key.
- Modes: `ltp`, `quote` and `full` (5-level depth).
- These are **snapshots, not tick-by-tick** data.

**Rate limits** ([docs](https://kite.trade/docs/connect/v3/exceptions/))

| Limit | Value |
|---|---|
| Quote calls | 1/s |
| Historical calls | 3/s |
| Orders and other calls | 10/s |
| Orders per minute | 400 |
| Orders per day | 5,000 |
| Modifications per order | 25 |

**Historical data**
- Minute candles go back to about 2015.
- Each request window is capped: 1-minute candles 60 days, 5-minute 100 days, 15-minute 200 days. UNVERIFIED for 2026.
- **Expired F&O contracts are generally unavailable** (UNVERIFIED). **Record your own ticks and option chains from day 1.**

**Orders**
- Types: `MARKET`, `LIMIT`, `SL`, `SL-M`.
- Products: `MIS`, `NRML`, `CNC`, `MTF`.
- Validity: `DAY`, `IOC`, `TTL`.
- `autoslice` splits orders above the freeze quantity.
- `tag` takes up to 20 characters.
- **Since 1 Apr 2026, MARKET and SL-M orders with `market_protection=0` are rejected.**
- GTT supports single and OCO triggers, which place LIMIT orders only.

**Contract specs**
- NIFTY lot size is **65** and BANKNIFTY **30** (since 30 Dec 2025).
- Freeze quantities were revised about 6 times in 2026. **Load them daily from the NSE contract file. Never hard-code them.**

**Libraries and tools**
- **pykiteconnect** ([GitHub](https://github.com/zerodha/pykiteconnect)): MIT, the official SDK.
- **Kite MCP server** ([zerodha/kite-mcp-server](https://github.com/zerodha/kite-mcp-server)): MIT, written in Go.
  - The hosted version at `mcp.kite.trade` is **read-only apart from GTT**.
  - A self-hosted copy running on your own key exposes `place_order`.
  - **Use it for research, monitoring and journalling with Claude. Do not put it in the order path.**

## 2. SEBI and exchange rules

The governing circular is **SEBI, 4 Feb 2025, "Safer participation of retail investors in Algorithmic trading"** ([circular](https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html)). The timeline was extended ([circular](https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html)), and the rules have been **fully in force since 1 Apr 2026**.

- **Static IP** is required for **API order placement only**. Streaming data and reading the order book work from any IP. You can register a primary and a secondary IP and change them once a week. A dynamic home IP will not work, so use a VPS. ([Zerodha](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip))
- **Order-rate threshold:** at **10 orders per second or less** per exchange segment (placements, modifications and cancellations combined), you need no exchange registration. Above that, the algo must be registered and gets an algo ID. Zerodha allows only one API key per user to run an unregistered algo below 10 orders per second.
- **White box vs black box:** a white-box algo discloses its logic. A **black-box provider must be a SEBI Research Analyst**, write a research report for each algo, and re-register whenever the logic changes. ([Zerodha explainer](https://zerodha.com/z-connect/business-updates/explaining-the-latest-sebi-algo-trading-regulations))
- **Distributing the software:** vendors must be **empanelled with the exchanges** and act as the broker's agents, and **every vendor strategy must be registered**. Open APIs are prohibited, and OAuth/2FA is mandatory. → **Personal use is fine. A product needs empanelment and registration, plus an RA licence if it is black-box.**

**F&O structure changes**
- **Nov 2024:** one weekly expiry per exchange, minimum contract size ₹15–20L, and extra ELM on expiry day.
- **Feb 2025:** option premium collected upfront.
- **Apr 2025:** intraday position-limit monitoring.
- **Sep 2025:** **NSE expiries move to Tuesday, BSE to Thursday.**
- **2026:** consultations on expiry settlement and strikes are pending (UNVERIFIED final outcome). → **Keep expiries and calendars data-driven.**

**SEBI loss studies**

| Study | Share of traders who lost money | Notes |
|---|---|---|
| Intraday cash, FY23 | 71% | 80% among very frequent traders |
| F&O, FY22–24 | 93% | |
| F&O, FY25 | 91% | |
| F&O, **FY26** | **87.7%** | ₹91,685 cr lost in total; options caused 92% of losses; 59% of index-options turnover is on expiry day ([SEBI PDF](https://www.sebi.gov.in/sebi_data/attachdocs/aug-2026/1787233601328.pdf)) |

## 3. Costs (Zerodha, after the 1 Apr 2026 STT hike, [charges](https://zerodha.com/charges/))

| Charge | Equity intraday | Futures | Options |
|---|---|---|---|
| Brokerage | 0.03% or ₹20 (lower) | 0.03% or ₹20 | ₹20/order |
| STT (sell side) | 0.025% | **0.05%** | **0.15% of premium** |
| NSE transaction charge | 0.00307% | 0.00183% | 0.03553% of premium |
| SEBI fee | ₹10 per crore | ₹10 per crore | ₹10 per crore |
| Stamp duty (buy side) | 0.003% | 0.002% | 0.003% |
| GST | 18% on brokerage + exchange charge + SEBI fee | same | same |

**Worked round trips** (NIFTY at 26,000, lot of 65):

| Trade | Total cost | Break-even before slippage |
|---|---|---|
| 1 lot NIFTY option at ₹150 | **≈ ₹70** | ≈ 1.1 premium points per unit (0.72%) |
| 1 lot NIFTY futures | **≈ ₹1,003** (STT is 84% of it) | **≈ 15.4 NIFTY points**. This was about 7.6 points before April 2026, so futures scalping costs have **doubled**. |
| ₹1 lakh equity intraday | **≈ ₹83** | ≈ 0.083% |

**Break-even win rate = (L + C) / (W + L)**, where W is the average win, L the average loss and C the round-trip cost. A NIFTY futures scalp with a +20-point target, a −20-point stop and C = 15.4 points needs an **88.5% win rate just to break even**.

## 4. Open-source ecosystem (GitHub stats as of 22 Nov 2026)

| Category | Project | Stars / license | Use it? |
|---|---|---|---|
| Event-driven engine | **nautilus_trader** | 31.7k, LGPL | Strong option later. There is no Zerodha adapter, so the custom kernel comes first. |
| Vectorised research | **vectorbt** | 9.9k, Commons-Clause | ✅ For sweeps and quickly killing ideas |
| Legacy | backtrader | 23.8k, GPL; unmaintained since 2024 | ❌ |
| Other engines | LEAN (Apache), zipline-reloaded (daily-bar), backtesting.py (AGPL), bt | — | Reference only |
| Crypto bots | freqtrade, hummingbot, jesse | — | Borrow ideas only (dry-run mode, hyperopt, FreqAI) |
| India broker bridge | **OpenAlgo** (marketcalls) | 3.0k, AGPL | Reference architecture with 39 brokers and an MCP server. Its AGPL licence matters if you ever distribute. |
| NSE data | jugaad-data, nsepython | — | EOD bhavcopy. Scraping is fragile and has terms-of-use issues. nsepy is dead. |
| ML research | **Microsoft qlib** | 50.5k, MIT | Ideas and pipelines. Its default data is China-market. |
| RL trading | FinRL, TensorTrade | — | ❌ for production; RL overfits |
| Advanced finance ML | mlfinlab | — | Frozen. Implement López de Prado's methods yourself. |
| Portfolio optimisation | skfolio, Riskfolio-Lib | BSD | Later, for portfolio work |
| LLM agent frameworks | TradingAgents (123k), ai-hedge-fund (64.8k), FinGPT, FinRobot | — | Ideas for the pre-market debate. **All daily-horizon demos and leakage-prone.** |
| Time-series foundation models | Chronos-2, TimesFM 2.5, Moirai, TimeGPT | — | ❌ for alpha (see §6) |
| Technical analysis | **TA-Lib** (BSD), polars_ta, pandas-ta-classic | — | ✅ TA-Lib. The original pandas-ta repo is **gone** (404). |
| Storage | **DuckDB + Parquet** (MIT); QuestDB, ClickHouse, TimescaleDB | — | ✅ DuckDB + Parquet first |
| Messaging | Redis Streams, NATS (Apache), ZeroMQ; Kafka is overkill | — | ✅ Redis now, NATS later |
| Sentiment | ProsusAI/finBERT; India-tuned variants (finbert-sentfin, F1 ≈ 0.76 self-reported) | — | Cheap news triage before or alongside Claude |
| MCP servers | Zerodha Kite MCP, OpenAlgo MCP, Alpaca MCP (US), QuantConnect MCP | — | Research and monitoring with Claude |

**Licensing:** if you might distribute later, prefer permissive components (MIT, Apache or BSD licences). The GPL and AGPL projects above (OpenAlgo, backtesting.py, backtrader, freqtrade) impose conditions on distribution.

## 5. Data sources (India)

**Prices**
- **Kite:** live data and minute history.
- **TrueData / Global Datafeeds:** NSE-authorised tick vendors, roughly ₹1.5–2.6k/month (UNVERIFIED).
- **NSE direct:** tick-by-tick data. Expensive.
- **NSE bhavcopies:** free EOD data, including options EOD and OI.

**Option chain:** Kite quotes or the WebSocket. **Archive it yourself every day.**

**News**
- NSE/BSE corporate announcements, with exact timestamps. This is the most valuable source.
- ET and Moneycontrol RSS feeds (terms of use apply).
- GDELT (free, updated every 15 minutes).
- NewsAPI (the free tier is delayed).

**Flows and volatility**
- **FII/DII data** is provisional and published **after market close**, so it can only be a next-day feature.
- **India VIX** can be streamed through Kite.

**Global cues**
- **GIFT Nifty** trades about 23.5 hours a day from 2 Nov 2026, but is not on Kite; you need another vendor.
- USDINR (NSE CDS) and MCX crude are available through Kite.
- US index futures and DXY need a foreign data source.

**Social sentiment:** there is no good free source. Low priority.

## 6. Performance evidence

**ML at short horizons**
- **Fischer & Krauss (2018):** an LSTM edge on the S&P 500 dropped to about zero after costs from 2010 onwards.
- **LOBCAST (arXiv 2308.01915):** all 15 deep limit-order-book models degraded on new data.
- Realistic out-of-sample direction accuracy is around 51–55% (UNVERIFIED as a consensus figure).

**Time-series foundation models**
- **arXiv 2611.12141** (Nov 2026, preregistered): **0 of 160** setups beat a no-change forecast on ES/NQ futures at 5–120 minute horizons.
- **arXiv 2511.18578:** negative out-of-sample R², and the models lost to LightGBM and CatBoost.

**LLM agents**
- **Profit Mirage (arXiv 2510.07920):** backtest returns evaporate after the model's knowledge cutoff.
- **Look-Ahead-Bench (arXiv 2601.13770).**
- **LiveTradeBench (arXiv 2511.03628):** benchmark rank does not predict trading skill.
- **Nof1 Alpha Arena (real money):** 4 of 6 LLMs lost money, through overtrading and fees.

**Retail day trading**
- **Brazil:** 97% of persistent day traders lost money. ([paper](https://ideas.repec.org/p/fgv/eesptd/525.html))
- **Taiwan:** under 1% were predictably profitable. ([paper](https://www.escholarship.org/content/qt7k75v0qx/qt7k75v0qx.pdf))

## Constraints this research puts on the design

1. **Manual daily login.** The token expires at 06:00.
2. **Static IP VPS for live orders.** Data and paper trading can run on the laptop.
3. **A global token bucket** that stays well below 10 orders per second, 400 per minute and 5,000 per day, and at most 25 modifications per order.
4. **No unprotected MARKET or SL-M orders.** Use LIMIT or IOC orders with `market_protection` set.
5. **Your own account only** until a legal review is done.
6. **Record ticks and option chains from day 1.** Kite has no expired-options history.
7. **Costs are built in from the first backtest.** A NIFTY futures round trip is about 15.4 points.
8. **Contract specs are loaded daily from NSE/Kite files.** Lots, freeze quantities and expiry days change.
9. **Judge models by expectancy after costs**, using walk-forward and purged cross-validation.
10. **LLMs stay out of the tick path**, and are judged only on data after their training cutoff.
11. **Prefer permissive licences** if you might distribute later.
