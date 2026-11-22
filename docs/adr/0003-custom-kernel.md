# ADR-0003: Custom event-driven kernel; vectorbt for research only
Status: accepted; revisit at the end of Phase 3
Decision: a small custom engine (src/kitequant/engine.py) is shared by backtest and paper. nautilus_trader is reconsidered later if the kernel becomes a burden.
Why: no Zerodha adapter in nautilus; India-specific rules need custom modelling anyway; the student must understand every line.
Consequence: the fill model must stay conservative and tested (tests/test_broker_engine.py).
