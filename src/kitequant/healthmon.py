"""Live health monitor for the trading day: recorder, minute brain, seconds brain, dashboard.

REUSE-CHECKED: health|watchdog|doctor -> watchdog.py is broker-truth risk logic for live
orders (ADR-0008), `kq doctor` is a one-shot connection check, and the recorder/stream
watchdogs only guard their own socket. Nothing watches ALL processes from outside, which is
how the minute brain sat blind 11:32-15:05 on 1 Dec unnoticed. Hence this module.

Prints one line only when something CHANGES (ALERT / OK / TRADE / INFO), so it can be tailed
or watched by a monitor. Also writes runs/health/status.json each cycle.

Run:  uv run --no-sync python -m kitequant.healthmon   (exits after 15:35 IST)
"""

from __future__ import annotations

import glob
import json
import math
import os
import time as _time
import urllib.request
from datetime import datetime, time
from pathlib import Path

from kitequant.core.timeutil import now_ist

ROOT = Path(__file__).resolve().parents[2]
MINUTE = ROOT / "runs/lab/minute/status.json"
STREAM = ROOT / "runs/stream/status.json"
OUT = ROOT / "runs/health/status.json"
EVERY_S = 20
STALE_S = 60  # status file not rewritten for this long -> process dead/stuck
FROZEN_S = 180  # NIFTY value unchanged this long while the other feed moves -> blind
MAX_GAP_PTS = 20.0  # minute vs seconds brain NIFTY disagreement -> one feed is stale
OPEN, CLOSE = time(9, 15), time(15, 30)
MINUTE_END = time(15, 5)  # kq lab --personas minute runs until 15:05
# 2 and 3 Dec: Kite's NSE:NIFTY 50 LTP stops changing at 15:15:01 (futures keep trading), so a
# frozen index after this time is the market side, not a blind feed.
INDEX_FREEZE = time(15, 15)


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _age(ts: str | None, now: datetime) -> float | None:
    if not ts:
        return None
    try:
        return (now - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        return None


def _num(x: object) -> float | None:
    try:
        v = float(x)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _dashboard_ok() -> bool:
    try:
        with urllib.request.urlopen("http://localhost:8501/_stcore/health", timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def _recorder_age(day: str, now_epoch: float) -> float | None:
    files = glob.glob(str(ROOT / f"data/raw/{day}/ticks-*.jsonl.gz"))
    if not files:
        return None
    return now_epoch - max(os.path.getmtime(f) for f in files)


def check(now: datetime, mem: dict) -> dict[str, tuple[bool, str]]:
    """Return {component: (ok, detail)}; `mem` carries NIFTY-change times between cycles."""
    market = OPEN <= now.time() <= CLOSE
    res: dict[str, tuple[bool, str]] = {}
    m, s = _read(MINUTE), _read(STREAM)

    for name, st in (("minute brain", m), ("seconds brain", s)):
        if st is None:
            res[name] = (False, "no status file")
            continue
        age = _age(st.get("ts"), now)
        nifty = st.get("nifty")
        last = mem.setdefault(name, {"nifty": nifty, "since": now})
        if nifty != last["nifty"]:
            last.update(nifty=nifty, since=now)
        frozen = (now - last["since"]).total_seconds()
        if name == "seconds brain" and now.time() > CLOSE:
            res[name] = (True, f"session ended: trades {st.get('trades')}, "
                               f"net Rs {st.get('day_net')}")
            continue
        if name == "minute brain" and now.time() >= MINUTE_END:
            # kq lab stops by design at 15:05 (2 Dec: false "dead" alert at 15:06)
            res[name] = (True, f"ended for the day: trades {st.get('trades')}, "
                               f"net Rs {st.get('day_net')}")
            continue
        if age is None or age > STALE_S:
            res[name] = (False, f"status not updated for {age or -1:.0f}s (dead or stuck)")
        elif market and frozen > FROZEN_S and now.time() < INDEX_FREEZE:
            res[name] = (False, f"NIFTY frozen at {nifty} for {frozen:.0f}s (feed blind)")
        else:
            res[name] = (True, f"NIFTY {nifty}, trades {st.get('trades')}, "
                               f"net Rs {st.get('day_net')}")

    mn, sn = _num((m or {}).get("nifty")), _num((s or {}).get("nifty"))
    if mn and sn and market and now.time() < MINUTE_END:  # minute brain's NIFTY is stale after
        gap = abs(mn - sn)
        res["feeds agree"] = (gap <= MAX_GAP_PTS, f"minute vs seconds NIFTY gap {gap:.1f} pts")

    rec = _recorder_age(now.date().isoformat(), _time.time())
    if market:
        res["recorder"] = (rec is not None and rec < STALE_S,
                           "no file today" if rec is None else f"last write {rec:.0f}s ago")
    res["dashboard"] = (_dashboard_ok(), "http://localhost:8501")
    return res


def _trades(m: dict | None, s: dict | None) -> list[str]:
    out = []
    for name, st in (("minute", m), ("seconds", s)):
        for t in (st or {}).get("trade_log") or []:
            if isinstance(t, dict):
                key = t.get("symbol"), t.get("opened") or t.get("entry_time")
                out.append(f"{name}|{key[0]}|{key[1]}|{t.get('net')}")
    return out


def main() -> None:
    mem: dict = {}
    state: dict[str, bool] = {}
    seen: set[str] = set(_trades(_read(MINUTE), _read(STREAM)))
    opened: dict[str, str] = {}
    print(f"[health] {now_ist():%H:%M:%S} monitor started", flush=True)
    while now_ist().time() < time(15, 35):
        now = now_ist()
        res = check(now, mem)
        for comp, (ok, detail) in res.items():
            if state.get(comp) != ok:
                tag = "OK   " if ok else "ALERT"
                print(f"[health] {now:%H:%M:%S} {tag} {comp}: {detail}", flush=True)
                state[comp] = ok
        m, s = _read(MINUTE), _read(STREAM)
        for name, st in (("minute", m), ("seconds", s)):
            pos = (st or {}).get("open_position")
            # key on identity only: mark/peak change every tick (11:13 duplicate OPENED alerts)
            key = (f"{pos.get('symbol')}|{pos.get('entry_time') or pos.get('opened')}"
                   if isinstance(pos, dict) else str(pos or ""))
            if key and opened.get(name) != key:
                sym = pos.get("symbol") if isinstance(pos, dict) else pos
                print(f"[health] {now:%H:%M:%S} TRADE {name} brain OPENED {sym}", flush=True)
            opened[name] = key
        for t in _trades(m, s):
            if t not in seen:
                seen.add(t)
                b, sym, _, net = t.split("|")
                msg = f"TRADE {b} brain CLOSED {sym} net Rs {net}"
                print(f"[health] {now:%H:%M:%S} {msg}", flush=True)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({"ts": now.isoformat(), "checks": {
            k: {"ok": ok, "detail": d} for k, (ok, d) in res.items()}}, indent=2), "utf-8")
        _time.sleep(EVERY_S)
    print(f"[health] {now_ist():%H:%M:%S} market closed, monitor stopped", flush=True)


if __name__ == "__main__":
    main()
