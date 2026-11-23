"""Many-day validation of brain personas with MODEL-PRICED options (`kq lab-synth`).

Real intraday option history only exists for contracts alive today (and for days we record),
so to compare personas/settings over hundreds of days we price options from the real index:
- NIFTY 1-minute candles (data lake, back to 2015), NIFTY BANK, INDIA VIX
- every day is treated as an expiry day (0DTE, like the live Rs 10k brain trades)
- option price = Black-76(spot, strike, time to 15:30, IV) with IV = VIX/100 x skew
- bid/ask = model +-0.25; full Zerodha charges via the brain's normal cost model
- no option OI data: the OI-wall / OI-flow / max-pain / room-check(H6 walls) inputs are absent
  (prior-day levels still apply); futures OI / breadth are absent unless their files exist
Model prices are NOT real fills. Use this to RANK personas and settings, not to promise Rs.
"""
# REUSE-CHECKED: synth|model-priced options across repo -> options/sim.py fast_orb_options is
# a vectorised study of one fixed rule; this drives the full SmartOptionsTrader (all gates,
# exits, learning) through each day so personas are compared like-for-like.

from __future__ import annotations

import contextlib
import io
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from kitequant.core.timeutil import IST
from kitequant.core.types import Bar
from kitequant.costs import CostModel
from kitequant.options.pricing import black76
from kitequant.options.sim import skew_iv
from kitequant.smartopt import SmartConfig, SmartOptionsTrader

MIN = Path("data") / "lake" / "kite" / "minute"
ML_SCORES: dict[date, dict[datetime, float]] = {}


def load_ml_scores(tag: str = "h30") -> int:
    """Out-of-sample model scores (P(up) - P(down)) for the `ml` persona, by day and minute."""
    import pandas as pd

    f = Path("data") / "lake" / "ml" / f"oos_{tag}.parquet"
    if not f.exists():
        return 0
    df = pd.read_parquet(f)
    sc = df["p_up"] - df["p_down"]
    ML_SCORES.clear()
    for ts, v in sc.items():
        t = ts.to_pydatetime()
        ML_SCORES.setdefault(t.date(), {})[t] = float(v)
    return len(sc)


def load_minutes(name: str) -> dict[date, list[tuple[datetime, float, float, float, float]]]:
    import pandas as pd

    f = MIN / f"{name}.parquet"
    if not f.exists():
        return {}
    df = pd.read_parquet(f, columns=["date", "open", "high", "low", "close"])
    df["date"] = pd.to_datetime(df["date"])
    out: dict[date, list[tuple[datetime, float, float, float, float]]] = {}
    for row in df.itertuples(index=False):
        ts = row.date.to_pydatetime()
        ts = ts.replace(tzinfo=IST) if ts.tzinfo is None else ts.astimezone(IST)
        out.setdefault(ts.date(), []).append(
            (ts, float(row.open), float(row.high), float(row.low), float(row.close))
        )
    return out


def _t(ts: datetime, dte: float = 0.0) -> float:
    end = ts.replace(hour=15, minute=30, second=0, microsecond=0)
    return (max((end - ts).total_seconds(), 60.0) + dte * 86400) / (365 * 24 * 3600)


