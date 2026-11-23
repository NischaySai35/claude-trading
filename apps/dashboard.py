"""Dashboard. Run:  uv run streamlit run apps/dashboard.py

Tabs:
- Live: read-only status of `kq paper` (positions, PnL, trades, stops) and the kill button.
- Settings: the control panel. Edits config/profile.yaml within hard guardrails. Changes
  apply at the NEXT `kq paper` start, never to a running session.
"""
# REUSE-CHECKED: dashboard|streamlit across repo -> extends the existing apps/dashboard.py

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from pathlib import Path

import streamlit as st

from kitequant.config import load_market_rules
from kitequant.profile import (
    GUARDRAILS,
    PROFILE_PATH,
    STRATEGIES,
    TIMEFRAMES,
    Profile,
    ProfileError,
    load_profile,
    save_profile,
)
from kitequant.safety import is_killed, kill_reason, set_kill

st.set_page_config(page_title="Kite-Quant", layout="wide")

_BUY_RE = re.compile(
    r"BUY (?P<sym>\S+) @ (?P<px>[\d.]+) x(?P<qty>\d+) \(Rs (?P<cost>[\d,]+)\) "
    r"target (?P<tgt>[\d.]+) stop (?P<stop>[\d.]+) \| NIFTY (?P<spot>[\d,.]+) "
    r"broke range (?P<lo>[\d,.]+)-(?P<hi>[\d,.]+)"
)
_EXIT_WHY = {
    "STOP": "The option's bid fell to or below the stop price, so it sold at the bid.",
    "TARGET": "The option's bid reached the target, so it took profit.",
    "TIME": "The maximum holding time passed without hitting the target or stop.",
    "FLAT": "End-of-day flatten time; every position closes.",
    "KILL": "The kill switch was pressed.",
}


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def explain_trade(n: int, t: dict, events: list[str]) -> None:
    """Plain-language breakdown of one fast-options trade from its record + BUY event."""
    import datetime as dt

    opened = dt.datetime.fromisoformat(t["opened"])
    closed = dt.datetime.fromisoformat(t["closed"])
    secs = (closed - opened).total_seconds()
    m = next((_BUY_RE.search(e) for e in events if f"BUY {t['symbol']}" in e and _BUY_RE.search(e)), None)
    won = t["net"] > 0
    with st.expander(
        f"Trade {n}: {t['symbol']} · {'WIN' if won else 'LOSS'} Rs {t['net']:,.0f} · "
        f"{t['reason']} after {secs:.0f}s",
        expanded=True,
    ):
        qty, entry, exitp = t["qty"], t["entry"], t["exit"]
        gross = (exitp - entry) * qty
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Entry", f"{entry:.2f}", opened.strftime("%H:%M:%S"), delta_color="off")
        c2.metric("Exit", f"{exitp:.2f}", closed.strftime("%H:%M:%S"), delta_color="off")
        c3.metric("Held", f"{secs // 60:.0f}m {secs % 60:.0f}s")
        c4.metric("Net (after charges)", f"Rs {t['net']:,.0f}", f"charges Rs {t['charges']:.0f}",
                  delta_color="off")
        if m:
            lo, hi, spot = _num(m["lo"]), _num(m["hi"]), _num(m["spot"])
            tgt, stop = float(m["tgt"]), float(m["stop"])
            broke = lo - spot if t["side"] == "PE" else spot - hi
            st.markdown(
                f"**Why this trade.** NIFTY's 5-minute bar closed at **{spot:,.1f}**, "
                f"{broke:,.1f} points {'below the range low' if t['side'] == 'PE' else 'above the range high'} "
                f"({lo:,.1f}–{hi:,.1f}). The rule is to buy a "
                f"{'PUT (bet on a fall)' if t['side'] == 'PE' else 'CALL (bet on a rise)'} "
                f"when a 5-minute bar closes outside the opening range.\n\n"
                f"**Why this strike/price.** The {t['strike']:.0f} {t['side']} was the nearest strike to ATM "
                f"that fits Rs 10k with a premium of at least Rs 20. It was bought at the live ask, "
                f"**{entry:.2f} × {qty} = Rs {entry * qty:,.0f}**.\n\n"
                f"**Plan.** Target **{tgt:.2f}** (+{(tgt / entry - 1):.0%}) = +Rs {(tgt - entry) * qty:,.0f}; "
                f"stop **{stop:.2f}** ({(stop / entry - 1):.0%}) = −Rs {(entry - stop) * qty:,.0f} before charges."
            )
            slip = (stop - exitp) if t["reason"] == "STOP" else 0.0
            st.markdown(
                f"**How it exited: {t['reason']}.** {_EXIT_WHY.get(t['reason'], '')} "
                f"Held {secs:.0f} s. Gross Rs {gross:,.0f} + charges Rs {t['charges']:.0f} "
                f"= **net Rs {t['net']:,.0f}**."
                + (
                    f" The stop sat at {stop:.2f}, but the first bid at or below it was {exitp:.2f}, "
                    f"so it filled **{slip:.2f} below the stop** (Rs {slip * qty:,.0f} extra). On "
                    "expiry day, prices jump between ticks."
                    if slip > 0
                    else ""
                )
            )
        else:
            st.caption("BUY event not found for this trade; showing the record only.")
        ticks = Path(f"data/ticks/{opened.date()}.csv")
        if ticks.exists():
            try:
                import pandas as pd

                df = pd.read_csv(ticks, header=None, usecols=[0, 2], names=["ts", "price"])
                df["ts"] = pd.to_datetime(df["ts"])
                w = df[(df.ts >= opened - dt.timedelta(minutes=15)) & (df.ts <= closed + dt.timedelta(minutes=15))]
                if not w.empty:
                    st.caption("NIFTY futures price ±15 min around the trade (entry → exit window shaded)")
                    import altair as alt

                    line = alt.Chart(w).mark_line().encode(
                        x=alt.X("ts:T", title=None), y=alt.Y("price:Q", scale=alt.Scale(zero=False))
                    )
                    band = alt.Chart(pd.DataFrame({"a": [opened], "b": [closed]})).mark_rect(
                        opacity=0.3, color="#e45756"
                    ).encode(x="a:T", x2="b:T")
                    st.altair_chart(band + line, use_container_width=True)
            except Exception as exc:  # chart is a nice-to-have
                st.caption(f"chart unavailable: {exc}")
