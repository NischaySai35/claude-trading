"""`kq stream --paper`: the streaming brain on live Kite ticks. PAPER ONLY - never places orders.

- its OWN KiteTicker websocket (Kite allows 3; `kq lab` and `kq record` use the other two),
  subscribed (MODE_FULL: depth + OI) to the recorder's universe (`recorder.build_universe`);
- the websocket thread only queues ticks; the main loop rolls one engine second per wall second;
- warm start: today's + recent NIFTY / BANK / VIX minutes from Kite historical (REST) seed the
  prior buffer, the rule layer and the regime; today's closed trades are restored from
  runs/stream/trades-<day>.jsonl; the online model snapshot is reloaded if saved today;
- silence watchdog: no ticks for 20 s in market hours -> exit code 3; the supervisor
  (`run_supervised`) restarts a fresh child process (a twisted reactor cannot be restarted
  in-process), until 15:31.
"""
# REUSE-CHECKED: KiteTicker|websocket|watchdog|supervisor across repo -> recorder.record (same
# watchdog idea, exit 3) and fastopt.stream_loop (minute brain); this feeds the Engine per second.

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time as _time
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from kitequant.core.timeutil import IST, now_ist
from kitequant.stream.book import Universe
from kitequant.stream.engine import Engine, EngineConfig
from kitequant.stream.ticks import INDEX_TOKENS, Tick, TickParser

OUT = Path("runs") / "stream"
UNTIL = time(15, 31)


def _hist_minutes(kite: Any, token: int, start: datetime, end: datetime) -> pd.DataFrame:
    for attempt in range(5):
        try:
            _time.sleep(0.4)
            rows = kite.historical_data(token, start, end, "minute")
            break
        except Exception as exc:  # Kite historical rate limit (~3 req/s)
            if "Too many" not in str(exc) or attempt == 4:
                raise
            _time.sleep(1.5 * (attempt + 1))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    d = pd.to_datetime(df["date"])
    if d.dt.tz is not None:
        d = d.dt.tz_convert(IST).dt.tz_localize(None)
    return df.assign(date=d).set_index("date").sort_index()


def warm_history(kite: Any, now: datetime, days: int = 6) -> pd.DataFrame:
    """NIFTY OHLC + bank/vix closes for the last few sessions, only minutes already closed."""
    start = (now - timedelta(days=days)).replace(tzinfo=None, hour=9, minute=15, second=0)
    end = now.replace(tzinfo=None)
    nf = _hist_minutes(kite, INDEX_TOKENS["NIFTY 50"], start, end)
    if nf.empty:
        return nf
    bk = _hist_minutes(kite, INDEX_TOKENS["NIFTY BANK"], start, end)
    vx = _hist_minutes(kite, INDEX_TOKENS["INDIA VIX"], start, end)
    out = nf[["open", "high", "low", "close"]].copy()
    out["bank_close"] = bk["close"].reindex(out.index).ffill() if not bk.empty else float("nan")
    out["vix_close"] = vx["close"].reindex(out.index).ffill() if not vx.empty else float("nan")
    return out[out.index + pd.Timedelta(minutes=1) <= pd.Timestamp(end)]  # closed minutes only


def build_engine(kite: Any, uni_dict: dict[int, dict[str, Any]], out_dir: Path = OUT) -> Engine:
    from kitequant.daily_research import todays_costs
    from kitequant.stream.model import OnlineModel
    from kitequant.stream.replay import LivePrior, pro_bias_for

    now = now_ist()
    uni = Universe.from_instruments(uni_dict)
    cfg = EngineConfig(
        mode="tick",
        status_every_s=2.0,
        decisions_log=True,
        deterministic=False,
        seed=int(_time.time()) % 100_000,
    )
    eng = Engine(
        uni,
        todays_costs(),
        cfg,
        pro_bias=pro_bias_for,
        out_dir=out_dir,
        memory_path=out_dir / "memory.jsonl",
    )
    hist = warm_history(kite, now)
    try:
        eng.prior_fn = LivePrior(eng.book, now.date(), hist=hist if not hist.empty else None)
    except FileNotFoundError as exc:
        print(f"[stream] prior unavailable: {exc}", flush=True)
    if not hist.empty:
        t0 = hist.index.to_numpy("datetime64[s]").astype("int64") - 19800
        bars = list(
            zip(
                t0.astype(float),
                hist["open"],
                hist["high"],
                hist["low"],
                hist["close"],
                strict=True,
            )
        )
        n = eng.rules.seed(bars[-400:])
        eng.regime.seed_from_minutes(
            hist["close"].to_numpy(), hist["vix_close"].to_numpy(), t0 + 60
        )
        print(f"[stream] warmed rules on {n} minute bars (last {hist.index[-1]})", flush=True)
    snap = out_dir / "online_model.npz"
    if snap.exists() and datetime.fromtimestamp(snap.stat().st_mtime, IST).date() == now.date():
        try:
            eng.model = OnlineModel.load(out_dir / "online_model")
            print("[stream] online model snapshot reloaded", flush=True)
        except Exception as exc:
            print(f"[stream] online model reload failed: {exc}", flush=True)
    eng._new_day(now.timestamp())  # Pro bias, risk day, expiry for today
    n = eng.restore(now.date())
    print(
        f"[stream] restored {n} trades today, day net Rs {eng.risk.day_net:,.0f}, "
        f"Pro bias {eng.rules.pro_bias:+d}",
        flush=True,
    )
    return eng


