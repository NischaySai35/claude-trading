"""Brain lab: several PAPER brain personas trade the same market side by side (`kq lab`), and the
same personas can be replayed over any past day from Kite minute history (`kq lab-replay`).

Purpose (user request 2026-11-23): learn which kind of brain works, by comparing styles on the
SAME data, live and in replay. All personas share one Kite websocket (Kite allows 3).

Personas (all SmartOptionsTrader, different settings):
  balanced    today's brain as-is (the main one)
  aggressive  weaker signals accepted, bigger risk + target, no chop filter, short cooldown
  deep        needs 8+ of 11 signals to agree, then bets bigger (first to get new data sources)
  contrarian  fades over-stretched moves (buys the opposite side), quicker target
PAPER ONLY. No orders are sent.
"""
# REUSE-CHECKED: lab|persona|replay across repo -> paper.py --replay replays futures bars for the
# ORB engine only; this replays the option brain (index + bank + options + OI + VIX minute data)
# and runs several SmartOptionsTrader configs; reuses fastopt.stream_loop / restore_today.

from __future__ import annotations

import contextlib
import io
import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from kitequant.core.types import Bar
from kitequant.costs import CostModel
from kitequant.options.chain import OptionQuote
from kitequant.smartopt import BANK_TOKEN, SmartConfig, SmartOptionsTrader

# 24 Nov user rules (% of capital, scale with the budget): HARD daily loss cap 2.5% (Rs 250 on
# 10k), day aim 5% (Rs 500) then lock max(4%, 60% of the peak). Model replay 2015-26 says the
# tight cap costs profit (docs/20); kept because the user made it compulsory. Paper will judge.
BASE = SmartConfig(
    capital=20_000.0, risk_pct=0.25, max_trades=999, max_hold_min=30, daily_loss_pct=0.025,
    day_aim_pct=0.05, day_floor_pct=0.04, day_lock_frac=0.6,
)

PERSONAS: dict[str, SmartConfig] = {
    # 25 Nov 12:25, user order ("more aggressive, need 5k today"): entry bar 0.55 -> 0.40, every
    # loss/lock rule from BASE kept (hard cap 2.5% = Rs 500 on 20k). Model replays: 0.40 lost
    # ~10x more than 0.55 (2023-26). Paper experiment; judge after the day, revert if worse.
    "balanced": replace(BASE, name="balanced", threshold=0.40),
    "aggressive": replace(
        BASE,
        name="aggressive",
        threshold=0.30,
        late_extra=0.05,
        risk_pct=0.35,
        daily_loss_pct=0.50,
        rr=3.0,
        max_chop=99,
        cooldown_min=3,
        max_trades=999,
        max_extension=3.5,
    ),
    "deep": replace(
        BASE,
        name="deep",
        threshold=0.35,
        min_agree=8,
        risk_pct=0.35,
        daily_loss_pct=0.50,
        rr=2.5,
        max_hold_min=40,
    ),
    "ml": replace(  # Qlib-style LightGBM walk-forward model (docs/16); score = P(up) - P(down)
        BASE,
        name="ml",
        score_mode="ml",
        threshold=0.20,
        late_extra=0.05,
        core_agree=False,
    ),
    "seller": replace(  # sells a protected spread in the brain's direction (theta works for us)
        BASE,
        name="seller",
        vehicle="credit",
        spread_steps=2,
        max_hold_min=330,
        risk_pct=0.35,
    ),
    "range": replace(  # 25 Nov: sells far-OTM protected spread on quiet, directionless bars
        BASE,
        name="range",
        vehicle="credit",
        neutral_max=0.25,
        credit_delta=0.15,
        credit_take=0.5,
        spread_steps=2,
        max_hold_min=330,
        risk_pct=0.35,
        max_chop=99,
    ),
    "contrarian": replace(
        BASE,
        name="contrarian",
        contrarian=True,
        threshold=0.30,
        rr=1.5,
        max_hold_min=20,
        cooldown_min=5,
    ),
    # 26 Nov: THE minute brain (brain 1 of 2). The tested config: BASE with threshold 0.55
    # (0.70 after 13:30), Pro gate, the user's day rules, all 16 feeds (futures, breadth...).
    # `kq smart` lacked the futures/stock feeds, the Pro bias and the day rules, so use
    # `kq lab --personas minute` instead.
    "minute": replace(BASE, name="minute"),
}
VIX_TOKEN = 264969
NIFTY_TOKEN = 256265


