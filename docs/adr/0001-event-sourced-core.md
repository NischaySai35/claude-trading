# ADR-0001: Event-sourced core with an append-only log
Status: accepted (MVP uses JSONL; Arrow/Parquet when volume demands)
Decision: every signal, risk decision, fill and trade is appended to runs/**/events-*.jsonl with a sequence number. State (positions, PnL) is derived from fills.
Why: audit trail, replay and debugging, and the SEBI audit expectations for later.
Consequence: no in-place mutation of trade history; any report must be reproducible from the log.
