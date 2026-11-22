"""Dashboard. Run:  uv run streamlit run apps/dashboard.py

Tabs:
- Live: read-only status of `kq paper` (positions, PnL, trades, stops) and the kill button.
- Settings: the control panel. Edits config/profile.yaml within hard guardrails. Changes
  apply at the NEXT `kq paper` start, never to a running session.
"""
# REUSE-CHECKED: dashboard|streamlit across repo -> extends the existing apps/dashboard.py

from __future__ import annotations

import json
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

live_tab, settings_tab = st.tabs(["Live", "Settings"])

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
        return GUARDRAILS[key]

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