def lab_dir(name: str, root: Path = Path("runs") / "lab") -> Path:
    return root / name


# ---------------------------------------------------------------- live
def run_lab_live(
    costs: CostModel, names: list[str] | None = None, until: time = time(15, 5)
) -> list[SmartOptionsTrader]:
    from kitequant.brokers.kite import KiteInstrument, client, resolve
    from kitequant.core.timeutil import now_ist
    from kitequant.fastopt import restore_today, stream_loop
    from kitequant.safety import is_killed
    from kitequant.smartopt import BANK_SYMBOL

    kite = client()
    today = now_ist().date()
    idx = resolve(kite, "NIFTY-FUT", index_proxy=True)
    rows = [
        r
        for r in kite.instruments("NFO")
        if r["name"] == "NIFTY" and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= today
    ]
    expiry = min(r["expiry"] for r in rows)
    rows = [r for r in rows if r["expiry"] == expiry]
    lot = int(rows[0]["lot_size"])
    ref = float(kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"])
    atm = round(ref / 50) * 50
    strip = [r for r in rows if abs(float(r["strike"]) - atm) <= 12 * 50]
    sym_map = {
        (float(r["strike"]), r["instrument_type"] == "CE"): r["tradingsymbol"] for r in strip
    }
    opts = [
        KiteInstrument(
            r["tradingsymbol"],
            int(r["instrument_token"]),
            r["tradingsymbol"],
            "NFO",
            lot,
            float(r["tick_size"]),
            expiry,
        )
        for r in strip
    ]
    traders = []
    for name in names or list(PERSONAS):
        t = SmartOptionsTrader(
            replace(PERSONAS[name], weights_file=str(lab_dir(name) / "weights.json")),
            costs,
            lot,
            lambda k, c: sym_map.get((k, c)),
            log_dir=lab_dir(name),
            kill_switch=is_killed,
            expiry=expiry,
        )
        loaded = t.load_weights()
        n = t.bootstrap(kite, idx.token, now_ist())
        restore_today(t, now_ist())
        traders.append(t)
        print(f"[lab] {name}: warmed on {n} bars, weights from yesterday: {loaded}")
    from kitequant.context_daily import refresh_live

    ctx = refresh_live(today)
    print(f"[lab] pre-open context: {ctx}")
    for t in traders:
        t.daily_ctx = ctx if t.cfg.daily_ctx_on else {}
    try:
        from kitequant.options.proswing import active_bias, load_positions

        bias, sig = active_bias(load_positions())
    except Exception as exc:  # missing files must never stop the lab
        bias, sig = 0, None
        print(f"[lab] Pro bias unavailable: {exc}")
    for t in traders:
        t.pro_bias = bias
    print(f"[lab] Pro-positioning bias: {['DOWN (puts only)', 'none', 'UP (calls only)'][bias + 1]}"
          + (f" from {sig.day} (Pro z {sig.pro_z:+.2f})" if sig else ""))
    traders[0].poll(kite, sym_map, now_ist())
    for t in traders[1:]:
        t.chain, t.vix, t.vix_open = traders[0].chain, traders[0].vix, traders[0].vix_open
    bank = KiteInstrument(BANK_SYMBOL, BANK_TOKEN, "NIFTY BANK", "NSE", 1, 0.05, None)
    import csv

    fut = resolve(kite, "NIFTY-FUT")
    fut_i = KiteInstrument("FUT:NIFTY", fut.token, fut.tradingsymbol, "NFO", lot, 0.1, fut.expiry)
    with (Path("config") / "nifty50.csv").open(encoding="utf-8") as fh:
        want = {r["Symbol"] for r in csv.DictReader(fh)}
    eq_rows = [
        r for r in kite.instruments("NSE") if r["segment"] == "NSE" and r["tradingsymbol"] in want
    ]
    stocks = [
        KiteInstrument(
            f"EQ:{r['tradingsymbol']}",
            int(r["instrument_token"]),
            r["tradingsymbol"],
            "NSE",
            1,
            0.05,
            None,
        )
        for r in eq_rows
    ]
    try:  # day opens for breadth when starting mid-session
        q = kite.quote([f"NSE:{r['tradingsymbol']}" for r in eq_rows])
        for t in traders:
            for r in eq_rows:
                x = q.get(f"NSE:{r['tradingsymbol']}") or {}
                if x.get("last_price"):
                    t.on_stock_tick(
                        r["tradingsymbol"],
                        float(x["last_price"]),
                        float((x.get("ohlc") or {}).get("open") or 0) or None,
                    )
    except Exception as exc:
        print(f"[lab] stock opens unavailable: {exc}")
    print(
        f"[lab] PAPER brain lab: {', '.join(t.cfg.name for t in traders)} | expiry {expiry} | "
        f"{len(opts)} options around {atm:,.0f}"
    )
    stream_loop(kite, list(traders), idx.symbol, [idx, *opts, bank, fut_i, *stocks], sym_map, until)
    for t in traders:
        t.save_weights()
    return traders


# ---------------------------------------------------------------- replay
def _hist(kite: Any, token: int, day: date, cache: Path, oi: bool = False) -> list[dict[str, Any]]:
    f = cache / f"{token}.json"
    if f.exists():
        rows = json.loads(f.read_text("utf-8"))
        for r in rows:
            r["date"] = datetime.fromisoformat(r["date"])
        return rows
    start = datetime.combine(day, time(9, 15))
    end = datetime.combine(day, time(15, 30))
    import time as _t

    for attempt in range(6):  # Kite historical: ~3 req/s; back off on "Too many requests"
        try:
            _t.sleep(0.4)
            rows = kite.historical_data(token, start, end, "minute", oi=oi)
            break
        except Exception as exc:
            if "Too many" not in str(exc) or attempt == 5:
                raise
            _t.sleep(1.5 * (attempt + 1))
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(rows, default=str), "utf-8")
    return rows