def synth_day(
    day: date,
    idx: list[tuple[datetime, float, float, float, float]],
    vix: list[tuple[datetime, float, float, float, float]],
    bank: list[tuple[datetime, float, float, float, float]],
    cfg: SmartConfig,
    costs: CostModel,
    lot: int = 65,
    out_root: Path | None = None,
    dte: float = 0.0,
) -> SmartOptionsTrader:
    from kitequant.context_daily import daily_context

    atm0 = round(idx[0][1] / 50) * 50
    strikes = [atm0 + 50 * i for i in range(-16, 17)]
    sym = {(k, c): f"SYN{int(k)}{'CE' if c else 'PE'}" for k in strikes for c in (True, False)}
    log_dir = (out_root or Path("runs") / "lab-synth" / "tmp") / f"{day}" / cfg.name
    t = SmartOptionsTrader(
        cfg,
        costs,
        lot,
        lambda k, c: sym.get((k, c)),
        log_dir=log_dir,
        expiry=day + timedelta(days=round(dte)),
    )
    t.daily_ctx = daily_context(day) if cfg.daily_ctx_on else {}
    if cfg.score_mode == "ml" and ML_SCORES:
        t.ext_score = ML_SCORES.get(day, {})
    vmin = {r[0]: r[4] for r in vix}
    bmin = {r[0]: r for r in bank}
    iv = (vix[0][1] if vix else 15.0) / 100
    t.vix_open = iv * 100
    t._log_decision = lambda: None  # type: ignore[method-assign]  # speed: no per-minute log
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        for ts, o, h, lo, c in idx:
            if ts.time() >= time(15, 30):
                break
            iv = (vmin.get(ts) or iv * 100) / 100
            t.vix = iv * 100
            path = [o, lo, h, c] if abs(o - lo) <= abs(h - o) else [o, h, lo, c]
            b = bmin.get(ts)
            bpath = [b[1], b[3], b[2], b[4]] if b else None
            for j, spot in enumerate(path):
                now = ts + timedelta(seconds=12 * (j + 1))
                tt = _t(now, dte)
                near = [k for k in strikes if abs(k - spot) <= 400]
                for k in near:
                    vol = skew_iv(iv, spot, k, tt)
                    for call in (True, False):
                        p = max(black76(spot, k, tt, vol, 0.065, call).price, 0.05)
                        t.on_option_quote(sym[(k, call)], p, max(p - 0.25, 0.05), p + 0.25, now)
                if bpath:
                    t.on_bank_tick(bpath[j])
                t.on_index_tick(spot, now)
            t.on_index_bar(Bar("NIFTY", ts, 1, o, h, lo, c))
        t._close(idx[-1][0] + timedelta(minutes=1), "END")
    return t


def run_synth(
    personas: dict[str, SmartConfig],
    costs: CostModel,
    start: date,
    end: date,
    out_csv: Path = Path("runs") / "lab-synth" / "results.csv",
    dte: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    idx_all = load_minutes("NIFTY_50")
    vix_all = load_minutes("INDIA_VIX")
    bank_all = load_minutes("NIFTY_BANK")
    days = sorted(d for d in idx_all if start <= d <= end and len(idx_all[d]) > 300)
    rows: list[dict[str, Any]] = []
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8") as fh:
        fh.write("day,persona,trades,wins,net\n")
        for n, day in enumerate(days, 1):
            for name, cfg in personas.items():
                tr = synth_day(
                    day,
                    idx_all[day],
                    vix_all.get(day, []),
                    bank_all.get(day, []),
                    cfg,
                    costs,
                    dte=(dte or {}).get(name, 0.0),
                )
                w = sum(1 for x in tr.trades if x.net > 0)
                rows.append(
                    {
                        "day": day,
                        "persona": name,
                        "trades": len(tr.trades),
                        "wins": w,
                        "net": round(tr.day_net, 2),
                    }
                )
                fh.write(f"{day},{name},{len(tr.trades)},{w},{tr.day_net:.2f}\n")
            if n % 20 == 0:
                fh.flush()
                print(f"  {n}/{len(days)} days done ({day})", flush=True)
    return rows


def report(rows: list[dict[str, Any]]) -> str:
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(r["persona"], []).append(r)
    out = [
        f"{'persona':<14}{'days':>6}{'green':>7}{'trades':>8}{'win%':>6}{'net Rs':>11}"
        f"{'Rs/day':>8}{'Rs/trade':>9}{'worst day':>10}{'max DD':>9}"
    ]
    for name, rs in sorted(by.items(), key=lambda kv: -sum(r["net"] for r in kv[1])):
        net = [r["net"] for r in rs]
        trades = sum(r["trades"] for r in rs)
        wins = sum(r["wins"] for r in rs)
        eq, peak, dd = 0.0, 0.0, 0.0
        for x in net:
            eq += x
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        out.append(
            f"{name:<14}{len(rs):>6}{sum(1 for x in net if x > 0):>7}{trades:>8}"
            f"{(wins / trades if trades else 0):>6.0%}{sum(net):>11,.0f}"
            f"{sum(net) / len(rs):>8,.0f}{(sum(net) / trades if trades else 0):>9,.0f}"
            f"{min(net):>10,.0f}{dd:>9,.0f}"
        )
    return "\n".join(out)