rules = load_market_rules()

# ---------------------------------------------------------------- sidebar
run_dir = Path(st.sidebar.text_input("Run directory", "runs/paper"))
auto = st.sidebar.checkbox("Auto-refresh live tab", value=True)
refresh = st.sidebar.slider("Refresh (s)", 2, 30, 5)
st.sidebar.markdown("### Kill switch")
if is_killed():
    st.sidebar.error(f"KILLED: {kill_reason()}  (re-arm from terminal: `kq unkill`)")
elif st.sidebar.button("KILL: flatten & stop", type="primary"):
    set_kill("dashboard")
    st.sidebar.error("Kill switch set")

smart_tab, lab_tab, live_tab, settings_tab = st.tabs(
    ["Rs 10k options brain", "Brain lab (personas)", "Futures (systems test)", "Settings"]
)

_FACTOR_HELP = {
    "orb": "Position vs the 09:15-09:30 opening range",
    "trend": "Fast (9) vs slow (21) minute average",
    "momentum": "Last 5-minute move",
    "session": "Price vs today's average price",
    "oi": "Option open interest: PCR + room to call/put walls",
    "flow": "ATM call premium vs ATM put premium change (buyer pressure)",
    "maxpain": "Expiry-day pull toward max pain (after 12:00)",
    "oi_flow": "New put writing (bullish) vs new call writing (bearish) near ATM, last ~10 min",
    "iv_trend": "ATM implied volatility trend: rising IV = fear building (bearish)",
    "bank": "Bank NIFTY last-5-minute move confirming (~35% of NIFTY)",
    "levels": "Room to yesterday's high/low/close and round 100s (support/resistance)",
}


