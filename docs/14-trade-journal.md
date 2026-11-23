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
