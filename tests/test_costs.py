# REUSE-CHECKED: test_costs|CostModel tests across repo -> none (new repo)
"""Cost model vs the Researcher's worked examples (docs/04 §3). If Zerodha's calculator
disagrees, update config/costs.yaml, not these formulas."""

from __future__ import annotations

from datetime import date

import pytest

from kitequant.core.types import Instrument, Segment, Side
from kitequant.costs import CostModel

NIFTY_FUT = Instrument("NIFTY-FUT", Segment.FUT, "NFO", 65, 0.1, 1800)
NIFTY_OPT = Instrument("NIFTY-OPT", Segment.OPT, "NFO", 65, 0.05, 1800)
EQ = Instrument("EQ", Segment.EQ_INTRADAY, "NSE", 1, 0.05, 100000)
D = date(2026, 6, 1)


def test_nifty_future_round_trip_after_apr_2026(costs: CostModel) -> None:
    rt = costs.round_trip(NIFTY_FUT, 65, 26000.0, 26000.0, D)
    assert rt.total == pytest.approx(1003.0, abs=1.0)
    assert rt.stt == pytest.approx(845.0, abs=0.01)  # STT dominates (~84%)
    assert costs.breakeven_move(NIFTY_FUT, 65, 26000.0, D) == pytest.approx(15.4, abs=0.1)


def test_nifty_future_before_stt_hike_is_cheaper(costs: CostModel) -> None:
    rt = costs.round_trip(NIFTY_FUT, 65, 26000.0, 26000.0, date(2026, 3, 2))
    assert rt.stt == pytest.approx(338.0, abs=0.01)
    assert rt.total < 520


def test_nifty_option_round_trip(costs: CostModel) -> None:
    rt = costs.round_trip(NIFTY_OPT, 65, 150.0, 150.0, D)
    assert rt.total == pytest.approx(70.3, abs=0.5)
    assert rt.brokerage == 40.0


def test_equity_intraday_one_lakh(costs: CostModel) -> None:
    rt = costs.round_trip(EQ, 200, 500.0, 500.0, D)
    assert rt.total == pytest.approx(82.7, abs=0.5)


def test_stt_only_on_sell_for_futures(costs: CostModel) -> None:
    buy = costs.leg(Segment.FUT, Side.BUY, 65, 26000.0, D)
    sell = costs.leg(Segment.FUT, Side.SELL, 65, 26000.0, D)
    assert buy.stt == 0 and sell.stt > 0
    assert buy.stamp > 0 and sell.stamp == 0


def test_zero_qty_costs_nothing(costs: CostModel) -> None:
    assert costs.leg(Segment.FUT, Side.BUY, 0, 26000.0, D).total == 0


def test_no_version_before_first_effective_date(costs: CostModel) -> None:
    with pytest.raises(ValueError):
        costs.version_for(date(2020, 1, 1))