def run_child(stall_s: float = 20.0, until: time = UNTIL, out_dir: Path = OUT) -> int:
    """One websocket session. Returns 0 at `until`, 3 on silence (supervisor restarts)."""
    import kiteconnect as kc

    from kitequant.brokers.kite import KiteUnavailable, client, credentials, load_access_token
    from kitequant.recorder import _compact, build_universe

    kite = client()
    api_key, _ = credentials()
    token = load_access_token(api_key)
    if token is None:
        raise KiteUnavailable("No valid Kite session for today. Run:  kq login")
    uni_dict = build_universe(kite)
    eng = build_engine(kite, uni_dict, out_dir)
    from kitequant.stream.risk import PAUSE_FILE

    eng.risk.cfg.pause_file = PAUSE_FILE  # 2 Dec: seconds brain can be paused (practice mode)
    parser = TickParser()
    q: list[Tick] = []
    lock = threading.Lock()
    last = {"m": _time.monotonic(), "n": 0}

    def on_ticks(ws: Any, ticks: list[dict[str, Any]]) -> None:
        r = _time.time()
        out = []
        for raw in ticks:
            t = parser.from_record({**_compact(raw), "r": r})
            if t is not None:
                out.append(t)
        with lock:
            q.extend(out)
            last["m"] = _time.monotonic()
            last["n"] += len(out)

    def on_connect(ws: Any, response: Any) -> None:
        toks = list(uni_dict)
        ws.subscribe(toks)
        ws.set_mode(ws.MODE_FULL, toks)
        print(f"[stream] websocket connected, {len(toks)} instruments", flush=True)

    ws = kc.KiteTicker(api_key, token)
    ws.on_ticks = on_ticks
    ws.on_connect = on_connect
    ws.on_reconnect = lambda w, n: print(f"[stream] reconnecting (attempt {n})", flush=True)
    ws.on_error = lambda w, code, reason: print(f"[stream] ws error {code}: {reason}", flush=True)
    ws.connect(threaded=True)
    code = 0
    last_save = _time.monotonic()
    try:
        while now_ist().time() < until:
            sec = int(_time.time()) + 1
            _time.sleep(max(0.0, sec - _time.time()))
            with lock:
                batch = [t for t in q if t.ts < sec]
                q[:] = [t for t in q if t.ts >= sec]
            if batch:
                eng.on_ticks(batch)
            dec = eng.on_second(float(sec))
            if dec is not None and dec["action"] in ("buy", "credit"):
                print(
                    f"[stream] {dec['ts']} {dec['action'].upper()} dir {dec['direction']:+d} "
                    f"edge Rs {dec['edge_rs']} | {dec['why']}",
                    flush=True,
                )
            if eng.trades and getattr(eng, "_printed", 0) != len(eng.trades):
                tr = eng.trades[-1]
                print(
                    f"[stream] CLOSED {tr['symbol']} {tr['reason']} net Rs {tr['net']:+,.0f} "
                    f"(day Rs {eng.risk.day_net:+,.0f})",
                    flush=True,
                )
                eng._printed = len(eng.trades)  # type: ignore[attr-defined]
            if _time.monotonic() - last_save > 300:
                eng.model.save(out_dir / "online_model")
                last_save = _time.monotonic()
            silent = _time.monotonic() - last["m"]
            if silent > stall_s and time(9, 15) <= now_ist().time() <= time(15, 30):
                msg = f"{now_ist():%H:%M:%S} no ticks for {silent:.0f}s -> restart"
                print(f"[stream] {msg}", flush=True)
                with (out_dir / "gaps.log").open("a", encoding="utf-8") as g:
                    g.write(msg + "\n")
                code = 3
                break
    except KeyboardInterrupt:
        print("[stream] stopped by user", flush=True)
    finally:
        with contextlib.suppress(Exception):
            ws.close()
        eng.write_status()
        with contextlib.suppress(Exception):
            eng.model.save(out_dir / "online_model")
        print(
            f"[stream] session end: {len(eng.trades)} trades, day net Rs {eng.risk.day_net:,.0f}",
            flush=True,
        )
    return code


def run_supervised(until: time = UNTIL) -> int:
    """Restart the child on silence (exit 3) or a crash, until `until`."""
    OUT.mkdir(parents=True, exist_ok=True)
    while now_ist().time() < until:
        p = subprocess.run(
            [sys.executable, "-m", "kitequant.cli", "stream", "--paper", "--child"], check=False
        )
        if p.returncode == 0:
            return 0
        print(f"[stream] child exited {p.returncode}; restarting in 3 s", flush=True)
        with (OUT / "gaps.log").open("a", encoding="utf-8") as g:
            g.write(json.dumps({"ts": now_ist().isoformat(), "child_exit": p.returncode}) + "\n")
        _time.sleep(3)
    return 0
