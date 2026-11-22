# ADR-0008: Independent watchdog and the resting-SL invariant
Status: accepted (logic done; Kite runner in Phase 6)
Decision: every entry gets a resting stop immediately (SimBroker brackets; live: SL-limit/GTT within 2s, or flatten). A separate watchdog process reads broker truth and can cancel, flatten and set the sticky KILL file.
