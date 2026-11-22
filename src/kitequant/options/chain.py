"""NIFTY/BANKNIFTY option chain snapshot from Kite: OI, IV, PCR, max pain, OI walls.

`summarise()` is pure (testable). `fetch_chain()` talks to Kite (read-only quotes).
Snapshots can be appended to data/options/YYYY-MM-DD.csv to build our own options history,
since Kite has no history for expired contracts.
"""
# REUSE-CHECKED: option chain|pcr|max pain across repo -> none; uses options/pricing.py

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from kitequant.core.timeutil import IST, now_ist
from kitequant.options.pricing import implied_vol

RISK_FREE = 0.065


@dataclass(frozen=True, slots=True)
class OptionQuote:
    strike: float
    call: bool
    ltp: float
    oi: float
    volume: float
    iv: float | None


@dataclass(frozen=True)
class ChainSummary:
    underlying: str
    expiry: date
    spot_or_fwd: float
    atm_strike: float
    atm_iv: float | None
    pcr_oi: float
    max_pain: float
    call_wall: float  # strike with the most call OI (resistance by positioning)
    put_wall: float  # strike with the most put OI (support by positioning)
    quotes: tuple[OptionQuote, ...]

    def text(self) -> str:
        iv = f"{self.atm_iv:.1%}" if self.atm_iv else "n/a"
        return (
            f"{self.underlying} options expiring {self.expiry}: forward {self.spot_or_fwd:,.0f}, "
            f"ATM {self.atm_strike:,.0f} IV {iv}, PCR(OI) {self.pcr_oi:.2f}, max pain "
            f"{self.max_pain:,.0f}, biggest call OI at {self.call_wall:,.0f}, biggest put OI "
            f"at {self.put_wall:,.0f}"
        )


def years_to_expiry(expiry: date, now: datetime) -> float:
    exp_dt = datetime.combine(expiry, time(15, 30), tzinfo=IST)
    return max((exp_dt - now).total_seconds(), 60.0) / (365 * 24 * 3600)


def summarise(underlying: str, expiry: date, fwd: float, quotes: list[OptionQuote]) -> ChainSummary:
    strikes = sorted({q.strike for q in quotes})
    atm = min(strikes, key=lambda k: abs(k - fwd))
    calls = {q.strike: q for q in quotes if q.call}
    puts = {q.strike: q for q in quotes if not q.call}
    call_oi = sum(q.oi for q in calls.values())
    put_oi = sum(q.oi for q in puts.values())

    def pain(settle: float) -> float:  # total payout option writers owe at this settlement
        return sum(max(0.0, settle - k) * q.oi for k, q in calls.items()) + sum(
            max(0.0, k - settle) * q.oi for k, q in puts.items()
        )

    atm_ivs = [q.iv for q in (calls.get(atm), puts.get(atm)) if q is not None and q.iv]
    return ChainSummary(
        underlying=underlying,
        expiry=expiry,
        spot_or_fwd=fwd,
        atm_strike=atm,
        atm_iv=sum(atm_ivs) / len(atm_ivs) if atm_ivs else None,
        pcr_oi=put_oi / call_oi if call_oi else 0.0,
        max_pain=min(strikes, key=pain),
        call_wall=max(calls.values(), key=lambda q: q.oi).strike if calls else atm,
        put_wall=max(puts.values(), key=lambda q: q.oi).strike if puts else atm,
        quotes=tuple(sorted(quotes, key=lambda q: (q.strike, not q.call))),
    )


def fetch_chain(
    kite: Any,
    underlying: str = "NIFTY",
    strikes_each_side: int = 10,
    fwd: float | None = None,
    now: datetime | None = None,
) -> ChainSummary:
    now = now or now_ist()
    today = now.date()
    rows = [
        r
        for r in kite.instruments("NFO")
        if r["name"] == underlying and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today
    ]
    if not rows:
        raise ValueError(f"no options found for {underlying}")
    expiry = min(r["expiry"] for r in rows)
    rows = [r for r in rows if r["expiry"] == expiry]
    if fwd is None:
        futs = [
            r
            for r in kite.instruments("NFO")
            if r["name"] == underlying and r["instrument_type"] == "FUT" and r["expiry"] >= today
        ]
        fut = min(futs, key=lambda r: r["expiry"])
        fwd = float(
            kite.ltp([f"NFO:{fut['tradingsymbol']}"])[f"NFO:{fut['tradingsymbol']}"]["last_price"]
        )
    strikes = sorted({float(r["strike"]) for r in rows})
    atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i] - fwd))
    keep = set(strikes[max(0, atm_i - strikes_each_side) : atm_i + strikes_each_side + 1])
    sel = [r for r in rows if float(r["strike"]) in keep]
    keys = [f"NFO:{r['tradingsymbol']}" for r in sel]
    quotes_raw = kite.quote(keys)  # <= 500 instruments per call, 1 req/s
    t = years_to_expiry(expiry, now)
    out = []
    for r, key in zip(sel, keys, strict=True):
        q = quotes_raw.get(key) or {}
        ltp = float(q.get("last_price") or 0.0)
        call = r["instrument_type"] == "CE"
        k = float(r["strike"])
        out.append(
            OptionQuote(
                k,
                call,
                ltp,
                float(q.get("oi") or 0.0),
                float(q.get("volume") or 0.0),
                implied_vol(ltp, fwd, k, t, RISK_FREE, call) if ltp > 0 else None,
            )
        )
    return summarise(underlying, expiry, fwd, out)


def record(
    summary: ChainSummary, out_dir: Path = Path("data") / "options", now: datetime | None = None
) -> Path:
    now = now or now_ist()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{now:%Y-%m-%d}.csv"
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(
                ["ts", "underlying", "expiry", "fwd", "strike", "type", "ltp", "oi", "volume", "iv"]
            )
        for q in summary.quotes:
            w.writerow(
                [
                    now.isoformat(),
                    summary.underlying,
                    summary.expiry,
                    summary.spot_or_fwd,
                    q.strike,
                    "CE" if q.call else "PE",
                    q.ltp,
                    q.oi,
                    q.volume,
                    "" if q.iv is None else round(q.iv, 5),
                ]
            )
    return path