def render_brain(f: dict) -> None:
    d = f.get("smart") or {}
    if not d:
        st.info("Warming up: no decision yet.")
        return
    score = float(d.get("score") or 0)
    blocked = d.get("blocked") or []
    st.subheader("🧠 What it is thinking right now")
    lean = "CALL (up)" if score > 0 else "PUT (down)"
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total score", f"{score:+.2f}", f"leans {lean}", delta_color="off")
    c2.metric("ATR (5-min, pts)", f"{d.get('atr5')}")
    c3.metric("21-min average", f"{d.get('ema21'):,}" if d.get("ema21") else "-")
    c4.metric("India VIX", f"{d.get('vix'):.2f}" if d.get("vix") else "-")
    if blocked:
        st.warning("Not trading because: " + " · ".join(blocked))
    else:
        st.success("All checks passed: entering / in position")
    rows = []
    for k, v in (d.get("factors") or {}).items():
        w = (d.get("weights") or {}).get(k, 0)
        rows.append({
            "signal": k,
            "what it measures": _FACTOR_HELP.get(k, ""),
            "value (-1 bear .. +1 bull)": v,
            "weight (adapts live)": w,
            "contribution": round(v * w, 3),
        })
    st.dataframe(rows, use_container_width=True, hide_index=True)
    ch = d.get("chain") or {}
    if ch:
        st.caption(
            f"Options positioning: PCR {ch.get('pcr')} · biggest call OI (resistance) "
            f"{ch.get('call_wall'):,.0f} · biggest put OI (support) {ch.get('put_wall'):,.0f} · "
            f"max pain {ch.get('max_pain'):,.0f}"
        )
    st.caption(
        "A trade needs |score| >= 0.40 (0.55 after 13:30) AND no trap gate (chasing, climax "
        "bar, choppy market, wide spread). Weights shift toward signals that predicted the "
        "next 5 minutes correctly today."
    )


def render_options(path: str, title: str, smart: bool) -> None:
    fast_file = Path(path)
    if not fast_file.exists():
        st.info(f"No status yet at {path}. Start the trader first.")
    else:
        f = json.loads(fast_file.read_text("utf-8"))
        st.title(title)
        st.caption(f"Last update {f.get('ts')} · simulated fills only · no real orders")
        cap = float(f.get("capital") or 0)
        eq = float(f.get("equity") or 0)
        day = float(f.get("day_net") or 0)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Equity (Rs)", f"{eq:,.0f}", f"{eq - cap:+,.0f}")
        c2.metric("Day net PnL (Rs)", f"{day:,.0f}")
        wr = f.get("win_rate")
        c3.metric("Trades / wins", f"{f.get('trades', 0)} / {f.get('wins', 0)}",
                  f"{wr:.0%}" if wr is not None else None)
        c4.metric("State", "HALTED" if f.get("halted") else "OK")
        orr = f.get("opening_range") or [None, None]
        pos = f.get("open_position")
        now_t = str(f.get("ts", ""))[11:16]
        if f.get("halted"):
            st.error("🛑 STOPPED for today (halted by a risk limit or the kill switch). No new trades.")
        elif pos:
            st.warning(
                f"🟠 IN A TRADE NOW: {pos.get('symbol', pos)}. See 'Open position' below for entry, "
                "target and stop."
            )
        elif now_t and now_t < "09:30":
            st.info("⏳ WAITING: building the opening range (09:15–09:30). Trading starts at 09:30.")
        elif now_t and now_t >= "14:30":
            st.info("✅ DONE for new entries (no entries after 14:30). Everything is flat by 15:00.")
        elif smart:
            st.info(f"⏳ WAITING for the signals to agree (no open trade). NIFTY "
                    f"{f.get('nifty') or 0:,.1f}. Trades used today: {f.get('trades', 0)} of {f.get('max_trades', 10)}.")
        elif orr[0] is not None:
            st.info(
                f"⏳ WAITING for a signal (no open trade). It buys a **CALL** if a 5-minute bar closes "
                f"above **{orr[1]:,.1f}**, or a **PUT** if one closes below **{orr[0]:,.1f}**. "
                f"NIFTY is now {f.get('nifty') or 0:,.1f}. Trades used today: {f.get('trades', 0)} of {f.get('max_trades', 10)}."
            )
        st.progress(min(max(day / 5000.0, 0.0), 1.0), text=f"Goal Rs 5,000: Rs {day:,.0f}")
        if smart:
            render_brain(f)
        a, b = st.columns(2)
        a.metric("NIFTY spot", f"{f.get('nifty') or 0:,.2f}")
        b.metric("Opening range", f"{orr[0]} – {orr[1]}")
        st.subheader("Open position")
        st.json(f.get("open_position") or {"-": "flat"})
        st.subheader("Trades (net of charges)")
        st.dataframe(list(reversed(f.get("trade_log") or [])), use_container_width=True)
        st.subheader("Trade explainer: why, at what price, how it exited")
        for i, t in enumerate(reversed(f.get("trade_log") or [])):
            explain_trade(len(f.get("trade_log") or []) - i, t, f.get("events") or [])
        journal = Path("docs/14-trade-journal.md")
        if journal.exists():
            with st.expander("Lessons journal (post-mortems + hypotheses)"):
                st.markdown(journal.read_text("utf-8"))
        if f.get("events"):
            st.subheader("Events")
            st.dataframe(list(reversed(f["events"])), use_container_width=True)


