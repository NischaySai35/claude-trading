"""Weekly trend credit spread (`kq sell-weekly`): the first strategy positive in BOTH halves of a
REAL-premium backtest (NSE bhavcopies, 2019-2022 and 2023-2026; docs/17).

Rules (identical to options/realbt.py variant trend_vrp_d1):
1. Entry only at the close (~15:15-15:25) of the trading day BEFORE the nearest NIFTY expiry.
2. Trend: NIFTY close vs 20 trading days ago. Up -> sell a put spread; down -> a call spread.
3. VRP filter: trade only if India VIX > 1.2 x realised 20-day vol (options are rich).
4. Short strike nearest to spot -/+ 0.75 x expected move to expiry; wing 100 points further.
5. Hold to expiry; settle at intrinsic on NIFTY's expiry close. Defined risk: max loss =
   (100 - credit) x qty.
PAPER ONLY. The ledger reuses options/condor.py (CondorPlan/ledger).
"""
# REUSE-CHECKED: weekly|credit spread|planner across repo -> options/condor.py plans an iron
# condor (both sides, VRP) on the live chain; this is the one-sided trend + VRP + 1-DTE rule
# validated on real premiums. Reuses CondorLeg/CondorPlan and the ledger/settle functions.

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from pathlib import Path

from kitequant.options.chain import ChainSummary
from kitequant.options.condor import CondorLeg, CondorPlan

LEDGER = Path("runs") / "sell_weekly" / "ledger.jsonl"
SD, WING, VRP_MIN = 0.75, 100.0, 1.2


HOLIDAYS_CSV = Path("config") / "nse_holidays.csv"


def load_holidays(path: Path = HOLIDAYS_CSV) -> frozenset[date]:
    """NSE trading holidays (config/nse_holidays.csv; refresh with refresh_holidays())."""
    if not path.exists():
        return frozenset()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if line.strip():
            out.add(date.fromisoformat(line.split(",", 1)[0].strip()))
    return frozenset(out)


def refresh_holidays(path: Path = HOLIDAYS_CSV) -> int:
    """Merge NSE's official F&O holiday list into the CSV. Returns rows written."""
    import requests

    h = {"User-Agent": "Mozilla/5.0", "Accept": "application/json",
         "Referer": "https://www.nseindia.com/"}
    s = requests.Session()
    s.get("https://www.nseindia.com/", headers=h, timeout=10)
    data = s.get("https://www.nseindia.com/api/holiday-master?type=trading", headers=h,
                 timeout=10).json()
    rows = {d: "" for d in load_holidays(path)}
    for x in data.get("FO") or data.get("CM") or []:
        rows[datetime.strptime(x["tradingDate"], "%d-%b-%Y").date()] = x["description"]
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            d, _, desc = line.partition(",")
            if d.strip() and not rows.get(date.fromisoformat(d.strip())):
                rows[date.fromisoformat(d.strip())] = desc
    lines = [f"{d.isoformat()},{rows[d]}" for d in sorted(rows)]
    path.write_text("\n".join(["date,description", *lines]) + "\n", encoding="utf-8")
    return len(rows)


def is_trading_day(d: date, holidays: frozenset[date] | None = None) -> bool:
    hol = load_holidays() if holidays is None else holidays
    return d.weekday() < 5 and d not in hol


def next_trading_day(d: date, holidays: frozenset[date] | None = None) -> date:
    hol = load_holidays() if holidays is None else holidays
    d += timedelta(days=1)
    while not is_trading_day(d, hol):
        d += timedelta(days=1)
    return d


def prev_trading_day(d: date, holidays: frozenset[date] | None = None) -> date:
    hol = load_holidays() if holidays is None else holidays
    d -= timedelta(days=1)
    while not is_trading_day(d, hol):
        d -= timedelta(days=1)
    return d


next_weekday, prev_weekday = next_trading_day, prev_trading_day  # old names


def is_entry_day(today: date, expiry: date, holidays: frozenset[date] | None = None) -> bool:
    """True on the last trading day before expiry (weekends and NSE holidays skipped)."""
    return next_trading_day(today, holidays) == expiry


def plan_trend_spread(
    chain: ChainSummary,
    spot: float,
    vix: float,
    rv20: float,
    closes_21: list[float],
    now: datetime,
    lot: int,
    capital: float = 10_000.0,
) -> CondorPlan:
    exp = chain.expiry
    bull = closes_21[-1] > closes_21[0]
    vrp = vix / rv20 if rv20 > 0 else 0.0
    cal_days = max((exp - now.date()).days, 1)
    em = spot * vix * math.sqrt(cal_days / 365)
    call = not bull
    target = spot + (1 if call else -1) * SD * em
    strikes = sorted({q.strike for q in chain.quotes if q.call == call and q.ltp > 0})

    def skip(reason: str) -> CondorPlan:
        return CondorPlan("SKIP", reason, exp, spot, vix, rv20, vrp, (), 0.0, 0.0, lot, 0, 0.0, 0.0)

    if not is_entry_day(now.date(), exp):
        return skip(f"not an entry day: enter on {prev_trading_day(exp)} (day before expiry)")
    if vrp < VRP_MIN:
        return skip(f"options not rich: VIX/RV {vrp:.2f} < {VRP_MIN}")
    if not strikes:
        return skip("no quotes")
    ks = min(strikes, key=lambda k: abs(k - target))
    kl = ks + (WING if call else -WING)
    q = {(x.strike, x.call): x for x in chain.quotes}
    if (kl, call) not in q or q[(ks, call)].ltp <= 0.5:
        return skip("wing strike not quoted / short leg too cheap")
    credit = q[(ks, call)].ltp - q[(kl, call)].ltp - 0.5  # 0.5 pt slippage
    if credit <= 1.0:
        return skip(f"credit too small ({credit:.2f} pts)")
    max_loss = WING - credit
    if max_loss * lot > capital * 0.95:
        return skip(f"max loss Rs {max_loss * lot:,.0f} exceeds capital")
    legs = (CondorLeg(ks, call, -1, q[(ks, call)].ltp), CondorLeg(kl, call, 1, q[(kl, call)].ltp))
    be = ks + credit if call else ks - credit
    return CondorPlan(
        "TRADE",
        f"{'UP' if bull else 'DOWN'} trend -> sell {'call' if call else 'put'} spread; "
        f"VIX/RV {vrp:.2f}",
        exp,
        spot,
        vix,
        rv20,
        vrp,
        legs,
        round(credit, 2),
        round(max_loss, 2),
        lot,
        1,
        be if not call else 0.0,
        be if call else 0.0,
    )


def format_plan(p: CondorPlan) -> str:
    if p.decision != "TRADE":
        return f"SKIP ({p.reason}) | expiry {p.expiry} | NIFTY {p.forward:,.0f}"
    legs = " / ".join(
        f"{'SELL' if lg.qty < 0 else 'BUY'} {lg.strike:.0f}{'CE' if lg.call else 'PE'}"
        f" @ {lg.ltp:.2f}"
        for lg in p.legs
    )
    return (
        f"TRADE {p.reason} | expiry {p.expiry} | {legs} | credit {p.credit_pts:.2f} pts = Rs "
        f"{p.credit_pts * p.lot:,.0f} | max loss Rs {p.max_loss_pts * p.lot:,.0f}"
    )
