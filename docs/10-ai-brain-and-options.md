# 10: The AI brain + options engine

## What you asked for
"Put a brain as smart as Claude *inside* the software: reasoning, analysis, debate, planning. Make it ready for big option wins (like 2000%)."

## What was built (22 Nov 2026)

### 1. The AI brain: a Claude-powered trading desk inside the software

🟢 **Plain English:** Every hour during market hours (you choose the interval), the software holds a meeting of 7 AI specialists, all running on Claude Opus 5.5:

| # | Specialist | Job |
|---|---|---|
| 1 | Market-structure analyst | Trend, levels, VWAP, opening range, volatility |
| 2 | Derivatives analyst | India VIX, futures basis, option chain (PCR, max pain, OI walls, IV) |
| 3 | News & macro analyst | Headlines, events, global cues. Today it says plainly when these are missing |
| 4 | Bull researcher | Strongest honest case for going long |
| 5 | Bear researcher | Strongest honest case for going short or staying out |
| 6 | Risk manager | Attacks both sides, caps the size, can say "stand aside" |
| 7 | Head trader / judge | Weighs the whole debate and writes the plan: bias, conviction, regime, size, levels, which strategies are allowed, an options idea (defined-risk only), reasoning, and what would prove it wrong |

🔧 **Technical:**

| Module | What it does |
|---|---|
| `brain/context.py` | Point-in-time multi-timeframe brief. Missing data is labelled `NOT AVAILABLE - do not assume` |
| `brain/live.py` | Pulls recent bars, India VIX, futures basis and the option chain from Kite |
| `brain/agents.py` | The debate pipeline |
| `brain/runner.py` | Runs the debate on a background thread and gates trading only in `apply` mode |

How `brain/agents.py` runs the debate:
- **Order:** 3 analysts run in parallel, then bull and bear in parallel, then the risk manager, then the judge.
- **Output:** every answer is a **schema-validated** Pydantic object (`client.beta.messages.parse`).
- **Model settings:** `claude-opus-5-5`, adaptive thinking, effort `low` for analysts and `high` for the judge.
- **Caching:** all 7 calls share one cached system prefix (instructions + market context).
- **Refusals:** server-side refusal fallback is on (`fallbacks="default"`).
- **Clamp:** a deterministic step makes sure the plan can only **reduce** risk (size ≤ the risk manager's cap ≤ 1; any "stand aside" wins).
- **Budget:** a daily USD budget is enforced and persisted (`runs/brain_budget.json`).
- **Failures:** any error produces a neutral plan.

**Modes** (in `config/profile.yaml` → `brain.mode`, or `kq paper --brain ...`):

| Mode | What it does |
|---|---|
| `off` | Default |
| `shadow` | The brain debates and logs every plan to `runs/paper/brain-YYYYMMDD.jsonl`. **Trading is unaffected.** This is how we find out whether it actually helps. |
| `apply` | The latest fresh plan can **shrink or block** new entries. It never creates or enlarges a trade. The risk kernel still has final veto. |

### 2. Options engine

🟢 **Plain English:** The software now reads the live NIFTY option chain the way a trader does: open interest, implied volatility, put-call ratio, max pain, and where the biggest call and put positions sit. For any option bet it shows **exactly** what you can lose, what you can win, and how likely the market thinks the needed move is.

🔧 **Technical:**

| Module | What it does |
|---|---|
| `options/pricing.py` | Black-76 price and Greeks, bisection implied vol, lognormal probabilities |
| `options/chain.py` | Live Kite chain (±N strikes), PCR(OI), max pain, OI walls, ATM IV; `record()` appends to `data/options/` to build our own options history |
| `options/payoff.py` | **Defined-risk only** (long call/put, bull call / bear put spreads). Max loss, max gain, breakeven, P(profit), move → return → probability table. Naked selling is deliberately not implemented. |

### The "2000%" reality, from the live engine
NIFTY at about 25,750, 3 days to expiry, IV 12%. Buy the 300-point OTM call at about ₹20.7 (₹1,346 per lot):

| NIFTY move by expiry | Return on premium | Market-implied chance |
|---|---|---|
| +1% | −100% | 17.9% |
| +2% | +938% | 3.4% |
| **+3%** | **+2,181%** | **0.3%** |

So **2000% is real, and it needs a ~3% move in 3 days, which the market prices at about 0.3%.** People who made 2000% are visible. The many more who lost 100% on the same bet aren't (survivorship bias). The software's job is to make these bets **only when the brain has a reason to think the move is likelier than the market implies**, sized so a total loss is tiny: at most 1% of capital, and the AI's options idea is capped there too.

## Honest validation plan (why the brain starts in shadow)
- An LLM can't be backtested on past data: it may already know what happened (look-ahead contamination, docs/01 §5).
- So the brain is tested **forward only**: shadow mode for **at least 60 trading days**, logging every plan.
- Then we compare: did trades the brain would have blocked lose more than the ones it allowed? Did its bias beat a coin flip? Did its option ideas have a positive expected value?
- Only if the evidence is positive does it move to `apply`. Until then it's a smart *advisor*, not the decision-maker.

## Cost
- Claude Opus 5.5 is $4 per million input tokens and $20 per million output tokens; cache reads are $0.20.
- One debate is 7 calls. Expect roughly $0.3–1 per debate, depending on thinking length.
- Hourly debates over a session (about 6) cost about $2–5/day.
- The hard cap is `brain.daily_usd` (default **$5/day**). When it's reached, the brain returns a neutral plan.

## Setup (one time)
1. Get a Claude API key at https://console.anthropic.com.
2. Add `ANTHROPIC_API_KEY=...` to `.env` (gitignored; never share it).
3. Test with `uv run kq brain` (one live debate, about $0.5).
4. Enable shadow mode: set `brain: mode: "shadow"` in `config/profile.yaml`.

## Commands

| Command | What it does |
|---|---|
| `uv run kq brain --dry-run` | Shows exactly what the AI would read (no cost) |
| `uv run kq brain` | One live 7-agent debate, then prints the plan |
| `uv run kq paper --brain shadow` | Paper trading with the brain logging plans |
| `uv run kq chain` / `kq chain --record` | Live option chain / save a snapshot |
| `uv run kq option-idea --live --structure long_call --otm 300` | Payoff and probability of an option bet |

## What makes the brain smarter next (ordered)
1. **News feed:** NSE/BSE corporate announcements and an RBI/CPI/Fed event calendar (the news analyst is currently blind).
2. **Global cues:** GIFT Nifty, US index futures, USDINR, crude, DXY.
3. **FII/DII and participant-wise OI** (end of day), for the "big players" view.
4. **Memory:** the brain reads its own past plans and outcomes (journal), so it learns which of its calls worked.
5. **Brain → options:** price the judge's options idea on the live chain automatically and log its expected value, so options ideas get forward-validated too.