with smart_tab:
    render_options("runs/smart/status.json", "Rs 10k options brain (PAPER)", True)

with lab_tab:
    st.title("Brain lab: personas on the same market (PAPER)")
    st.caption(
        "balanced = main brain · aggressive = weaker signals, bigger risk · deep = 8+ of 11 "
        "signals must agree, bigger bets · contrarian = fades stretched moves"
    )
    src = st.radio("Source", ["live (runs/lab)", "replay (runs/lab-replay)"], horizontal=True)
    root = Path("runs/lab") if src.startswith("live") else None
    if root is None:
        days = sorted(p.name for p in Path("runs/lab-replay").glob("*") if p.is_dir())
        if days:
            root = Path("runs/lab-replay") / st.selectbox("Day", days, index=len(days) - 1)
    rows, dirs = [], {}
    for d in sorted(root.glob("*")) if root and root.exists() else []:
        fs = d / "status.json"
        if fs.exists():
            x = json.loads(fs.read_text("utf-8"))
            dirs[d.name] = str(fs)
            tl = x.get("trade_log") or []
            rows.append({
                "persona": d.name,
                "day net Rs": round(float(x.get("day_net") or 0)),
                "trades": x.get("trades", 0),
                "wins": x.get("wins", 0),
                "win %": f"{(x.get('win_rate') or 0):.0%}",
                "worst Rs": round(min((t["net"] for t in tl), default=0)),
                "best Rs": round(max((t["net"] for t in tl), default=0)),
                "state": "HALTED" if x.get("halted") else ("IN TRADE" if x.get("open_position") else "OK"),
            })
    if rows:
        st.dataframe(sorted(rows, key=lambda r: -r["day net Rs"]), use_container_width=True,
                     hide_index=True)
        pick = st.selectbox("Look inside a persona", list(dirs))
        render_options(dirs[pick], f"Persona: {pick}", True)
    else:
        st.info("No lab results yet. Live: `uv run kq lab`. Replay: `uv run kq lab-replay YYYY-MM-DD`.")

# ---------------------------------------------------------------- live
with live_tab:
    status_file = run_dir / "status.json"
    if not status_file.exists():
        st.info(f"No status yet at {status_file}. Start `uv run kq paper` first.")
    else:
        s = json.loads(status_file.read_text("utf-8"))
        st.title(f"Paper trading: {s['strategy']}")
        st.caption(f"Last update {s['ts']} · ticks {s['ticks_seen']} · simulated fills only")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Day net PnL (Rs)", f"{s['day_net_pnl']:,.0f}")
        c2.metric("Total net PnL (Rs)", f"{s['total_net_pnl']:,.0f}")
        c3.metric("Orders today", s["orders_today"])
        state = "HALTED" if s["halted"] else ("KILLED" if s["kill_switch"] else "OK")
        c4.metric("State", state)
        trades = s["trades"]
        if trades:
            wins = sum(1 for t in trades if t["net"] > 0)
            st.caption(
                f"Win rate (after charges): {wins}/{len(trades)} = "
                f"{wins / len(trades):.0%}  ·  judge by Rs/trade, not win rate alone"
            )
        st.subheader("Open positions")
        st.table(s["positions"] or {"-": {"qty": 0}})
        st.subheader("Resting stops")
        st.table(s["resting_stops"] or {"-": {"stop": None}})
        st.subheader("Recent trades (net of all charges)")
        st.dataframe(list(reversed(trades)), use_container_width=True)
        if s["rejections"]:
            st.subheader("Risk rejections")
            st.json(s["rejections"])

