"""Full-market tick recorder (`kq record`): the raw material for replaying and improving the brain.

Records, with full depth (5 levels of bid/ask price + quantity), open interest and volume:
- NIFTY 50 index, NIFTY BANK, INDIA VIX
- all 50 NIFTY constituents (config/nifty50.csv, from NSE): breadth / heavyweight signals
- NIFTY futures (current + next month): VWAP, basis, futures OI build-up
- NIFTY options: nearest expiry +-15 strikes and next expiry +-10 strikes (CE + PE)
Writes data/raw/YYYY-MM-DD/ticks-HHMMSS.jsonl.gz plus instruments-HHMMSS.json (token map).
Read-only market data; places no orders.
"""
# REUSE-CHECKED: recorder|record ticks across repo -> paper.py records only the traded future's
# LTP/volume to data/ticks (no depth/OI/options/stocks); chain.record saves 5-min chain snapshots.
# This is the full raw feed for offline replay; uses KiteTicker directly to keep depth + OI.

from __future__ import annotations

import csv
import gzip
import json
import threading
import time as _time
from datetime import datetime, time
from pathlib import Path
from typing import Any

from kitequant.core.timeutil import now_ist, to_ist

INDEX_TOKENS = {"NIFTY 50": 256265, "NIFTY BANK": 260105, "INDIA VIX": 264969}


def constituents(path: Path = Path("config") / "nifty50.csv") -> list[str]:
    with path.open(encoding="utf-8") as fh:
        return [r["Symbol"].strip() for r in csv.DictReader(fh) if r.get("Symbol")]


def build_universe(
    kite: Any, opt_near: int = 15, opt_next: int = 10, wide: bool = False
) -> dict[int, dict[str, Any]]:
    """token -> {sym, kind, ...} for everything we record.

    wide=True (recorder only, 25 Nov): 3 NIFTY expiries x +-40/30/20 strikes plus BANKNIFTY
    futures and +-25 strikes of its nearest expiry (kinds "bfut"/"bopt" so the NIFTY-only
    streaming brain never mistakes them for NIFTY). ~630 instruments, well under Kite's 3000.
    """
    if wide:
        uni = build_universe(kite, 40, 30)
        _add_wide(kite, uni)
        return uni
    today = now_ist().date()
    uni: dict[int, dict[str, Any]] = {
        tok: {"sym": name, "kind": "index"} for name, tok in INDEX_TOKENS.items()
    }
    want = set(constituents())
    for r in kite.instruments("NSE"):
        if r["tradingsymbol"] in want and r["segment"] == "NSE":
            uni[int(r["instrument_token"])] = {"sym": r["tradingsymbol"], "kind": "stock"}
    nfo = [r for r in kite.instruments("NFO") if r["name"] == "NIFTY" and r["expiry"] >= today]
    futs = sorted((r for r in nfo if r["instrument_type"] == "FUT"), key=lambda r: r["expiry"])
    for r in futs[:2]:
        uni[int(r["instrument_token"])] = {
            "sym": r["tradingsymbol"],
            "kind": "fut",
            "expiry": str(r["expiry"]),
        }
    spot = float(kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"])
    opts = [r for r in nfo if r["instrument_type"] in ("CE", "PE")]
    expiries = sorted({r["expiry"] for r in opts})[:2]
    for exp, width in zip(expiries, (opt_near, opt_next), strict=False):
        rows = [r for r in opts if r["expiry"] == exp]
        strikes = sorted({float(r["strike"]) for r in rows})
        atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
        keep = set(strikes[max(0, atm_i - width) : atm_i + width + 1])
        for r in rows:
            if float(r["strike"]) in keep:
                uni[int(r["instrument_token"])] = {
                    "sym": r["tradingsymbol"],
                    "kind": "opt",
                    "expiry": str(exp),
                    "strike": float(r["strike"]),
                    "type": r["instrument_type"],
                }
    return uni


def _add_wide(kite: Any, uni: dict[int, dict[str, Any]], third: int = 20, bank: int = 25) -> None:
    today = now_ist().date()
    nfo = kite.instruments("NFO")
    spot = float(kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"])
    nopt = [r for r in nfo if r["name"] == "NIFTY" and r["instrument_type"] in ("CE", "PE")
            and r["expiry"] >= today]
    exps = sorted({r["expiry"] for r in nopt})
    groups = []
    if len(exps) >= 3:
        groups.append(("opt", [r for r in nopt if r["expiry"] == exps[2]], spot, third))
    b = [r for r in nfo if r["name"] == "BANKNIFTY" and r["expiry"] >= today]
    for r in sorted((r for r in b if r["instrument_type"] == "FUT"), key=lambda r: r["expiry"])[:2]:
        uni[int(r["instrument_token"])] = {"sym": r["tradingsymbol"], "kind": "bfut",
                                           "expiry": str(r["expiry"])}
    bopt = [r for r in b if r["instrument_type"] in ("CE", "PE")]
    if bopt:
        bspot = float(kite.ltp(["NSE:NIFTY BANK"])["NSE:NIFTY BANK"]["last_price"])
        be = min(r["expiry"] for r in bopt)
        groups.append(("bopt", [r for r in bopt if r["expiry"] == be], bspot, bank))
    for kind, rows, px, width in groups:
        strikes = sorted({float(r["strike"]) for r in rows})
        if not strikes:
            continue
        i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - px))
        keep = set(strikes[max(0, i - width) : i + width + 1])
        for r in rows:
            if float(r["strike"]) in keep:
                uni[int(r["instrument_token"])] = {
                    "sym": r["tradingsymbol"], "kind": kind, "expiry": str(r["expiry"]),
                    "strike": float(r["strike"]), "type": r["instrument_type"],
                }


