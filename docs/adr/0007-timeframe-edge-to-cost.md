# ADR-0007: 15-minute decision clock and the edge-to-cost rule
Status: accepted
Decision: decisions are made on 15-minute bars (1-minute data is for execution and features). The risk kernel rejects any entry whose expected gross move is below 3x the round-trip cost including slippage.
Why: a NIFTY futures round trip costs about 15.4 points after Apr-2026, more than a typical 1-minute move (docs/04 §3).
