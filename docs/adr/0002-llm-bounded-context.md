# ADR-0002: LLMs restricted to bounded, risk-reducing context
Status: accepted
Decision: LLM agents never place, size or modify orders. Their output is limited to a size multiplier in [0,1], a do-not-trade list, or model features. It is schema-validated and logged.
Why: latency (seconds), non-determinism, hallucination, prompt injection, look-ahead contamination (docs/01 §5).
Consequence: every strategy must pass its gates with the LLM layer switched off.