def _compact(raw: dict[str, Any]) -> dict[str, Any]:
    ts = raw.get("exchange_timestamp") or raw.get("last_trade_time")
    out: dict[str, Any] = {
        "k": int(raw["instrument_token"]),
        "t": to_ist(ts).isoformat() if isinstance(ts, datetime) else now_ist().isoformat(),
        "p": raw.get("last_price"),
    }
    for src, dst in (
        ("volume_traded", "v"),
        ("oi", "oi"),
        ("total_buy_quantity", "bq"),
        ("total_sell_quantity", "sq"),
        ("average_traded_price", "atp"),
        ("last_traded_quantity", "lq"),
    ):
        if raw.get(src) is not None:
            out[dst] = raw[src]
    ohlc = raw.get("ohlc")
    if ohlc:
        out["o"] = [ohlc.get("open"), ohlc.get("high"), ohlc.get("low"), ohlc.get("close")]
    depth = raw.get("depth")
    if depth:
        out["d"] = [
            [[x["price"], x["quantity"], x.get("orders", 0)] for x in depth.get("buy", [])],
            [[x["price"], x["quantity"], x.get("orders", 0)] for x in depth.get("sell", [])],
        ]
    return out


def record(
    until: time = time(15, 31), out_root: Path = Path("data") / "raw", stall_s: float = 20.0
) -> Path:
    import kiteconnect as kc

    from kitequant.brokers.kite import KiteUnavailable, client, credentials, load_access_token

    kite = client()
    uni = build_universe(kite, wide=True)
    api_key, _ = credentials()
    token = load_access_token(api_key)
    if token is None:
        raise KiteUnavailable("No valid Kite session for today. Run:  kq login")
    now = now_ist()
    day_dir = out_root / f"{now:%Y-%m-%d}"
    day_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{now:%H%M%S}"
    (day_dir / f"instruments-{stamp}.json").write_text(
        json.dumps({str(k): v for k, v in uni.items()}, indent=1), "utf-8"
    )
    out = day_dir / f"ticks-{stamp}.jsonl.gz"
    fh = gzip.open(out, "at", encoding="utf-8")
    lock = threading.Lock()
    count = {"n": 0}
    last_tick = {"m": _time.monotonic()}

    def on_ticks(ws: Any, ticks: list[dict[str, Any]]) -> None:
        r = round(_time.time(), 3)  # local receive time (exchange `t` is whole seconds only)
        lines = [json.dumps({**_compact(t), "r": r}, default=str) for t in ticks]
        with lock:
            fh.write("\n".join(lines) + "\n")
            count["n"] += len(lines)
            last_tick["m"] = _time.monotonic()

    def on_connect(ws: Any, response: Any) -> None:
        toks = list(uni)
        ws.subscribe(toks)
        ws.set_mode(ws.MODE_FULL, toks)
        print(f"[recorder] connected, recording {len(toks)} instruments -> {out}", flush=True)

    ws = kc.KiteTicker(api_key, token)
    ws.on_ticks = on_ticks
    ws.on_connect = on_connect
    ws.on_reconnect = lambda w, n: print(f"[recorder] reconnecting (attempt {n})", flush=True)
    ws.on_error = lambda w, code, reason: print(f"[recorder] error {code}: {reason}", flush=True)
    ws.connect(threaded=True)
    kinds: dict[str, int] = {}
    for v in uni.values():
        kinds[v["kind"]] = kinds.get(v["kind"], 0) + 1
    print(f"[recorder] universe: {kinds}", flush=True)
    last_flush = _time.monotonic()
    try:
        while now_ist().time() < until:
            _time.sleep(1)
            # 25 Nov watchdog: the socket once said "connected" yet delivered nothing for 70
            # min. Silence in market hours -> exit (code 3) so the supervisor loop restarts us.
            silent = _time.monotonic() - last_tick["m"]
            if silent > stall_s and time(9, 15) <= now_ist().time() <= time(15, 30):
                msg = f"{now_ist():%H:%M:%S} no ticks for {silent:.0f}s -> restart"
                print(f"[recorder] {msg}", flush=True)
                with (day_dir / "gaps.log").open("a", encoding="utf-8") as g:
                    g.write(msg + "\n")
                raise SystemExit(3)
            if _time.monotonic() - last_flush >= 5:
                with lock:
                    fh.flush()
                last_flush = _time.monotonic()
                if now_ist().second < 5 and now_ist().minute % 5 == 0:
                    print(f"[recorder] {now_ist():%H:%M} ticks so far: {count['n']:,}", flush=True)
    except KeyboardInterrupt:
        print("[recorder] stopped by user")
    finally:
        ws.close()
        with lock:
            fh.close()
        print(f"[recorder] done: {count['n']:,} ticks -> {out}")
    return out
