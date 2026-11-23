# REUSE-CHECKED: test_weekly across repo -> none (tests options/weekly.py with a synthetic chain)
from __future__ import annotations

from datetime import date, datetime, time

from kitequant.core.timeutil import IST
from kitequant.options.chain import OptionQuote, summarise
from kitequant.options.weekly import is_entry_day, plan_trend_spread, prev_weekday


def chain(exp: date, spot: float) -> object:
    import math

    qs = []
    for k in range(int(spot) - 1000, int(spot) + 1001, 50):
        tv = 80 * math.exp(-abs(k - spot) / 120)  # smooth time value, richest at the money
        put = max(0.0, k - spot) + tv
        call = max(0.0, spot - k) + tv
        qs.append(OptionQuote(float(k), False, round(max(put, 0.05), 2), 1e5, 1e4, None))
        qs.append(OptionQuote(float(k), True, round(max(call, 0.05), 2), 1e5, 1e4, None))
    return summarise("NIFTY", exp, spot, qs)


def test_entry_day_skips_weekend() -> None:
    assert is_entry_day(date(2026, 11, 20), date(2026, 11, 23))  # Fri -> Mon expiry
    assert not is_entry_day(date(2026, 11, 19), date(2026, 11, 23))
    assert prev_weekday(date(2026, 11, 23)) == date(2026, 11, 20)


def test_uptrend_rich_vol_sells_put_spread_with_defined_risk() -> None:
    exp = date(2026, 12, 1)
    now = datetime.combine(date(2026, 11, 30), time(15, 20), tzinfo=IST)
    p = plan_trend_spread(
        chain(exp, 25500.0), 25500.0, 0.18, 0.12, [25000.0] + [25500.0] * 20, now, 65
    )
    assert p.decision == "TRADE", p.reason
    short, long_ = p.legs
    assert not short.call and short.qty == -1 and long_.qty == 1
    assert short.strike - long_.strike == 100
    assert 0 < p.max_loss_pts < 100


def test_skips_when_options_not_rich() -> None:
    exp = date(2026, 12, 1)
    now = datetime.combine(date(2026, 11, 30), time(15, 20), tzinfo=IST)
    p = plan_trend_spread(chain(exp, 25500.0), 25500.0, 0.12, 0.12, [25000.0] * 21, now, 65)
    assert p.decision == "SKIP" and "not rich" in p.reason


def test_entry_day_skips_nse_holiday() -> None:
    hol = frozenset({date(2026, 11, 24)})  # Guru Nanak Jayanti, Tuesday
    # Wed 25 Nov expiry: Mon 23 is the entry day because Tue 24 is closed.
    assert is_entry_day(date(2026, 11, 23), date(2026, 11, 25), hol)
    assert not is_entry_day(date(2026, 11, 23), date(2026, 11, 25), frozenset())
    assert prev_weekday(date(2026, 11, 25), hol) == date(2026, 11, 23)
