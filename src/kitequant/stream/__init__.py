"""Streaming brain (v2): continuous, multi-timescale, tick-driven. See docs/23-streaming-brain.md.

CORE modules: `ticks` (sources), `book` (per-second state), `features` (EWMA bank),
`vecpricing` (vectorised Black-76 IV) and `bench` (latency). PAPER only: nothing here places orders.
"""
# REUSE-CHECKED: stream|ewma|microprice|ofi|Tick|implied_vol across repo -> core.types.Tick is a
# frozen datetime/symbol tick without depth; options.pricing is scalar bisection. New package per
# docs/23 contract (epoch-second, token-keyed, numpy-vectorised).

from kitequant.stream.book import SecondBook, Universe
from kitequant.stream.features import HALF_LIVES, FeatureEngine, FeatureVector
from kitequant.stream.ticks import MinuteReplaySource, ReplaySource, Tick, TickSource

__all__ = [
    "HALF_LIVES",
    "FeatureEngine",
    "FeatureVector",
    "MinuteReplaySource",
    "ReplaySource",
    "SecondBook",
    "Tick",
    "TickSource",
    "Universe",
]
