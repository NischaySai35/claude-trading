"""Big Move Hunter: ONE paper ticket (user OK 27 Nov 2026, risk ~Rs 2,800, outside the brains' caps).

REUSE-CHECKED: bigmove|ticket|orb|opening range -> research/bigmove_*.py, capped_tickets.py and
strategies/orb.py are offline backtests on bars; nothing runs a live one-shot paper ticket off
runs/stream/live.json, so this small runner is new.

Rule (stated to the user before the OK):
- Entry: first 1-minute NIFTY close beyond the opening range in the Pro-bias direction
  (bias +1 -> close above OR high -> buy ATM CE). Window 09:45-13:30. One trade only.
- 1 lot (65), ATM strike (nearest 50), current weekly expiry. Fill at the ask, exit at the bid.
- Exits: stop -25% premium (also hard Rs 2,800 money stop), target +45%, time 15:15.
Reads prices from runs/stream/live.json (written by `kq stream`), so it uses no websocket.
PAPER ONLY: it never places orders.

usage: python research/bigmove_ticket.py OR_HIGH OR_LOW [BIAS]
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "runs" / "stream" / "live.json"
OUT = ROOT / "runs" / "bigmove"
OUT.mkdir(parents=True, exist_ok=True)
STATUS = OUT / "status.json"
LOG = OUT / f"log-{datetime.now():%Y-%m-%d}.txt"

OR_HI, OR_LO = float(sys.argv[1]), float(sys.argv[2])
BIAS = int(sys.argv[3]) if len(sys.argv) > 3 else 1
QTY, STOP_PCT, TGT_PCT, MAX_LOSS = 65, 0.25, 0.45, 2800.0
CHARGES = 60.0
W0, W1, T_EXIT = "09:45", "13:30", "15:15"


def log(msg: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def snap() -> dict | None:
    try:
        s = json.loads(LIVE.read_text(encoding="utf-8"))
    except Exception:
        return None
    age = (datetime.now().astimezone() - datetime.fromisoformat(s["ts"])).total_seconds()
    return s if age < 30 else None


def quote(s: dict, strike: float, side: str) -> tuple[float, float] | None:
    for r in s["chain"]:
        if r["strike"] == strike:
            b, a = r.get(f"{side} bid"), r.get(f"{side} ask")
            if b and a and a >= b > 0:
                return float(b), float(a)
    return None


state: dict = {"state": "waiting", "or": [OR_HI, OR_LO], "bias": BIAS}
if STATUS.exists():
    prev = json.loads(STATUS.read_text())
    if prev.get("day") == f"{datetime.now():%Y-%m-%d}":
        state = prev
state["day"] = f"{datetime.now():%Y-%m-%d}"
log(f"start state={state['state']} OR {OR_LO}-{OR_HI} bias {BIAS:+d}")
last_min, last_px = None, None

while True:
    now = datetime.now()
    hm = f"{now:%H:%M}"
    s = snap()
    if s is None:
        state["warn"] = "live.json stale (is kq stream running?)"
    else:
        state.pop("warn", None)
        nifty = float(s["nifty"])
        if state["state"] == "waiting":
            # minute close = last price seen in the previous minute
            if last_min and hm != last_min and W0 <= last_min < W1:
                up = BIAS > 0 and last_px > OR_HI
                dn = BIAS < 0 and last_px < OR_LO
                if up or dn:
                    side = "CE" if up else "PE"
                    strike = round(nifty / 50) * 50
                    q = quote(s, strike, side)
                    if q:
                        prem = q[1]
                        state.update(
                            state="open", side=side, strike=strike, entry=prem,
                            entry_ts=now.isoformat(timespec="seconds"), entry_nifty=nifty,
                            stop=round(max(prem * (1 - STOP_PCT), prem - MAX_LOSS / QTY), 2),
                            target=round(prem * (1 + TGT_PCT), 2),
                        )
                        log(f"ENTRY {strike:.0f} {side} @ {prem} (ask), NIFTY {nifty} "
                            f"[1m close {last_px} vs OR {OR_LO}-{OR_HI}] stop {state['stop']} "
                            f"target {state['target']} worst ~Rs "
                            f"{(prem - state['stop']) * QTY + CHARGES:,.0f}")
            if hm >= W1 and state["state"] == "waiting":
                state["state"] = "no_trade"
                log("window closed, no breakout -> no trade")
            last_min, last_px = hm, nifty
        elif state["state"] == "open":
            q = quote(s, state["strike"], state["side"])
            if q:
                bid = q[0]
                pnl = (bid - state["entry"]) * QTY - CHARGES
                state.update(bid=bid, pnl=round(pnl), nifty=nifty,
                             peak=max(state.get("peak", -10**9), round(pnl)))
                why = None
                if bid <= state["stop"]:
                    why = "stop -25%"
                elif bid >= state["target"]:
                    why = "target +45%"
                elif hm >= T_EXIT:
                    why = "time 15:15"
                if why:
                    state.update(state="closed", exit=bid, exit_ts=now.isoformat(timespec="seconds"),
                                 exit_why=why, net=round(pnl))
                    log(f"EXIT {why} @ {bid} (bid), NIFTY {nifty}, net Rs {pnl:,.0f}")
    state["ts"] = now.isoformat(timespec="seconds")
    STATUS.write_text(json.dumps(state, indent=1))
    if state["state"] in ("closed", "no_trade"):
        break
    time.sleep(1)
