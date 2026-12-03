# 14: Trade journal and lessons (learn from every trade)

How this works:
1. Every closed paper trade gets a post-mortem: what happened, why, and what could have won.
2. Each lesson becomes a **hypothesis**, not a rule change.
3. Hypotheses are tested on the 2-year data after market hours, with a walk-forward split.
4. A rule changes only if it beats the current rule on unseen data.

**Why not change rules after one bad trade?** One trade is noise. Changing a rule after every loss is curve-fitting, and it is the most common way traders "learn" their way into a worse system. This is how we learn properly.

---

## 2026-11-23 (Mon, NIFTY weekly expiry), `kq fast` Rs 10k, risk 25%, +30% / -15%

### Trade 1: LOSS, -Rs 1,104
- **What:** at 09:35 the 5-minute bar closed at 25,573, below the opening-range low of 25,670. Bought the 25550 PE at 101.90 × 65 (Rs 6,624).
- **Outcome:** NIFTY bounced right away. The stop hit 23 seconds later at 85.85. Net -Rs 1,104, including Rs 61 of charges.
- **Why it lost:**
  1. **Chased an extended move.** NIFTY had already fallen about 270 points (−1.05%) from the high in 20 minutes. The breakout bar itself was the selling climax, and we bought the exact low.
  2. **The stop was smaller than the noise.** −15% of the premium was about 16 rupees. With a delta of about 0.45, that is roughly 35 NIFTY points. After a 270-point drop, a 35-point bounce is normal, so the stop was almost certain to be hit.
  3. **Expiry-day gamma.** 0DTE premiums swing ±15% on small index moves.
- **What could have won:**
  - Waiting for a pullback or retest of the broken level (25,670) and entering on rejection there.
  - Or skipping when the breakout bar is too big compared with recent volatility.
  - Or setting the stop from the index (for example, back above the broken level) instead of a fixed premium %.