def _path(o: float, h: float, lo: float, c: float) -> list[float]:
    """Intra-minute price path: open, the nearer extreme, the far extreme, close."""
    return [o, lo, h, c] if abs(o - lo) <= abs(h - o) else [o, h, lo, c]


def fetch_day(kite: Any, day: date, width: int = 14) -> dict[str, Any]:
    """Minute data for a replay: NIFTY, NIFTY BANK, VIX, and the nearest-expiry options."""
    cache = Path("data") / "hist" / f"{day}"
    idx = _hist(kite, NIFTY_TOKEN, day, cache)
    if not idx:
        raise ValueError(f"no NIFTY minute data for {day}")
    lo = min(r["low"] for r in idx)
    hi = max(r["high"] for r in idx)
    rows = [
        r
        for r in kite.instruments("NFO")
        if r["name"] == "NIFTY" and r["instrument_type"] in ("CE", "PE") and r["expiry"] >= day
    ]
    expiry = min(r["expiry"] for r in rows)
    rows = [
        r
        for r in rows
        if r["expiry"] == expiry
        and lo - width * 50 / 2 <= float(r["strike"]) <= hi + width * 50 / 2
    ]
    opts = {}
    for r in rows:
        opts[(float(r["strike"]), r["instrument_type"] == "CE")] = (
            r["tradingsymbol"],
            _hist(kite, int(r["instrument_token"]), day, cache, oi=True),
        )
    import csv

    futs = sorted(
        (
            r
            for r in kite.instruments("NFO")
            if r["name"] == "NIFTY" and r["instrument_type"] == "FUT" and r["expiry"] >= day
        ),
        key=lambda r: r["expiry"],
    )
    fut = _hist(kite, int(futs[0]["instrument_token"]), day, cache, oi=True) if futs else []
    with (Path("config") / "nifty50.csv").open(encoding="utf-8") as fh:
        want = {r["Symbol"] for r in csv.DictReader(fh)}
    eq = {
        r["tradingsymbol"]: int(r["instrument_token"])
        for r in kite.instruments("NSE")
        if r["segment"] == "NSE" and r["tradingsymbol"] in want
    }
    stocks = {sym: _hist(kite, tok, day, cache) for sym, tok in sorted(eq.items())}
    return {
        "day": day,
        "expiry": expiry,
        "lot": int(rows[0]["lot_size"]),
        "index": idx,
        "bank": _hist(kite, BANK_TOKEN, day, cache),
        "vix": _hist(kite, VIX_TOKEN, day, cache),
        "options": opts,
        "fut": fut,
        "stocks": stocks,
    }


