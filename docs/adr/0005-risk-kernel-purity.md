# ADR-0005: Pure risk kernel with final veto
Status: accepted
Decision: src/kitequant/risk.py does no I/O and has no ML or LLM imports. Exits that reduce a position are never blocked. Limits can be tightened at runtime but never loosened (RiskLimits.tightened).
Consequence: property-based tests guarantee that approved quantities respect every limit.
