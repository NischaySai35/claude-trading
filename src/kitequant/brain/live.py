"""Live inputs for the brain from Kite (read-only): recent 1m bars, India VIX, futures basis,
option-chain summary. Every extra is optional; failures are reported, never fabricated."""
# REUSE-CHECKED: live extras|vix|basis across repo -> uses brokers/kite.py + options/chain.py

from __future__ import annotations

from datetime import timedelta
from typing import Any

from kitequant.brokers.kite import KiteInstrument, fetch_history, resolve
from kitequant.core.timeutil import now_ist
from kitequant.core.types import Bar
from kitequant.options.chain import ChainSummary, fetch_chain

UNDERLYING = {
    "NIFTY-FUT": ("NIFTY", "NSE:NIFTY 50"),
    "BANKNIFTY-FUT": ("BANKNIFTY", "NSE:NIFTY BANK"),
}


def recent_bars(kite: Any, symbol: str, days: int = 35) -> tuple[KiteInstrument, list[Bar]]:
    inst = resolve(kite, symbol)
    end = now_ist().date()
    return inst, fetch_history(kite, inst, end - timedelta(days=days), end, "minute")


def market_extras(
    kite: Any, symbol: str, inst: KiteInstrument
) -> tuple[dict[str, str], ChainSummary | None]:
    extras: dict[str, str] = {}
    chain: ChainSummary | None = None
    name, index_key = UNDERLYING.get(symbol, (symbol.replace("-FUT", ""), ""))
    fut_key = f"NFO:{inst.tradingsymbol}"
    try:
        q = kite.quote(["NSE:INDIA VIX", fut_key] + ([index_key] if index_key else []))
        vix = q.get("NSE:INDIA VIX", {})
        if vix:
            chg = vix.get("net_change")
            extras["india_vix"] = f"{vix['last_price']:.2f}" + (
                f" (change {chg:+.2f} today)" if chg is not None else ""
            )
        fut = q.get(fut_key, {})
        idx = q.get(index_key, {}) if index_key else {}
        if fut and idx:
            basis = fut["last_price"] - idx["last_price"]
            extras["futures_basis"] = (
                f"future {fut['last_price']:,.1f} vs index "
                f"{idx['last_price']:,.1f} = {basis:+.1f} pts; "
                f"future OI {fut.get('oi', 'n/a')}"
            )
    except Exception as exc:
        extras["india_vix"] = f"NOT AVAILABLE (quote failed: {exc})"
    try:
        chain = fetch_chain(kite, name)
        extras["option_chain"] = chain.text()
    except Exception as exc:
        extras["option_chain"] = f"NOT AVAILABLE (chain failed: {exc})"
    return extras, chain