def replay(
    data: dict[str, Any],
    cfg: SmartConfig,
    costs: CostModel,
    out_root: Path = Path("runs") / "lab-replay",
) -> SmartOptionsTrader:
    """Run one persona over a recorded day, minute by minute (paper, simulated fills).
    Option fills use minute OHLC +-0.25 as bid/ask, so this is somewhat optimistic vs live."""
    day = data["day"]
    sym_map = {k: v[0] for k, v in data["options"].items()}
    log_dir = out_root / f"{day}" / cfg.name
    if log_dir.exists():
        for f in log_dir.glob("*"):
            f.unlink()
    t = SmartOptionsTrader(
        cfg,
        costs,
        data["lot"],
        lambda k, c: sym_map.get((k, c)),
        log_dir=log_dir,
        expiry=data["expiry"],
    )
    by_min = lambda rows: {r["date"].replace(tzinfo=None): r for r in rows}  # noqa: E731
    bank, vix = by_min(data["bank"]), by_min(data["vix"])
    opt_min = {k: by_min(v[1]) for k, v in data["options"].items()}
    fut = by_min(data.get("fut") or [])
    stk = {s_: by_min(rows) for s_, rows in (data.get("stocks") or {}).items()}
    stk_open = {
        s_: float(rows[0]["open"]) for s_, rows in (data.get("stocks") or {}).items() if rows
    }
    fut_cum = 0.0
    if data["vix"]:
        t.vix_open = float(data["vix"][0]["open"])
    from kitequant.context_daily import daily_context

    t.daily_ctx = daily_context(day)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        for i, r in enumerate(data["index"]):
            ts = r["date"]
            key = ts.replace(tzinfo=None)
            ipath = _path(r["open"], r["high"], r["low"], r["close"])
            low_first = ipath[1] == r["low"]
            opaths = {}
            for k, rows in opt_min.items():
                o = rows.get(key)
                if o:  # coherent with the index: calls follow it, puts mirror it
                    opt_low_first = low_first if k[1] else not low_first
                    opaths[k] = (
                        [o["open"], o["low"], o["high"], o["close"]]
                        if opt_low_first
                        else [o["open"], o["high"], o["low"], o["close"]]
                    )
            b = bank.get(key)
            for j in range(4):
                now = ts + timedelta(seconds=12 * (j + 1))
                for (strike, call), pth in opaths.items():
                    p = max(pth[j], 0.05)
                    t.on_option_quote(
                        sym_map[(strike, call)], p, max(p - 0.25, 0.05), p + 0.25, now
                    )
                if b:
                    t.on_bank_tick(_path(b["open"], b["high"], b["low"], b["close"])[j])
                t.on_index_tick(ipath[j], now)
            fr = fut.get(key)
            if fr:
                fut_cum += float(fr.get("volume") or 0)
                t.on_future_tick(float(fr["close"]), float(fr.get("oi") or 0) or None, fut_cum)
            for s_, rows in stk.items():
                sr = rows.get(key)
                if sr:
                    t.on_stock_tick(s_, float(sr["close"]), stk_open.get(s_))
            v = vix.get(key)
            if v:
                t.vix = float(v["close"])
            if i % 2 == 0:
                qs = [
                    OptionQuote(
                        k[0],
                        k[1],
                        float(rows[key]["close"]),
                        float(rows[key].get("oi") or 0),
                        float(rows[key]["volume"]),
                        None,
                    )
                    for k, rows in opt_min.items()
                    if key in rows
                ]
                t.update_chain(qs, ts + timedelta(seconds=55))
            t.on_index_bar(Bar("NIFTY", ts, 1, r["open"], r["high"], r["low"], r["close"]))
        t._close(data["index"][-1]["date"] + timedelta(minutes=1), "END")
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "events.log").write_text(buf.getvalue(), "utf-8")
    t.write_status(data["index"][-1]["date"] + timedelta(minutes=1))
    return t


def summary_table(results: list[SmartOptionsTrader]) -> str:
    lines = [
        f"{'persona':<12}{'trades':>7}{'wins':>6}{'win%':>6}{'net Rs':>10}{'worst':>9}{'best':>9}"
    ]
    for t in sorted(results, key=lambda x: -x.day_net):
        n = len(t.trades)
        w = sum(1 for x in t.trades if x.net > 0)
        worst = min((x.net for x in t.trades), default=0)
        best = max((x.net for x in t.trades), default=0)
        lines.append(
            f"{t.cfg.name:<12}{n:>7}{w:>6}{(w / n if n else 0):>6.0%}"
            f"{t.day_net:>10,.0f}{worst:>9,.0f}{best:>9,.0f}"
        )
    return "\n".join(lines)
