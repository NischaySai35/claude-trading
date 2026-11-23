# REUSE-CHECKED: test_proswing across repo -> none (tests options/proswing.py signal rules)
from __future__ import annotations

from datetime import date, timedelta

from kitequant.options.proswing import signal


def rows(last_pro: float, last_fii: float) -> list[tuple[date, float, float]]:
    base = [(date(2026, 1, 1) + timedelta(days=i), float(i % 7 - 3), float(i % 5 - 2)) for i in range(70)]
    base.append((date(2026, 3, 20), last_pro, last_fii))
    return base


def test_pros_very_short_and_fii_bullish_buys_call() -> None:
    s = signal(rows(-20.0, 20.0))
    assert s.action == "BUY CALL" and s.pro_z < -0.84


def test_pros_very_long_and_fii_bearish_buys_put() -> None:
    assert signal(rows(20.0, -20.0)).action == "BUY PUT"


def test_no_trade_without_fii_confirmation_or_extreme() -> None:
    assert signal(rows(-20.0, -20.0)).action == "NONE"
    assert signal(rows(0.0, 20.0)).action == "NONE"


def test_active_bias_uses_latest_signal_within_window() -> None:
    from kitequant.options.proswing import active_bias

    r = rows(-20.0, 20.0)  # signal on the last file
    assert active_bias(r)[0] == 1
    # four quiet days later the UP bias is still active; after five more it has expired
    quiet = [(date(2026, 3, 21) + timedelta(days=i), 0.0, 0.0) for i in range(4)]
    assert active_bias(r + quiet)[0] == 1
    assert active_bias(r + quiet + quiet[:1] + [(date(2026, 3, 30), 0.0, 0.0)])[0] == 0