- **Hypotheses to test tonight (2y data):**
  - H1: skip the breakout if the move from the range edge already exceeds k × ATR(5m) (k = 1, 1.5, 2).
  - H2: enter on a retest of the broken range level instead of on the first close beyond it.
  - H3: put the stop on the index (back inside the range), sized to fit Rs 2,500, instead of −15% on the premium.
  - H4: on a range wider than X% (today's was 1.07%), trade mean reversion or stand aside.

### 10:06: SMART trader launched (`kq smart`, src/kitequant/smartopt.py)
The user asked for the lessons and many more inputs to be used now, not after testing. So a second paper trader runs alongside the simple one, and the two are compared at 15:30:
- **7 direction signals:** opening range, EMA9/21 trend, momentum, session average, OI positioning (PCR + call/put walls), ATM call-vs-put premium flow, and expiry max-pain pull.
- **Adaptive weights:** each minute's signals are scored against the NIFTY move 5 minutes later. Bounded to 0.2–2.5× of the prior.
- **Gates from H1/H4:**
  - chasing (more than 2.5 session-ATR from EMA21)
  - climax bar
  - chop (more than 8 EMA21 crosses in 30 min)
  - wide spread
  - stricter after 13:30 or on a VIX jump
- **Option choice:** delta-targeted strike (0.50) using live IV and Black-76 greeks.
- **H3 exits:**
  - an index-based ATR stop, converted to premium with delta and gamma
  - a hard premium stop at the Rs 2,500 cap
  - a 2R target
  - a breakeven trail after +1R
  - a stall exit, a time stop, and a 15:00 flatten
- Every minute's decision is logged to `runs/smart/decisions-YYYY-MM-DD.jsonl`, which becomes the training data for fitting the weights properly later.
- **Honest status:** untested on history. The weights are reasoned priors, not fitted. Judge it against SIMPLE over 20+ days.

### SMART trade 1: +Rs 63 (cut short by a crash, not a strategy result)
- 10:08: bought the 25600 PE at 85.45, score −0.46 (orb −0.95, session −0.91, trend −0.49).
- The process crashed at 10:09 on a Windows file lock (`status.json` replace while the dashboard was reading it). The END exit was at 87.35. Fixed with a lock-safe write.
- **SIMPLE would not have taken it:** NIFTY was inside SIMPLE's extended range (low 25,573).

### SMART trade 2: +Rs 102 (TRAIL), gave back about Rs 1,700 of open profit
- 10:10: bought the 25650 PE at 103.70, score −0.45, delta −0.54, IV 36%. Index stop at 25,681 (55 pts).
- 10:12: NIFTY fell to about 25,594 and the option reached +1R (about 130). The stop moved to breakeven, NIFTY 25,626.
- NIFTY bounced to 25,630, the trail stop hit, and it exited at 106.25. Net +Rs 102.
- **What went right:**
  - The entry was early in the move, not at the bottom.
  - The index stop never came close, and the trail meant a winner could not become a loser.
- **What could have won more:** at +1R the trade was up about Rs 1,750, and a breakeven trail gives all of it back on a normal bounce.
  - H5: take half off at +1R, or trail by 1 ATR behind the best price instead of jumping to breakeven.
  - Test on the decision logs and 2y data tonight.
- **SIMPLE would not have taken it either:** no 5-minute close beyond its range edge.

### 10:27: adaptive weights after about 1 hour of learning
- momentum 0.14 → 0.06 and flow 0.16 → 0.06 were down-weighted. Both kept flashing "bounce" signals that did not follow through in this down-trend.
- orb 0.20 → 0.28 and trend/session/oi went up.
- The learner is doing what it should: trusting the signals that work today.

### Brain trade 3: +Rs 297 (STALL), 10:26-10:41
- 25600 PE 84.60 -> 90.10. The fall paused, and the stall exit took a small profit instead of waiting for the time stop. Signals right: orb, session, trend.

### Brain trade 4: +Rs 2,336 (TARGET), 10:45-11:04
- 25600 PE 90.80 -> 127.75, score -0.42 (orb -1.00, session -0.98, trend -0.27). NIFTY kept grinding lower and hit the 2R target in 19 min.
- **What went right:** it re-entered the same down-trend after the cooldown, without chasing (price was within 2.5 ATR of its average).
- **Lesson:** in a clean one-way trend day, repeated pullback re-entries in the trend direction are where the money is. 4 of 4 brain trades were PUTs with the trend.

### 11:05: brain upgraded to 11 signals + profit lock (user request: "one brain")
- Simple trader stopped (the user wants one brain only).
- Added OI change, IV trend, Bank NIFTY (live stream) and key levels (yesterday H 25,809 / L 25,345 / C 25,801, round 100s).
- Exits: keep >= 50% of the peak once +1R, ATR trail, IV-capped target, day profit lock (arms at +Rs 2,000, stops if the day falls to half the peak).
- First live decision at 11:06: score -0.52, bank -0.90 confirming the fall.

### Brain trade 5: -Rs 1,562 (STOP), 11:06-11:08
- 25550 PE 81.85 -> 58.70. Entered 72 s after trade 4's target. **Bug:** the 11:05 restart forgot the 10-min cooldown and the day peak. Fixed (`restore_state`) with a test.
- **Why it lost:** after a long fall, NIFTY at 25,538 was only 38 pts above the biggest put-OI wall (25,500 = support). It aimed for 64 pts, more than the room to support. The OI factor was +0.38 (bullish) and was outvoted.
- **H6 (new):** skip if the room to the nearest OI wall or key level in the trade direction is less than the planned aim.
- The exit filled 3.7 pts below the planned stop (gap on a fast bounce).

### Brain trade 6: -Rs 949 (STALL), 11:21-11:36
- 25600 PE 81.40 -> 67.70, score -0.42 led by flow -0.96, bank -0.99, momentum -0.58 (short-term signals). NIFTY chopped sideways and premium decayed. The stall exit cut it at about -0.5R instead of a full stop.
- **Lesson:** an entry driven by short-term signals without trend/orb confirmation is weaker. H7: require at least one of trend/orb/session to agree.

### Brain trade 7: +Rs 2,168 (TARGET), 11:46-12:02
- 25550 PE 62.65 -> 96.95, score -0.41 (orb -1.00, session -0.98, trend -0.71). It hit +1R at 11:52 (profit lock on), then the target. This is the classic trend-pullback re-entry again.

### 12:26: user decision on the day lock
- The user chose to keep trading with the day lock re-armed from the current P&L (`--rearm-day-lock`). Day +Rs 2,456 -> stops for the day if it falls to about Rs 1,228.

### Brain trade 8: -Rs 323 (STALL), 12:38-12:53
- 25500 PE 66.40 -> 62.30, score -0.46 (orb, flow, session). It entered right on the 25,500 put wall (the H6 setup).
- NIFTY did edge lower (25,500 -> 25,493, dipping to 25,485), yet the PUT lost value. ATM IV was falling (iv_trend +0.70) and expiry-afternoon theta ate the premium. The stall exit kept the loss small (-0.3R).
- **Lesson H8:** on expiry afternoons, falling IV + theta punish option buyers. A small move in your favour still loses. Require a higher score or a larger expected move after ~12:30 on expiry days, or stop buying when IV is falling.

### Brain trade 9: +Rs 121 (STALL), 13:03-13:19
- 25450 PE 43.40 -> 46.10, score -0.51 (orb, session, oi_flow -1.00). NIFTY slid slowly (25,473 -> 25,453). The option peaked at 48.35 (+0.5R) but never reached +1R, and the stall exit banked a small win.
- **Signals right:** the trend/orb/session/OI-flow direction was right again. **The problem:** the move was too slow for an expiry-afternoon option (H8 again). A slow grind pays futures, not decaying 0DTE premium.
- **Market note:** both OI walls moved down (call wall 26,000 -> 25,500, put wall 25,500 -> 25,400). Option writers are re-positioning lower, which confirms the downtrend.

## Lessons log (only after testing)

| Date | Lesson | Tested? | Result | Adopted? |
|---|---|---|---|---|
| 2026-11-23 | Don't chase extended breakouts (H1) | pending | — | — |
| 2026-11-23 | Retest entry (H2) | pending | — | — |
| 2026-11-23 | Index-based stop (H3) | pending | — | — |
| 2026-11-23 | Partial profit or ATR trail at +1R instead of a breakeven jump (H5) | live since 11:05 (lock 50%) | — | — |
| 2026-11-23 | Skip if room to the OI wall/level < aim (H6) | pending | — | — |
| 2026-11-23 | Require a trend/orb/session agreement (H7) | pending | — | — |
| 2026-11-23 | Expiry afternoon: stricter entry / no buying into falling IV (H8) | pending | — | — |

## 25 Nov 2026 (Wed): Pro-swing CALL, paper, OPEN
- Signal (23 Nov data): Pro net futures z −1.68, FII net options z +2.33 → BUY CALL, VERY STRONG → 2 lots.
- Entered late at 11:25 (planned 09:20; login at 11:20). NIFTY 08-Dec 26900 CE, 130 qty @ 61.95 (the ask) = Rs 8,053.5. Spot 25,916.6.
- Exit: hold ≤ 5 trading days (by 2 Dec close), no stop. Budget today Rs 20k; lab runs at 20k (cap Rs 500, aim Rs 1,000).
- Post-mortem to be written at exit. Open question: what did the late entry cost vs the 09:20 price?
- 12:25 rule change on the user's order ("more aggressive, need 5k today, no loss"): balanced entry threshold 0.55 → 0.40, every loss/lock rule kept (hard cap Rs 500, lock from +Rs 1,000). Lab restarted. Evidence before the change: 0.40 lost ~10× more than 0.55 in 2023-26 replays, and the aggressive persona (0.30) was already −967 today. Judge this tonight with `kq lab-replay 2026-11-25`; revert if worse.
- **13:01 CLOSED (user: "exit now")** at the bid 38.80 → gross −3,010, charges ~68, **net −Rs 3,077**. NIFTY 25,917 → ~25,700 after entry.
- **Post-mortem.** (1) Process error (mine): the swing has no stop by design (docs/19), and that conflicts with the user's compulsory Rs 500/day loss cap. I flagged "can go to zero" but did not ask before entering. Rule from now: any trade whose worst case exceeds the remaining day cap needs explicit user OK first. (2) Late entry at 11:25 instead of 09:20, into a falling afternoon. (3) Exit was a rule override after 1.5 h of a 5-day trade, so this result says nothing about the edge itself. Hypothesis to test tonight: did late entries (after 10:30) on Pro-signal days do worse than 09:20 entries in 2015-26?
- **Hypothesis tested (13:20, research/proswing_entry_timing.py, 2015-26, 920 signals, model-priced):** late entry did NOT hurt (09:20 +793/trade, 11:30 +807, 12:30 +881), and a "don't chase" guard (skip if NIFTY already moved >0.5 sd toward the signal) LOWERED profit (11:30: +740). **Rejected, not adopted.** Today's loss was a normal losing trade (win rate ~38%).
- **Decision:** the swing's risk (losing streaks of 10, max DD −75k/lot) does not fit Rs 20k with a Rs 500/day cap. Swing moves to the lab (not counted) unless the user explicitly OKs it.

## 26 Nov 2026 (Thu): 0 live trades (paper). Why, and fixes
- Runs: 09:27–10:05 seconds brain only, stopped on the user's order, restarted 13:12 as TWO brains (user choice): minute brain + seconds brain v2, each Rs 20k with its own Rs 500 cap. Network outage 13:35–13:52 (Kite API unreachable); the stream supervisor restarted the child.
- **Minute brain, 0 trades.** (1) BUG: `kq smart` subscribes only NIFTY + options + Bank NIFTY, so futures OI, futures VWAP and stock breadth were 0 all session. It also skipped the Pro bias, the day rules and the pre-open context. Fix: the minute brain is now `kq lab --personas minute` (BASE, threshold 0.55, every feed); verified live at 14:36. (2) Normal: started 13:12, the bar rises to 0.70 after 13:30, entries stop at 14:30; max |score| was 0.36. The tested config averages ~1 trade per full day (908 in 958 replay days).
- **Seconds brain, 0 trades.** All 56 entry checks (72 logged) were blocked by the worst-case rule: 1 lot = Rs 750–840 worst case vs Rs 500 room (natural urge stop ≈ 1.6 σ ≈ 11 option pts at 1-min ATR ~24). The Rs 200 rule (average predicted move, 1–4 pts) was never reached; in replays it passed 0 of ~500 checks.
- **Fixes (user choices, 14:45):** (a) hard **money stop**: pull the stop in so 1 lot's worst case ≤ 95% of the room, never tighter than 0.5 σ; (b) the Rs 200 rule now uses **realistic upside** = 1.5 × the option's 2-min volatility × qty − charges.
- **Replay with the fixes:** 25 Nov 3 trades, net −377 (1 win +159; money stops −353, −183). 26 Nov 2 trades, net −222 (win +114 after 59 s; money stop −336 after 19 s). Pattern: wins exit early on time pressure (+Rs 110–160) while money stops cost Rs 180–350, and one loss leaves too little room for another trade. Only 5 trades, so nothing is proven.
- **Hypothesis to test (not adopted):** turn off time pressure while a trade is in profit (let winners run toward the 1.5 σ upside) so wins ≥ losses. Test on all recorded days before going live.
- **Tested 26 Nov 15:20 (research/scalp_let_winners_run.py, all 3 recorded days, about 5 h of ticks):** time pressure while in profit ×1.0 / 0.5 / 0.25 / 0.0 gave 9 / 14 / 14 / 14 trades with net −957 / −970 / −835 / −822. Average win grew from +137 to +540 (avg loss about −160 to −176), so letting winners run fixes the payoff shape. But only 2–4 of 14 trades won (14–29%), and every variant lost on every day. Differences are within noise at this sample size. **Verdict:** the entry signal's hit rate is the real problem, not the exit. Not adopted yet (default stays 1.0) pending the user's call.

## 27 Nov 2026 (Fri): two brains + one Big Move Hunter paper ticket
- 09:14 start: recorder, minute brain, seconds brain v2 (each Rs 20k, Rs 500 cap). Bug: the minute brain crashed when started before 09:15 (history request with from > to); fixed in smartopt.bootstrap.
- Pre-market: Asia strong (Kospi +3.4%, Nikkei +1.7%), US closed for Thanksgiving, crude +2.4%, INR weak 92.57, FII factor −0.71, India VIX 16.25. Pro z −0.35 (no new swing). Brain bias +1.
- 09:5x the user asked for Rs 5k today. I explained that the Rs 500 cap needs 10:1 R:R. **The user explicitly OK'd one paper ticket with about Rs 2,800 worst case**, outside both brains' caps (research/bigmove_ticket.py).
  - Rule: first 1-min close above the OR high (25,908.9) in 09:45–13:30, bias CALL.
  - 1 lot ATM CE at the ask; stop −25% / Rs 2,800, target +45%, time exit 15:15.

### Seconds brain trade 1: 25750 PE, +Rs 105 net (WIN)
- 09:52:26 → 09:53:15 (49 s). Bought 65 × NIFTY 01-Dec 25750 PE @ 127.50 and sold @ 130.15; gross +172, charges 67, **net +105**.
- Index 25,840.9 → 25,834.7 (−6 pts).
- Entry: scalp score −1.74, in the top 3.8% (bar 1.63). Realistic upside +Rs 825. Money stop 2.7 pts, worst case Rs 475 (within the Rs 500 room).
- Exit: urge 0.51 from **time pressure**, not adverse movement.
- Note: the trade was AGAINST the Pro bias (+1, calls). The scalper uses the bias only as a feature, not a gate.
- **What could have won more:** NIFTY kept falling to about 25,819 by 09:57, another 15 pts. Holding would have added roughly 6 option pts × 65 ≈ +Rs 350.
- Same pattern as 25–26 Nov: wins are cut early by time pressure.
- This supports the "no time pressure while in profit" hypothesis (26 Nov test: average win +137 → +540, but hit rate was the bigger problem). Not adopted mid-session; add 27 Nov to that test tonight.

### Seconds brain trade 2: 25850 CE, −Rs 285 net (LOSS, money stop after 6 s)
- 09:57:42 → 09:57:48. Bought 65 × 25850 CE @ 152.65 (ask) and sold @ 149.35 (bid); gross −214, charges 70, **net −285**. Day net −180.
- Entry: scalp score +1.68 vs bar 1.66 (barely in), in the Pro-bias direction. Upside claimed +Rs 1,064. Money stop 3.2 pts, worst case Rs 575 (= 95% of the 605 room).
- **Why it lost:** the index moved only −1.7 pts (about −0.85 option pts at delta 0.5), yet the option fell 3.3 pts. Most of the stop was used up by the bid-ask spread plus quote noise. The stop was hit by noise, not by a real move against us.
- **What could have won:** NIFTY was 25,846 four minutes later (+11 pts from entry), so a stop outside the noise would have been a winner.
- **Hypothesis (test tonight, not live):** a money stop narrower than about (spread + 1 s option noise) × 2 should mean SKIP, not a squeezed stop. Equivalently, require stop ≥ 1.0 σ(30 s) of the option. Check on all recorded days, including today.

### Seconds brain trade 3: 25600 PE, −Rs 190 net (LOSS, money stop after 33 s)
- 10:23:34 → 10:24:07. Bought 65 × 25600 PE (about 210 pts OTM) @ 82.15, sold @ 80.15; gross −130, charges 60, **net −190**. **Day net −369**, room left Rs 131, so the brain is effectively done for the day (charges alone are ~Rs 60).
- Entry: score −1.43 vs bar 1.30. Upside +Rs 498, below the earlier trades. Money stop only **1.5 pts** (worst case Rs 304 within the 320 room). To fit the room, the brain went far OTM AND squeezed the stop.
- Index +1.75 pts against us. The stop was hit by plain noise, again.
- **Lesson (second time today; same as trade 2):** when room is small, the brain makes trades that are structurally losing. A 1.5-pt stop on a ~2-pt-noise option is ≥ 50% to hit before any signal plays out. This is the strongest evidence yet for the "skip instead of squeeze" rule (minimum stop ≥ spread + 1 σ(30 s) of the option). Test tonight on all 4 recorded days; propose it to the user, not live mid-session.
- 10:53 the user said "stop all for some time": every process stopped (recorder, both brains, Big Move ticket, dashboard), all flat. Minute 0 trades; seconds 3 trades, −Rs 369; ticket never triggered.

## 30 Nov 2026 (Mon): two brains, late start
- 11:58 login (token from 27 Nov had expired). 11:59 start: recorder loop (525 instruments), minute brain (`kq lab --personas minute`), seconds brain v2 (`KQ_SCALP=1 kq stream --paper`), dashboard. Each brain Rs 20k, Rs 500 cap. Pro bias +1 (calls).
- 12:00 minute brain: score near 0, blocked as choppy (12 crossings of the 21-min average in 30 min, H4). VIX 15.9, put wall 25,800, call wall 26,000, max pain 25,800.
- Tomorrow (1 Dec) is the weekly expiry, so the `kq sell-weekly --paper` entry is today 15:15–15:25. Its worst case is above the Rs 500 cap, so it needs the user's explicit OK first.
- Offline test started: research/scalp_skip_not_squeeze.py (min_stop_sigmas 0.5/0.75/1.0/1.25 × time_when_winning 1.0/0.0, recorded days 23–27 Nov).

### Seconds brain trade 1: 25900 CE, −Rs 292 net (LOSS, adverse urge after 30 s)
- 12:30:06 → 12:30:36. Bought 65 × NIFTY 01-Dec 25900 CE (ATM) @ 114.80 (ask), sold @ 111.30 (bid); gross −228, charges 64, **net −292**. Room left Rs 208.
- Entry: score +2.33 vs bar 1.46 (top 7.7%), in the Pro-bias direction, rule score +0.60 (ORB 1.0, VWAP 0.8, trend 0.68). Upside +Rs 398. Worst case Rs 435.
- **Why it lost:** the index moved only −0.7 pts (25,899.8 → 25,899.1), yet the option lost 3.5 pts. Almost all of the loss is bid-ask spread plus quote noise, not a real move against us. Third time in two sessions (27 Nov trades 2 and 3).
- Note: the predicted move was tiny (+0.09 pts at 30 s, +0.34 at 300 s) against σ(30 s) of 4.7 pts. The entry came from the percentile rank alone; the models saw no edge.
- **Hypothesis (being tested, not live):** require a predicted move or upside that clearly beats the round-trip spread, and skip squeezed stops (research/scalp_skip_not_squeeze.py).

### Seconds brain trade 2: 25950 CE, −Rs 48 net (small loss, time exit after 50 s)
- 12:46:41 → 12:47:31. Bought 65 × 25950 CE (about 50 pts OTM) @ 86.20, sold @ 86.40; gross +13, charges 61, **net −48**. **Day net −340**, room left about Rs 160. The brain is effectively done for the day.
- Index +0.6 pts. The trade went nowhere and was closed on time pressure. Small room pushed it OTM again (worst case Rs 198).
- Lesson: same as 27 Nov. Once room is under about Rs 250, every trade is charges plus noise. Candidate rule: stop trading when room < 2 × charges + the minimum sensible stop. Add it to the skip-vs-squeeze test.
- **Tested 30 Nov 13:00 (research/scalp_skip_not_squeeze.py, recorded days 23/25/26/27 Nov, log logs/research_skip_squeeze_2026-11-30.log).** Baseline (min_stop 0.5, time pressure on): 12 trades, 3 wins, −1,233, 0/4 days positive. min_stop 1.0 (skip instead of squeeze): +187 with time on and +233 with time off. Time off at 0.5 gave +237; at 0.75 it gave +240. 1.25 was worse (−922 / −986). **Every positive total comes from ONE big winner (~+1,000 to +1,080) on a single day, and every variant is positive on at most 1 of 4 days.** Real signal: min_stop 1.0 doubled the hit rate (6/13 vs 3/12) and the 1.25 skip is too strict. But 4 days and ~12 trades cannot separate this from luck. **Not adopted.** Re-run when about 10 recorded days exist. Candidate default if the user wants a change now: min_stop_sigmas 1.0, time pressure unchanged (the only variant where the gain did not come from removing time pressure).

### Minute brain: 2 trades, 2 wins, +Rs 875 net
- **Trade 1, 25900 CE, +Rs 690 (TARGET).** 12:49:00 → 12:50:59. 65 @ 122.75 → 134.40, charges 68. NIFTY 25,912 broke the morning range (25,730–25,834). Score +0.60 (ORB +1.0, session +1.0, momentum +0.87), in the Pro-bias direction (UP). Index stop 11 pts, aim 22 pts. Hit +1R in 1 min, then target in 2 min.
- **Trade 2, 25950 CE, +Rs 185 (LOCK).** 13:16:00 → 13:18:09. 65 @ 114.20 → 118.05, charges 65. Score +0.57 (ORB, trend +0.74, session). Reached +1R, then the 50% profit lock closed it as NIFTY pulled back.
- **What worked:** both trades were range breakouts in the Pro-bias direction, with a high threshold (0.55) and an index-based stop outside noise (11–17 pts). Contrast with the seconds brain: the same 25900 CE bought 19 min earlier lost −292 on a 3.5-pt noise stop. **Same idea, same strike; the difference was stop width and holding time.**
- **What could have won more:** trade 2's lock exited at +3.85 pts; check tonight whether NIFTY went on to the 33-pt aim (lock 50% vs trail).
- Monitoring note (my error): the minute brain writes its trades file and log only at shutdown, so I reported "0 trades" all afternoon. Read runs/lab/minute/status.json for live trades.
- **Day total: minute +875, seconds −340 → combined +Rs 535** (paper).
- Seconds trade 2 detail (from the log): money stop was only **0.9 pts**, a squeezed stop again (the skip-vs-squeeze case).
- **Weekly credit spread: SKIPPED** (no user OK before 15:25; worst case above the cap; the preview command was blocked by a permission check). Next entry: the day before next week's expiry.
- 15:31 close: both brains ended normally; recorder loop stopped. Final (paper): minute +875 (2/2 wins), seconds −339 (0/2), combined **+Rs 536**.

## 1 Dec 2026 (Tue): two brains, weekly expiry day
- 09:26 login; 09:26:53 start: recorder loop (525 instruments), minute brain (`kq lab --personas minute`), seconds brain v2 (`KQ_SCALP=1 kq stream --paper`), dashboard. Each brain Rs 20k, Rs 500 cap. Pro bias +1 (calls).
- 09:27: NIFTY 26,008 (gap up over 26,000; yesterday's close area ~25,900). Opening range so far 25,933–26,037, about 104 pts wide. VIX 15.98. Seconds brain σ(30 s) = 12.4 pts, about 2.6× yesterday's 4.7, so expect tight-cap skips.
- Expiry day: today's NIFTY weeklies expire at 15:30, so theta and gamma are extreme after 13:00.

### Market on 1 Dec
- Gap up: high 26,074 at about 09:45, then a steady slide to a low of 25,866 by 11:30 (−208 pts). Rally to 26,019 around 12:00, back to about 25,890 by 12:30, choppy 25,870–25,990 in the afternoon. Close 25,893.
- 11:31–11:33 local internet/DNS outage (api.kite.trade could not be resolved).

### Seconds brain trade 1: 25950 PE, −Rs 373 net (LOSS, money stop after 7 s)
- 10:23:07 → 10:23:14. Bought 65 × NIFTY 01-Dec 25950 PE @ 75.20, sold @ 70.35; gross −315, charges 58, **net −373**. Room left Rs 127, so every later candidate was blocked (worst case Rs 566–599 > room). Day done at 10:23.
- Entry: scalp score −1.82 vs bar 1.75 (top 4.3%). Upside claimed +Rs 805. Money stop **3.0 pts**, worst case Rs 475. Models predicted only −0.37 pts at 30 s against σ(30 s) of 8.5 index pts.
- **Why it lost:** the index moved +2.65 pts against us, which is noise, yet the option fell 4.85 pts. The 3-pt stop sat inside 1 σ of option noise on expiry day.
- **What could have won:** the direction was RIGHT. NIFTY fell another ~75 pts to 25,866 by 11:30, so with a stop outside the noise the put would likely have paid several hundred rupees.
- **4th time in 3 sessions** (27 Nov ×2, 30 Nov ×2, now 1 Dec) that a squeezed stop inside the noise turned a right or flat call into a −Rs 190 to −375 loss. Under the tested candidate rule (min_stop_sigmas 1.0, "skip instead of squeeze") this trade would have been skipped. Re-run research/scalp_skip_not_squeeze.py with 1 Dec added (now 6 recorded days).

### Minute brain: 0 trades, and BLIND from 11:32 to 15:05 (bug, fixed)
- 09:37–11:32: best scores were PUT −0.55 to −0.62 between 11:01 and 11:29 (ORB −1, VWAP −1, session −1). All 5 were blocked by the Pro gate (bias UP, calls only). In hindsight a put at about 25,900 had ~35 pts left to the 11:30 low, then the market rallied 150 pts. The Pro gate is a multi-year tested rule; one day is not a reason to change it.
- **Bug:** after the 11:31 DNS outage its websocket went silent and KiteTicker never reconnected. Nothing noticed: the process stayed "alive", its status showed NIFTY frozen at 25,881, and it missed the whole afternoon, including the 12:00 rally in the Pro direction. The recorder and the seconds brain have watchdogs and recovered within 1–2 minutes.
- **Fix (2 Dec night):** `stream_loop` (fastopt.py) now has a watchdog: no ticks for > 90 s in market hours → `KiteTickStream.restart()` rebuilds the socket in place (retries every 90 s; open positions stay managed, not force-closed). Test: tests/test_fastopt.py::test_stream_loop_watchdog_reconnects_on_silence. Full suite passes.
- Monitoring lesson (mine): I should have noticed the frozen NIFTY value in status.json. From now on, check the status `nifty` value against the recorder/seconds brain, not just the timestamp.

### Day total (paper): minute 0, seconds −373 → **−Rs 373**

## 2 Dec 2026 (Wed): two brains + new health monitor, late start
- 10:55 login; 10:56 start: recorder loop (525 instruments), minute brain (with the new reconnect watchdog), seconds brain v2, dashboard. Each brain Rs 20k, Rs 500 cap. Pro bias +1 (calls). `kq doctor`: ALL CHECKS PASSED.
- New: `python -m kitequant.healthmon` (log logs/health_<day>.log, runs/health/status.json) checks every 20 s: each brain's status is fresh, its NIFTY is not frozen > 3 min (the 1 Dec failure), both brains' NIFTY agree within 20 pts, recorder wrote within 60 s, dashboard up. It also logs each trade open/close.
- 10:58: NIFTY 25,576, about −317 pts (−1.2%) from yesterday's 25,893 close and below the opening range (25,655–25,814). VIX 16.2. A strong down day, but the Pro bias allows calls only, so the minute brain cannot take puts.
- 11:03:10 ALL processes died when the Claude session restarted (nohup children of Claude's shell; stream exit 1073807364 = console closed). No open positions. 11:05–11:07 restarted DETACHED via new scripts/start_day.ps1 (+ start_day.sh, idempotent). First attempt skipped 3 pieces because the "already running?" check matched its own query; fixed. About 3 minutes lost.

### Seconds brain trade 1: 25600 PE (08-Dec), −Rs 270 net (LOSS, time exit after 46 s)
- 11:12:43 → 11:13:29. Bought 65 × NIFTY 08-Dec 25600 PE (ATM) @ 205.85, sold @ 202.90; gross −192, charges 79, **net −270**. Room left Rs 230.
- Entry: scalp score −2.09 vs bar 1.84 (top 5.2%). Upside claimed +Rs 515, money stop 3.7 pts, worst case Rs 475. **Predicted move 0.0 pts and edge Rs 0**: the models saw nothing, and the entry came from the percentile rank alone.
- **Why it lost:** NIFTY moved −0.1 pts (25,592.35 → 25,592.25), so the trade never had a move. The −2.95-pt option loss is pure bid-ask spread plus quote drift, and charges are higher (Rs 79) on a Rs 206 premium. Exit came from time pressure.
- **What could have won:** nothing at that moment. NIFTY sat in a 10-pt range (25,589–25,598) for minutes afterwards. The right action was SKIP.
- **Pattern, now 5 of the last 7 seconds-brain trades:** entries with ~0 predicted move lose spread + charges (30 Nov #1 and #2, 1 Dec, today). The candidate rule "require predicted move or edge to beat the round-trip spread + charges" (from 30 Nov) gets more support. Test it tonight together with skip-not-squeeze; not changing live rules mid-session.
- Health monitor bug found and fixed: it re-announced the same open position every tick (mark/peak changed); it now keys on symbol + entry time.
- 11:33–11:35 another local DNS outage (api.kite.trade unresolvable). The health monitor flagged seconds brain + recorder at 11:34:50; both self-restarted and were back by 11:35:10. The minute brain kept live prices (its NIFTY matched the seconds brain at 11:35:50), so the 1 Dec blind-feed bug did not recur.

### Seconds brain trade 2: 25350 PE (08-Dec), +Rs 43 net (small WIN, time exit after 46 s)
- 12:29:21 → 12:30:07. Bought 65 × 25350 PE (about 210 pts OTM) @ 107.15, sold @ 108.80; gross +107, charges 64, **net +43**. Day −227, room ~Rs 273.
- Entry: score −1.21 vs bar 1.19 (top 7.7%), predicted edge Rs 0, money stop **0.9 pts** (squeezed to fit the Rs 230 room; worst case Rs 218).
- **Why it won:** NIFTY dipped 4.6 pts (25,561.9 → 25,557.3) in the put direction before the 0.9-pt stop was touched. Luck of path; the stop was inside the noise, as in the 27 Nov / 30 Nov / 1 Dec losers.
- **What could have won more:** the time exit at 46 s took +1.65 pts. The gross +107 was cut to +43 by charges: a small move cannot pay Rs 64 of charges.
- Note: a win does not validate the squeezed stop or the zero-edge entry. Same rules as the losers; the outcome is path luck. Keep the tonight tests (cost gate, min stop 1 σ) as planned.

### Seconds brain trade 3: 25750 CE (08-Dec), −Rs 67 net (charges only; giveback exit after 32 s)
- 12:32:53 → 12:33:25. Bought 65 × 25750 CE (about 180 pts OTM) @ 148.40, sold @ 148.45; gross +3, charges 70, **net −67**. Day −294, room Rs 206.
- Entry: score +1.34 vs bar 1.22, predicted edge Rs 0, money stop 1.3 pts (worst case Rs 259).
- **Why it lost:** the direction was RIGHT. NIFTY rose 6.35 pts (25,571.65 → 25,578.0), but the OTM option (delta ~0.3) gained under 2 pts, then gave it back, and the giveback urge sold it flat. The whole loss is charges.
- **What could have won:** an ATM strike (delta ~0.5) on the same move is about +3 pts ≈ +Rs 200 gross. The squeeze to fit the small room pushed it OTM, where a 6-pt move cannot beat Rs 70 of charges.
- Today's 3 seconds trades: index moves −0.1, −4.6 (right), +6.35 (right). The direction was right 2 of 3 times, yet the net is −294. **The direction call is not the problem; the trade structure (OTM + charges + spread + 30-s horizon) is.**
- **Re-test 2 Dec 12:40 (research/scalp_skip_not_squeeze.py, all 7 recorded days 23 Nov–2 Dec morning, log logs/research_skip_squeeze_2026-12-02.log):** baseline (min_stop 0.5, time on) 28 trades, 6 wins, **−2,297**, 0/7 days positive. Best variant min_stop 1.0 (skip instead of squeeze): 29 trades, 9 wins, **−737**, 1/7 days positive. Every variant loses in total and on at least 6 of 7 days. **Verdict:** skip-not-squeeze cuts the seconds brain's loss by about 2/3 (hit rate 21% → 31%) but does NOT make it profitable. The scalper has no edge after spread + charges at a 30-s horizon. This supports pausing it (proposed to the user) and moving capital to premium selling. If it keeps running, min_stop_sigmas 1.0 is the better default.
- **13:41 USER DECISION: seconds brain PAUSED (practice mode), and build a premium-SELLING brain to replace it.** Evidence: 7-day replay, every stop variant loses; live 10 trades, 2 wins, about −Rs 1,600; the direction was often right but spread + charges dominate at a 30-s horizon. Mechanism: the file runs/stream/PAUSE (new RiskConfig.pause_file, live only) makes can_enter return "paused"; the brain keeps deciding, learning and logging. Delete the file to resume. Seconds brain day final: 3 trades, −Rs 294.
- 14:00 seller research done (docs/17 addendum): daily overnight selling 0/72 variants positive in both halves; rejected. The seller brain = the weekly 1-DTE trend spread (`kq sell-weekly`), next entry Mon 7 Dec 15:15–15:25 (expiry Tue 8 Dec). Worst case ~Rs 5–6k per trade, so it needs the user's explicit OK and a separate budget.
- 15:05 minute brain ended normally (0 trades, Rs 0). Its log shows the KiteTicker reconnected itself at 11:33 (attempts 1–2), so no blind feed today. Health monitor gave a false 'dead' alert at 15:06; fixed (minute brain treated as ended after 15:05).
- 15:18 health ALERT 'seconds brain NIFTY frozen 180 s': NOT our feed. Kite's own LTP for NSE:NIFTY 50 was also stuck at 25,597.85 from 15:15:01, while NIFTY futures (25,730) and the recorder kept updating, so the index itself stopped printing on Kite's side. Paused and flat, so no impact. Monitor idea (not urgent): before a 'frozen' alert, compare with Kite LTP / futures to tell a market-side freeze from our own.
- 15:28 'feeds agree' ALERT (gap 77.8 pts) was a false alarm: the minute brain stopped at 15:05 (last NIFTY 25,592) while the index resumed printing and closed near 25,670. Fixed: the feeds check now runs only until 15:05.
- 15:31 close: seconds brain "session end: 3 trades, day net Rs -294"; recorder done (5.41M ticks in the 11:34 file). The 15:32 'seconds brain dead' alert was the normal session end; the monitor now treats both brains' scheduled stops (15:05 minute, 15:30 seconds) as expected.

### Day total 2 Dec (paper): minute 0 (0 trades), seconds −294 (3 trades: −270, +43, −67) → **−Rs 294**
- **Cost-gate test 2 Dec (research/scalp_cost_gate.py, 7 recorded days; 2 Dec only up to ~14:00, log logs/research_cost_gate_2026-12-02.log):** baseline −2,297 (28 trades, 0/7 days positive). Gate 1× (live stop 0.5): **−723**, 11 trades, 4 wins, 3/7 days positive, the best "days+" of any variant so far. Stop 1.0 alone −737 (1/7). Stop 1.0 + gate 1×: −873 (2/7). Gate 2× trades almost never (2 trades). **No variant is profitable.** The gate cuts losses about 70% by skipping zero-edge trades, but the trades that remain do not beat their costs. Confirms the pause. The seconds brain stays in practice mode and these candidates keep running in the nightly test as new days arrive.
- Nightly test 2026-12-02 (runs/nightly/2026-12-02.md, 7 days): LIVE -2,297 (baseline); skip<1sigma -737 (better but not profitable); cost_gate_1x -723 (not enough unseen days); skip<1sigma+gate_1x -873 (not enough unseen days); let_winners_run -792 (PROPOSE to user).

## 3 Dec 2026 (Thu): minute brain live; seconds brain in practice mode
- 11:12 login; 11:13 start via scripts/start_day.ps1 (detached): recorder loop (525 instruments), minute brain (Rs 20k, Rs 500 cap), seconds brain (PAUSED: practice mode, logs decisions, no trades), dashboard, health monitor. `kq doctor` ALL CHECKS PASSED. The 15-min check and nightly crons were still alive in this session. Startup alerts at 11:13:25 were last night's stale status files; all OK by 11:14:07.
- 11:14: NIFTY 25,641, below the opening range (25,723–25,820) and about −30 from yesterday's ~25,670 close. VIX 15.4. Pro bias +1 (calls only).
- Nightly test 2 Dec (7 days, runs/nightly/2026-12-02.md): `let_winners_run` was flagged PROPOSE (unseen 4 days +31 vs LIVE −1,340), but +31 over 4 days is about zero and the total is −792. Not strong enough to un-pause; tighten the verdict rule to require unseen net ≥ +Rs 100/day.
- 11:35 Wi-Fi drop again (3rd day: 1 Dec 11:31, 2 Dec 11:33, 3 Dec 11:35). ROOT CAUSE found: the DHCP lease from the router (192.168.1.1) is exactly 24 h. Windows logs 'WLAN limited connectivity' at about 11:34 each day and re-obtains the lease (today 11:37:13, expires 4 Dec 11:37:13). Seconds brain and recorder recovered by 11:36:49; the minute brain was unaffected. Proposed fix: ipconfig /release + /renew after the close (~15:45) so the lease expires outside market hours, or a longer lease / DHCP reservation in the router.
- 12:20 USER APPROVED ('yes to all'): (1) Wi-Fi DHCP lease renew at 15:46 today, after the close; (2) weekly seller in PAPER on its own Rs 10k budget, worst case ~Rs 6k/trade accepted. Dry run OK: 'SKIP (not an entry day: enter on 2026-12-07)'. Scheduled entry Mon 7 Dec 15:17 and settle Tue 8 Dec 15:52; saved to memory so it survives session restarts.
- Minute brain Pro-gate log 3 Dec: strongest signals were PUTs blocked by the Pro bias (UP). 11:39–11:40 PUT −0.67 at ~25,585: NIFTY then fell to ~25,488 by 12:47 (−97, likely a WIN missed). 12:46–12:47 PUT −0.71 at 25,488 (the day's high-conviction signal) came at the exact low: NIFTY bounced ~+120 by 13:40 (likely a LOSS avoided). One each; keep counting gate-blocked signals with their outcomes before any change.
- 15:18 'NIFTY frozen' alert again: Kite's NSE:NIFTY 50 LTP stuck at 25,613.65 from 15:15:01 (futures 25,790 trading), the same as 2 Dec. A market-side pattern on 2 of 2 days; the health monitor now skips the frozen-index check after 15:15.
- 15:46 Wi-Fi DHCP lease renewed (approved 3 Dec): obtained 3 Dec 15:46:13, expires 4 Dec 15:46:13 (was ~11:37, mid-market). Same IP 192.168.1.12 from 192.168.1.1; api.kite.trade ping OK (5-7 ms). The lease now expires after the close; tomorrow's 11:3x drop should not happen.