# ---------------------------------------------------------------- settings
with settings_tab:
    st.header("Control panel")
    st.caption(
        "Saved to config/profile.yaml. Applies at the next `kq paper` start. "
        "Ranges are hard safety limits."
    )
    try:
        cur = load_profile(PROFILE_PATH, rules) if PROFILE_PATH.exists() else None
    except ProfileError as exc:
        st.error(f"Current profile invalid: {exc}")
        cur = None
    cur = cur or Profile(instrument="NIFTY-FUT", capital=250000.0)

    def rng(key: str) -> tuple[float, float]:
        lo, hi = GUARDRAILS[key]
        return float(lo), float(hi)  # streamlit rejects mixed int/float args

    with st.form("profile"):
        st.subheader("Compulsory")
        a, b, c = st.columns(3)
        instruments = sorted(rules.instruments)
        instrument = a.selectbox(
            "Instrument",
            instruments,
            index=instruments.index(cur.instrument) if cur.instrument in instruments else 0,
        )
        capital = b.number_input("Capital (Rs)", *rng("capital"), float(cur.capital), step=10000.0)
        c.selectbox("Mode", ["paper"], help="Live trading unlocks only after the paper gates")

        st.subheader("Strategy")
        a, b, c = st.columns(3)
        strategy = a.selectbox("Strategy", STRATEGIES, index=STRATEGIES.index(cur.strategy))
        tf = b.selectbox(
            "Decision timeframe (min)", TIMEFRAMES, index=TIMEFRAMES.index(cur.timeframe_min)
        )
        rr = c.slider("Target / stop (rr)", *rng("rr"), float(cur.rr), 0.1)
        a, b = st.columns(2)
        stop_pct = a.slider("Stop width (% of price)", *rng("stop_pct"), float(cur.stop_pct), 0.01)
        max_tpd = int(b.slider("Max trades per day", 1, 20, int(cur.max_trades_per_day)))

        st.subheader("Risk")
        a, b, c, d = st.columns(4)
        risk = a.slider(
            "Risk per trade %", *rng("risk_per_trade_pct"), float(cur.risk_per_trade_pct), 0.05
        )
        daily = b.slider(
            "Daily loss stop %", *rng("daily_loss_pct"), float(cur.daily_loss_pct), 0.1
        )
        weekly = c.slider(
            "Weekly loss stop %", *rng("weekly_loss_pct"), float(cur.weekly_loss_pct), 0.5
        )
        mdd = d.slider(
            "Max drawdown (retire) %", *rng("max_drawdown_pct"), float(cur.max_drawdown_pct), 1.0
        )

        st.subheader("ML filter")
        a, b = st.columns(2)
        ml_on = a.checkbox(
            "Enable ML confidence filter",
            cur.ml_filter.enabled,
            help="Only after `kq winrate` shows an out-of-sample edge",
        )
        conf = b.slider(
            "Min P(win)", *rng("min_confidence"), float(cur.ml_filter.min_confidence), 0.05
        )
        submitted = st.form_submit_button("Save settings", type="primary")

    if submitted:
        new = replace(
            cur,
            instrument=instrument,
            capital=float(capital),
            mode="paper",
            strategy=strategy,
            timeframe_min=int(tf),
            rr=float(rr),
            stop_pct=float(stop_pct),
            max_trades_per_day=max_tpd,
            risk_per_trade_pct=float(risk),
            daily_loss_pct=float(daily),
            weekly_loss_pct=float(weekly),
            max_drawdown_pct=float(mdd),
            ml_filter=replace(cur.ml_filter, enabled=ml_on, min_confidence=float(conf)),
        )
        try:
            warnings = new.validate(rules)
            save_profile(new, PROFILE_PATH, rules)
            st.success("Saved. Restart `kq paper` to apply.")
            for w in warnings:
                st.warning(w)
        except ProfileError as exc:
            st.error(f"Not saved: {exc}")

if auto:
    time.sleep(refresh)
    st.rerun()
