"""`kq` command-line interface.

kq synth     generate synthetic 1-minute data (no edge by construction)
kq backtest  run a strategy + random-entry baselines, print the gate verdict
kq costs     round-trip cost / break-even calculator
kq login     manual daily Kite login (stores today's token locally)
kq fetch     download Kite historical bars to CSV
kq paper     paper-trade on live Kite ticks (or --replay a CSV); never sends orders
kq kill      trip the kill switch;  kq unkill  re-arm (asks for confirmation)
"""
# REUSE-CHECKED: cli|argparse|main across repo -> no existing code (new repo)

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from kitequant.backtest import format_report, random_baseline, run_backtest
from kitequant.config import RiskLimits, load_market_rules, load_risk_limits
from kitequant.core.timeutil import IST, at, now_ist
from kitequant.costs import CostModel
from kitequant.data.bars import read_bars_csv, write_bars_csv
from kitequant.data.synthetic import generate_intraday
from kitequant.profile import PROFILE_PATH, Profile, ProfileError, profile_from_dict
from kitequant.safety import DEFAULT_KILL_FILE, clear_kill, kill_reason, set_kill
from kitequant.strategies.base import Strategy
from kitequant.strategies.baselines import MovingAverageCross, RandomEntry
from kitequant.strategies.orb import OpeningRangeBreakout
from kitequant.strategies.vwap import VwapReversion


def research_limits(p: Profile) -> RiskLimits:
    """Full-sample measurement: no drawdown retirement, weekly stop or loss-streak pause."""
    return replace(
        p.risk_limits(),
        max_total_drawdown_pct=99.0,
        max_weekly_loss_pct=99.0,
        loss_streak_limit=10_000,
    )


FLAG_TO_FIELD = {
    "symbol": "instrument",
    "strategy": "strategy",
    "tf": "timeframe_min",
    "rr": "rr",
    "stop_pct": "stop_pct",
    "slippage_bps": "slippage_bps",
    "capital": "capital",
}


def resolve_profile(a: argparse.Namespace, strict: bool) -> Profile:
    """profile.yaml (or defaults) + any explicitly given command-line flags.
    strict=True (paper): guardrail violations stop the run. strict=False (research): warn."""
    rules = load_market_rules()
    path = Path(a.profile) if getattr(a, "profile", None) else PROFILE_PATH
    if path.exists():
        raw = yaml.safe_load(path.read_text("utf-8")) or {}
        p = profile_from_dict(raw)
    else:
        p = Profile(instrument="NIFTY-FUT", capital=load_risk_limits().capital)
    changes = {
        f: getattr(a, k) for k, f in FLAG_TO_FIELD.items() if getattr(a, k, None) is not None
    }
    p = replace(p, **changes)
    if getattr(a, "ml_off", False):
        p = replace(p, ml_filter=replace(p.ml_filter, enabled=False))
    try:
        for w in p.validate(rules):
            print(f"WARNING: {w}")
    except ProfileError as exc:
        if strict:
            raise SystemExit(f"profile rejected: {exc}") from None
        print(f"(research run outside paper guardrails: {exc})")
    return p


def build_strategy(p: Profile, range_minutes: int = 15) -> Strategy:
    stop = p.stop_pct / 100
    base: Strategy
    if p.strategy == "orb":
        base = OpeningRangeBreakout(range_minutes, p.rr, stop)
    elif p.strategy == "vwap_revert":
        base = VwapReversion(stop_pct=stop, min_rr=p.rr)
    elif p.strategy == "macross":
        base = MovingAverageCross(stop_pct=stop, rr=p.rr)
    elif p.strategy == "random":
        base = RandomEntry(seed=0, stop_pct=stop, rr=p.rr)
    else:
        raise SystemExit(f"unknown strategy {p.strategy!r}")
    if p.ml_filter.enabled:
        from kitequant.ml.meta import MetaFilterStrategy, MetaModel

        model = MetaModel.load(Path(p.ml_filter.model_path))
        print(f"ML filter ON: only signals with P(win) >= {p.ml_filter.min_confidence:.2f}")
        return MetaFilterStrategy(base, model, p.ml_filter.min_confidence)
    return base


def _strategy_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", help="profile YAML (default config/profile.yaml)")
    p.add_argument("--strategy", choices=["orb", "vwap_revert", "macross", "random"])
    p.add_argument("--symbol", help="instrument, e.g. NIFTY-FUT")
    p.add_argument("--tf", type=int, help="decision timeframe in minutes")
    p.add_argument("--rr", type=float, help="target as multiple of stop distance")
    p.add_argument("--stop-pct", type=float, help="stop width in percent of price (0.12)")
    p.add_argument("--range-minutes", type=int, default=15, help="ORB opening range length")
    p.add_argument("--slippage-bps", type=float)
    p.add_argument("--capital", type=float)
    p.add_argument("--ml-off", action="store_true", help="ignore the profile's ML filter")


def cmd_synth(a: argparse.Namespace) -> int:
    bars = generate_intraday(a.symbol, a.days, seed=a.seed, start_price=a.price)
    n = write_bars_csv(Path(a.out), bars)
    print(f"wrote {n} bars to {a.out}")
    return 0


def cmd_backtest(a: argparse.Namespace) -> int:
    rules, costs = load_market_rules(), CostModel()
    p = resolve_profile(a, strict=False)
    limits = research_limits(p) if a.research else p.risk_limits()
    if a.research:
        print("(research mode: drawdown/weekly/loss-streak stops off to measure the full sample)")
    if a.data:
        bars = read_bars_csv(Path(a.data), symbol=p.instrument)
    else:
        print(f"(no --data given: using {a.synthetic_days} days of SYNTHETIC data, no real edge)")
        bars = generate_intraday(p.instrument, a.synthetic_days, seed=a.seed)
    strat = build_strategy(p, a.range_minutes)
    log = Path(a.log) if a.log else None
    tf, slip = p.timeframe_min, p.slippage_bps
    res = run_backtest(bars, strat, rules, limits, costs, tf, slip, log)
    baselines = []
    if a.baselines > 0:
        print(f"running {a.baselines} random-entry baselines...", file=sys.stderr)
        baselines = random_baseline(
            bars, rules, limits, costs, a.baselines, p.stop_pct / 100, p.rr, tf, slip
        )
    print(format_report(res, baselines))
    if a.stress:
        stressed = run_backtest(
            bars, build_strategy(p, a.range_minutes), rules, limits, costs, tf, slip * 2
        )
        print(
            f"\nStress (2x slippage): net Rs {stressed.metrics.net_pnl:,.0f}, "
            f"expectancy Rs {stressed.metrics.expectancy:,.0f}/trade"
        )
    return 0


def cmd_costs(a: argparse.Namespace) -> int:
    rules, costs = load_market_rules(), CostModel()
    inst = rules.instrument(a.symbol)
    qty = a.qty or inst.lot_size
    d = date.fromisoformat(a.date) if a.date else now_ist().date()
    rt = costs.round_trip(inst, qty, a.price, a.price, d)
    print(f"{a.symbol} qty={qty} @ {a.price} on {d}")
    for k in ("brokerage", "stt", "exchange", "sebi", "stamp", "gst"):
        print(f"  {k:<10} Rs {getattr(rt, k):>10,.2f}")
    print(f"  {'TOTAL':<10} Rs {rt.total:>10,.2f}")
    be = rt.total / qty
    print(f"Break-even move: {be:.2f} per unit ({be / a.price:.4%}) before slippage")
    return 0


def cmd_login(a: argparse.Namespace) -> int:
    from kitequant.brokers.kite import interactive_login, login_url

    if a.url_only:
        print(login_url())
        return 0
    interactive_login(redirect=a.redirect)
    return 0


def cmd_fetch(a: argparse.Namespace) -> int:
    from kitequant.brokers.kite import client, fetch_history, resolve

    kite = client()
    inst = resolve(kite, a.symbol, index_proxy=a.index_proxy)
    end = now_ist().date()
    start = end - timedelta(days=a.days)
    print(f"fetching {inst.tradingsymbol} ({inst.token}) {a.interval} {start}..{end}")
    bars = fetch_history(kite, inst, start, end, a.interval)
    out = Path(a.out or f"data/{a.symbol}_{a.interval}_{start}_{end}.csv")
    write_bars_csv(out, bars)
    print(f"wrote {len(bars)} bars to {out}")
    if a.index_proxy:
        print("NOTE: index proxy has no volume and no futures basis; use for research only.")
    return 0


def cmd_paper(a: argparse.Namespace) -> int:
    from kitequant.paper import PaperSession, bars_to_ticks

    rules, costs = load_market_rules(), CostModel()
    p = resolve_profile(a, strict=True)
    limits = p.risk_limits()
    strat = build_strategy(p, a.range_minutes)
    print(
        f"Profile: {p.instrument} | {strat.strategy_id} | {p.timeframe_min}m | capital "
        f"Rs {p.capital:,.0f} | risk/trade {p.risk_per_trade_pct}% | daily stop "
        f"{p.daily_loss_pct}% | max {p.max_trades_per_day} trades/day"
    )
    brain_mode = a.brain or p.brain.mode
    runner = None
    if brain_mode != "off" and not a.replay:
        from kitequant.brain.live import market_extras, recent_bars
        from kitequant.brain.runner import BrainRunner
        from kitequant.brokers.kite import client as kite_client

        kc = kite_client()
        binst, hist = recent_bars(kc, p.instrument)
        runner = BrainRunner(
            _brain_from_profile(p),
            p.instrument,
            brain_mode,
            p.brain.every_min,
            hist,
            Path(a.run_dir) / f"brain-{now_ist():%Y%m%d}.jsonl",
            extras_fn=lambda: market_extras(kc, p.instrument, binst)[0],
        )
        print(
            f"AI brain: {brain_mode} mode, debate every {p.brain.every_min} min, "
            f"budget ${p.brain.daily_usd}/day"
        )
    elif brain_mode != "off":
        print("AI brain disabled in --replay (historical LLM runs are look-ahead contaminated)")
    session = PaperSession(
        strat,
        rules,
        limits,
        costs,
        Path(a.run_dir),
        tick_dir=None if a.replay else Path("data") / "ticks",
        decision_minutes=p.timeframe_min,
        slippage_bps=p.slippage_bps,
        brain=runner,
    )
    print("PAPER MODE: simulated fills only. No orders are sent to the broker.")
    if a.replay:
        bars = read_bars_csv(Path(a.replay), symbol=p.instrument)
        session.run(bars_to_ticks(bars))
    else:
        from kitequant.brokers.kite import KiteTickStream, client, market_is_open, resolve

        kite = client()
        inst = resolve(kite, p.instrument)
        live = rules.instrument(p.instrument)
        if inst.lot_size != live.lot_size:
            print(
                f"WARNING: Kite lot size {inst.lot_size} != config {live.lot_size}. "
                "Update config/market_rules.yaml before continuing."
            )
            return 2
        if not market_is_open():
            print("Market is closed (09:15-15:30 IST, Mon-Fri). Use --replay to test offline.")
        stream = KiteTickStream([inst])
        stream.start()
        until = at(now_ist().date(), rules.session.close) + timedelta(minutes=1)
        print(
            f"streaming {inst.tradingsymbol}; status -> {a.run_dir}/status.json; "
            f"Ctrl+C to stop; kill switch: kq kill"
        )
        try:
            session.run(stream, until=until)
        except KeyboardInterrupt:
            print("stopped by user")
        finally:
            stream.stop()
    print(session.summary())
    return 0


def cmd_winrate(a: argparse.Namespace) -> int:
    from kitequant.ml.winrate import collect, fit_final, format_table, threshold_table, walk_forward

    rules, costs = load_market_rules(), CostModel()
    a.ml_off = True
    p = resolve_profile(a, strict=False)
    bars = read_bars_csv(Path(a.data), symbol=p.instrument)
    limits = research_limits(p)
    primary = build_strategy(p, a.range_minutes)
    print(f"collecting trades for {primary.strategy_id} on {a.data} ...", file=sys.stderr)
    samples = collect(bars, primary, rules, limits, costs, p.timeframe_min, p.slippage_bps)
    print(
        f"{len(samples)} trades with features ({sum(s.y for s in samples)} winners after charges)"
    )
    oos, probs = walk_forward(samples, a.min_train)
    if not oos:
        print("not enough trades for walk-forward (need more data)")
        return 1
    rows = threshold_table(oos, probs)
    print(format_table(rows, len({s.month for s in oos})))
    if a.save:
        out = Path(a.save)
        fit_final(
            samples,
            out,
            {
                "strategy": primary.strategy_id,
                "data": a.data,
                "oos_table": [r.__dict__ for r in rows],
            },
        )
        print(f"final model saved to {out} (enable it in profile.yaml -> ml_filter)")
    return 0


def _brain_from_profile(p: Profile) -> Any:
    from kitequant.brain.agents import Brain, Budget

    return Brain(budget=Budget(p.brain.daily_usd))


def cmd_brain(a: argparse.Namespace) -> int:
    """Run one AI debate now (live via Kite, or on a historical CSV) and print the plan."""
    from kitequant.brain.agents import format_debate
    from kitequant.brain.context import build_context

    a.ml_off = True
    p = resolve_profile(a, strict=False)
    extras: dict[str, str] = {}
    if a.data:
        bars = read_bars_csv(Path(a.data), symbol=p.instrument)
        as_of = datetime.fromisoformat(a.as_of).replace(tzinfo=IST) if a.as_of else bars[-1].end
        print(
            "NOTE: historical run. The model may already know what happened after this date "
            "(look-ahead contamination). Use it to inspect reasoning, never as evidence."
        )
    else:
        from kitequant.brain.live import market_extras, recent_bars
        from kitequant.brokers.kite import client

        kite = client()
        inst, bars = recent_bars(kite, p.instrument)
        extras, _ = market_extras(kite, p.instrument, inst)
        as_of = now_ist()
    ctx = build_context(bars, as_of, p.instrument, extras)
    if a.dry_run:
        print(ctx.text)
        print("\n(dry run: no API call. One debate = 7 Claude calls.)")
        return 0
    res = _brain_from_profile(p).debate(ctx)
    print(format_debate(res))
    out = Path("runs") / "brain" / f"debate-{now_ist():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "as_of": as_of.isoformat(),
        "context": ctx.text,
        "plan": res.plan.model_dump(),
        "error": res.error,
        "cost_usd": res.usage.cost_usd,
    }
    out.write_text(json.dumps(payload, indent=2, default=str), "utf-8")
    print(f"saved {out}")
    return 0 if res.error is None else 1


def _fmt_quote(q: Any) -> str:
    if q is None:
        return f"{'':>8} {'':>10} {'':>6}"
    iv = f"{q.iv:.0%}" if q.iv else "-"
    return f"{q.ltp:>8.1f} {q.oi:>10,.0f} {iv:>6}"


def cmd_chain(a: argparse.Namespace) -> int:
    from kitequant.brokers.kite import client
    from kitequant.options.chain import fetch_chain, record

    s = fetch_chain(client(), a.underlying, a.strikes)
    print(s.text())
    print(
        f"{'strike':>8} {'CE ltp':>8} {'CE OI':>10} {'CE IV':>6} | "
        f"{'PE ltp':>8} {'PE OI':>10} {'PE IV':>6}"
    )
    by = {(q.strike, q.call): q for q in s.quotes}
    for k in sorted({q.strike for q in s.quotes}):
        mark = " <ATM" if k == s.atm_strike else ""
        print(
            f"{k:>8,.0f} {_fmt_quote(by.get((k, True)))} | {_fmt_quote(by.get((k, False)))}{mark}"
        )
    if a.record:
        print(f"recorded to {record(s)}")
    return 0


def cmd_option_idea(a: argparse.Namespace) -> int:
    from kitequant.options.payoff import analyse, build, format_analysis

    rules = load_market_rules()
    if a.live:
        from kitequant.brokers.kite import client
        from kitequant.options.chain import fetch_chain, years_to_expiry

        s = fetch_chain(client(), a.underlying, 10)
        fwd, vol = s.spot_or_fwd, (s.atm_iv or 0.12)
        t = years_to_expiry(s.expiry, now_ist())
        print(f"live: {s.text()}")
    else:
        fwd, vol, t = a.fwd, a.iv, a.days / 365
    lot = rules.instrument(f"{a.underlying}-FUT").lot_size
    step = 50.0 if a.underlying == "NIFTY" else 100.0
    st = build(a.structure, fwd, a.width, step=step, otm=a.otm)
    capital = a.capital or load_risk_limits().capital
    print(format_analysis(analyse(st, fwd, t, vol), lot, capital))
    return 0


def cmd_bench(_: argparse.Namespace) -> int:
    from kitequant.bench import format_stats, run

    print(format_stats(run()))
    return 0


def cmd_daily(a: argparse.Namespace) -> int:
    from kitequant.daily_research import format_rows, run

    daily = read_bars_csv(Path(a.data), symbol="NIFTY-FUT", minutes=375)
    vix = read_bars_csv(Path(a.vix), symbol="INDIA-VIX", minutes=375) if a.vix else None
    print(
        f"running daily research on {len(daily)} days ({a.random} random baselines)...",
        file=sys.stderr,
    )
    rows, regimes = run(daily, vix, load_market_rules(), load_risk_limits(), a.capital, a.random)
    print(format_rows(rows, a.capital))
    print(f"regime days: {regimes}")
    return 0


def cmd_regime(a: argparse.Namespace) -> int:
    from kitequant.brokers.kite import client, fetch_history, resolve
    from kitequant.core.types import Bar
    from kitequant.regime import classify

    kite = client()
    end = now_ist().date()
    start = end - timedelta(days=500)
    daily = fetch_history(kite, resolve(kite, "NIFTY-FUT", index_proxy=True), start, end, "day")
    vix = fetch_history(kite, resolve(kite, "INDIA-VIX", index_proxy=True), start, end, "day")
    last = daily[-1]
    nxt = Bar(
        last.symbol,
        last.ts + timedelta(days=1),
        last.minutes,
        last.close,
        last.close,
        last.close,
        last.close,
    )  # placeholder: next session's regime uses data to today
    rows = classify([*daily, nxt], vix)
    print(f"{'day':<12} {'regime':<11} {'trend eff.':>10} {'VIX pct':>8} {'>MA50':>6}")
    for r in list(rows.values())[-a.days :]:
        label = "NEXT" if r.day == nxt.ts.date() else str(r.day)
        print(
            f"{label:<12} {r.regime.value:<11} {r.efficiency:>10.2f} {r.vol_pct:>8.0%} "
            f"{'yes' if r.above_ma50 else 'no':>6}"
        )
    return 0


def cmd_condor(a: argparse.Namespace) -> int:
    """Plan this week's VRP iron condor on the LIVE chain; optionally paper-record / settle."""
    from kitequant.brokers.kite import client, fetch_history, resolve
    from kitequant.options.chain import fetch_chain
    from kitequant.options.condor import (
        format_plan,
        ledger_add,
        ledger_read,
        ledger_settle,
        plan_condor,
        realised_vol,
    )

    kite = client()
    now = now_ist()
    idx = resolve(kite, "NIFTY-FUT", index_proxy=True)
    daily = fetch_history(kite, idx, now.date() - timedelta(days=60), now.date(), "day")
    if a.settle:
        closes = {str(b.ts.date()): b.close for b in daily}
        rows = ledger_settle(closes)
        done = [r for r in rows if r["status"] == "SETTLED"]
        wins = sum(1 for r in done if float(r["net_rs"]) > 0)
        total = sum(float(r["net_rs"]) for r in done)
        print(
            f"paper condors: {len(rows)} total, {len(done)} settled, {wins} wins, "
            f"net Rs {total:,.0f}; open: {len(rows) - len(done)}"
        )
        for r in rows[-10:]:
            print(
                f"  {r['expiry']} {r['status']:<8} credit {float(r['credit_pts']):.1f} pts"
                + (f" -> net Rs {float(r['net_rs']):,.0f}" if r["status"] == "SETTLED" else "")
            )
        return 0
    vix_q = kite.quote(["NSE:INDIA VIX"])["NSE:INDIA VIX"]["last_price"] / 100
    rv = realised_vol([b.close for b in daily])
    chain = fetch_chain(kite, "NIFTY", strikes_each_side=18)
    p = resolve_profile(a, strict=False)
    budget = p.capital * p.risk_per_trade_pct / 100 * a.risk_mult
    lot = load_market_rules().instrument("NIFTY-FUT").lot_size
    plan = plan_condor(chain, vix_q, rv, now, lot, budget)
    print(format_plan(plan))
    print(
        f"  risk budget: Rs {budget:,.0f} ({p.risk_per_trade_pct}% of Rs {p.capital:,.0f}"
        f" x {a.risk_mult})"
    )
    in_window = now.weekday() < 5 and time(14, 30) <= now.time() <= time(15, 25)
    if not in_window:
        print(
            "  NOTE: plan only. Entries are taken on a trading day between 14:30 and 15:25 "
            "(re-run then for live prices)."
        )
    if a.paper:
        if not in_window:
            print("not recorded (outside the entry window)")
        elif plan.decision != "TRADE":
            print("not recorded (decision is SKIP)")
        elif any(
            str(r["expiry"]) == str(plan.expiry) and r["status"] == "OPEN" for r in ledger_read()
        ):
            print("already have an open paper condor for this expiry")
        else:
            ledger_add(plan, now)
            print(
                "PAPER condor recorded at live prices -> runs/condor/ledger.jsonl "
                "(settle after expiry with: kq condor --settle)"
            )
    return 0


def cmd_options_research(a: argparse.Namespace) -> int:
    import math as _m

    from kitequant.daily_research import todays_costs
    from kitequant.options.sim import condor_backtest, condor_stats, scalp_grid

    costs = todays_costs()
    vix_bars = read_bars_csv(Path(a.vix), symbol="INDIA-VIX", minutes=375)
    vix = {b.ts.date(): b.close for b in vix_bars}
    if not a.skip_scalp:
        bars = read_bars_csv(Path(a.minute), symbol="NIFTY-FUT")
        print("1) OPTION-BUYING SCALPS (ATM, random 15-min entries, momentum direction)")
        print(f"{'target':>7} {'stop':>6} {'trades':>7} {'win%':>6} {'Rs/trade':>9}")
        for row in scalp_grid(bars, vix, costs):
            print(
                f"{row.tp_pct:>7.0%} {row.sl_pct:>6.0%} {row.trades:>7} {row.win_rate:>6.1%} "
                f"{row.expectancy:>9,.0f}"
            )
    daily = read_bars_csv(Path(a.daily), symbol="NIFTY-FUT", minutes=375)
    closes = [b.close for b in daily]
    days = [b.ts.date() for b in daily]
    rich: set[date] = set()
    for i in range(21, len(daily)):
        r = [_m.log(closes[j] / closes[j - 1]) for j in range(i - 19, i + 1)]
        m = sum(r) / len(r)
        rv = _m.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * _m.sqrt(252)
        if days[i] in vix and rv > 0 and vix[days[i]] / 100 / rv > 1.2:
            rich.add(days[i])
    print("\n2) WEEKLY IRON CONDORS (defined risk, 300-pt wings, 10 years)")
    print(f"{'variant':<34} {'n':>4} {'win%':>6} {'Rs/trade':>9} {'total':>10} {'maxDD':>8}")
    half = days[len(days) // 2]
    for lab, kw in [
        ("1.0 SD, hold, all weeks", {"short_sd": 1.0, "stop_mult": 99}),
        ("1.5 SD, hold, all weeks", {"short_sd": 1.5, "stop_mult": 99}),
        (
            "1.0 SD, hold, VIX/RV>1.2 (VRP)",
            {"short_sd": 1.0, "stop_mult": 99, "allowed_days": rich},
        ),
    ]:
        t = condor_backtest(daily, vix_bars, costs, **kw)  # type: ignore[arg-type]
        for part, keep in (
            ("", lambda d: True),
            (" 1st half", lambda d: d < half),
            (" 2nd half", lambda d: d >= half),
        ):
            s = condor_stats(lab, [x for x in t if keep(x.entry_day)])
            print(
                f"{lab + part:<34} {s.trades:>4} {s.win_rate:>6.1%} {s.expectancy:>9,.0f} "
                f"{s.total:>10,.0f} {s.max_dd:>8,.0f}"
            )
    return 0


def cmd_fast(a: argparse.Namespace) -> int:
    from kitequant.daily_research import todays_costs
    from kitequant.fastopt import FastConfig, run_live

    cfg = FastConfig(
        capital=a.capital,
        risk_pct=a.risk,
        tp=a.tp,
        sl=a.sl,
        max_trades=a.max_trades,
        max_hold_min=a.hold,
    )
    print(
        "PAPER MODE ONLY - no orders are sent. Research expectation (2y model study): "
        "~61% win rate but about -Rs 116 per trade after charges+spread (docs/13)."
    )
    t = run_live(cfg, todays_costs())
    wins = sum(1 for x in t.trades if x.net > 0)
    print(
        f"DAY RESULT: {len(t.trades)} trades, {wins} wins, net Rs {t.day_net:,.0f}, "
        f"equity Rs {cfg.capital + t.day_net:,.0f}"
    )
    return 0


def cmd_smart(a: argparse.Namespace) -> int:
    from kitequant.daily_research import todays_costs
    from kitequant.fastopt import run_live
    from kitequant.smartopt import SmartConfig

    cfg = SmartConfig(
        capital=a.capital,
        risk_pct=a.risk,
        max_trades=a.max_trades,
        max_hold_min=a.hold,
        daily_loss_pct=a.daily_loss,
        threshold=a.threshold,
        rr=a.rr,
        rearm_day_lock=a.rearm_day_lock,
    )
    print(
        "PAPER MODE ONLY - no orders are sent. SMART multi-factor trader (docs/14): "
        "untested strategy; judged against `kq fast` running alongside."
    )
    t = run_live(cfg, todays_costs(), smart=True)
    wins = sum(1 for x in t.trades if x.net > 0)
    print(
        f"DAY RESULT (smart): {len(t.trades)} trades, {wins} wins, net Rs {t.day_net:,.0f}, "
        f"equity Rs {cfg.capital + t.day_net:,.0f}"
    )
    return 0


def cmd_record(a: argparse.Namespace) -> int:
    from kitequant.recorder import record

    record()
    return 0


def cmd_lab(a: argparse.Namespace) -> int:
    from kitequant.daily_research import todays_costs
    from kitequant.lab import run_lab_live, summary_table

    print("PAPER MODE ONLY - brain lab: several personas trade the same live feed.")
    ts = run_lab_live(todays_costs(), a.personas or None)
    print(summary_table(ts))
    return 0


def cmd_lab_replay(a: argparse.Namespace) -> int:
    from datetime import date as _date
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    from kitequant.brokers.kite import client
    from kitequant.daily_research import todays_costs
    from kitequant.lab import PERSONAS, fetch_day, replay, summary_table

    kite = client()
    if a.last:
        end = _date.fromisoformat(a.day) if a.day else _dt.now().date()
        rows = kite.historical_data(256265, end - _td(days=a.last * 2 + 10), end, "day")
        days = [r["date"].date() for r in rows][-a.last :]
    else:
        days = [_date.fromisoformat(a.day)]
    names = a.personas or list(PERSONAS)
    total: dict[str, list[float]] = {n: [] for n in names}
    for day in days:
        try:
            data = fetch_day(kite, day)
        except Exception as exc:
            print(f"{day}: skipped ({exc})")
            continue
        print(
            f"\n=== {day}: {len(data['index'])} NIFTY minutes, {len(data['options'])} options, "
            f"expiry {data['expiry']}{' (0DTE)' if data['expiry'] == day else ''}"
        )
        res = [replay(data, PERSONAS[n], todays_costs()) for n in names]
        print(summary_table(res))
        for t in res:
            total[t.cfg.name].append(t.day_net)
    if len(days) > 1:
        print(f"\n=== TOTAL over {len(days)} days")
        print(
            f"{'persona':<12}{'days':>5}{'green':>6}{'net Rs':>10}{'avg/day':>9}{'worst day':>10}"
        )
        for n, v in sorted(total.items(), key=lambda kv: -sum(kv[1])):
            if v:
                print(
                    f"{n:<12}{len(v):>5}{sum(1 for x in v if x > 0):>6}{sum(v):>10,.0f}"
                    f"{sum(v) / len(v):>9,.0f}{min(v):>10,.0f}"
                )
    print("details: runs/lab-replay/<day>/<persona>/events.log")
    return 0


def cmd_lab_synth(a: argparse.Namespace) -> int:
    from datetime import date as _date

    from kitequant.daily_research import todays_costs
    from kitequant.lab import PERSONAS
    from kitequant.labsynth import report, run_synth

    names = a.personas or list(PERSONAS)
    if any(PERSONAS[n].score_mode == "ml" for n in names):
        from kitequant.labsynth import load_ml_scores

        print(f"loaded {load_ml_scores():,} out-of-sample ml scores")
    print(f"MODEL-PRICED option replay {a.start}..{a.end}, personas {names} (ranking tool)")
    rows = run_synth(
        {n: PERSONAS[n] for n in names},
        todays_costs(),
        _date.fromisoformat(a.start),
        _date.fromisoformat(a.end),
    )
    print(report(rows))
    print("per-day results: runs/lab-synth/results.csv")
    return 0


def cmd_ml_train(a: argparse.Namespace) -> int:
    from datetime import date as _date

    from kitequant.ml.alpha import evaluate, walk_forward

    oos, imp = walk_forward(_date.fromisoformat(a.start), a.horizon, a.k, a.tag, a.version)
    print(evaluate(oos))
    print("top features:\n" + imp.head(15).to_string())
    return 0


def cmd_pro_signal(a: argparse.Namespace) -> int:
    """Evening check of the Pro-positioning swing signal (NSE participant OI; docs/19)."""
    from datetime import date, timedelta

    from kitequant.datalake import nse_archives
    from kitequant.options.proswing import load_positions, signal

    if not a.no_fetch:
        nse_archives(start=date.today() - timedelta(days=10))
    s = signal(load_positions())
    print(f"{s.day}: Pro net-futures z {s.pro_z:+.2f} | FII net-options z {s.fii_opt_z:+.2f}")
    if s.action == "NONE":
        print(f"NO TRADE ({s.reason})")
    else:
        print(f"{s.action} at the next trading day's 09:20 ({s.reason}).")
        lots = 2 if abs(s.pro_z) >= 1.65 else 1  # very strong: +1,767/trade vs +1,315 (docs/20)
        print(f"  Option: ~10 trading days to expiry, premium ~Rs 60, {lots} lot(s)"
              f"{' (VERY STRONG signal)' if lots == 2 else ''}. Hold 5 days, no stop. PAPER.")
    return 0


def cmd_sell_weekly(a: argparse.Namespace) -> int:
    """Plan / paper-record / settle the weekly trend credit spread on the LIVE chain."""
    from kitequant.brokers.kite import client, fetch_history, resolve
    from kitequant.options.chain import fetch_chain
    from kitequant.options.condor import ledger_add, ledger_settle, realised_vol
    from kitequant.options.weekly import LEDGER, format_plan, plan_trend_spread

    kite = client()
    now = now_ist()
    idx = resolve(kite, "NIFTY-FUT", index_proxy=True)
    daily = fetch_history(kite, idx, now.date() - timedelta(days=60), now.date(), "day")
    if a.settle:
        rows = ledger_settle({str(b.ts.date()): b.close for b in daily}, LEDGER, 100.0)
        done = [r for r in rows if r["status"] == "SETTLED"]
        total = sum(float(r["net_rs"]) for r in done)
        wins = sum(1 for r in done if float(r["net_rs"]) > 0)
        print(
            f"paper weekly spreads: {len(rows)} total, {len(done)} settled, {wins} wins, "
            f"net Rs {total:,.0f}"
        )
        return 0
    closes = [b.close for b in daily]
    spot = float(kite.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"])
    vix = kite.quote(["NSE:INDIA VIX"])["NSE:INDIA VIX"]["last_price"] / 100
    chain = fetch_chain(kite, "NIFTY", strikes_each_side=25, fwd=spot)
    lot = load_market_rules().instrument("NIFTY-FUT").lot_size
    plan = plan_trend_spread(chain, spot, vix, realised_vol(closes), closes[-21:], now, lot)
    print("PAPER ONLY. " + format_plan(plan))
    if a.paper and plan.decision == "TRADE":
        ledger_add(plan, now, LEDGER)
        print(f"recorded in {LEDGER}")
    return 0


def cmd_download(a: argparse.Namespace) -> int:
    from kitequant import datalake as dl

    jobs = {
        "kite": [dl.kite_minute, dl.kite_futures_continuous, dl.kite_options, dl.kite_daily_all],
        "kite-minute": [dl.kite_minute],
        "kite-fut": [dl.kite_futures_continuous],
        "kite-options": [dl.kite_options],
        "kite-daily": [dl.kite_daily_all],
        "nse": [dl.nse_archives],
        "bse": [dl.bse_archives],
        "global": [dl.global_markets],
    }
    for fn in jobs[a.what]:
        fn()
    print(dl.lake_report())
    return 0


def cmd_doctor(a: argparse.Namespace) -> int:
    """Pre-flight check of the whole Kite pipeline. Read-only: places no orders."""
    from kitequant.brokers import kite as k

    rules = load_market_rules()
    ok = True

    def report(good: bool, msg: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"[{'OK ' if good else 'FAIL'}] {msg}")

    try:
        k.credentials()
        report(True, "API key/secret found (.env)")
    except k.KiteUnavailable as exc:
        report(False, str(exc))
        return 1
    try:
        kite = k.client()
        report(True, "today's access token is fresh")
    except k.KiteUnavailable as exc:
        report(False, f"{exc}")
        return 1
    try:
        prof = kite.profile()
        uid = str(prof.get("user_id", "?"))
        report(True, f"profile call works (user ...{uid[-3:]})")
    except Exception as exc:
        report(False, f"profile call failed: {exc}  -> run: kq login")
        return 1
    for sym in a.symbols:
        try:
            inst = k.resolve(kite, sym)
            cfg = rules.instrument(sym)
            report(
                True, f"{sym} -> {inst.tradingsymbol} (token {inst.token}, expiry {inst.expiry})"
            )
            report(
                inst.lot_size == cfg.lot_size,
                f"{sym} lot size: kite {inst.lot_size} vs config {cfg.lot_size}",
            )
            report(
                abs(inst.tick_size - cfg.tick_size) < 1e-9,
                f"{sym} tick size: kite {inst.tick_size} vs config {cfg.tick_size}",
            )
            end = now_ist().date()
            bars = k.fetch_history(kite, inst, end - timedelta(days=5), end, "minute")
            report(len(bars) > 0, f"{sym} historical 1m bars (last 5 days): {len(bars)}")
            if bars:
                print(f"       last bar {bars[-1].ts:%Y-%m-%d %H:%M}  close {bars[-1].close}")
        except Exception as exc:
            report(False, f"{sym}: {exc}")
    report(kill_reason() is None, f"kill switch {'clear' if kill_reason() is None else 'SET'}")
    print(f"market open now: {k.market_is_open()}")
    print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED - fix before paper trading")
    return 0 if ok else 1


def cmd_stream(a: argparse.Namespace) -> int:
    if not a.paper:
        print("kq stream runs PAPER only: pass --paper (no orders are ever sent).")
        return 2
    from kitequant.stream.live import run_child, run_supervised

    if a.child:
        return run_child()
    print("PAPER MODE ONLY - streaming brain on its own websocket (runs/stream/status.json).")
    return run_supervised()


def cmd_stream_replay(a: argparse.Namespace) -> int:
    from datetime import date as _date

    from kitequant.daily_research import todays_costs
    from kitequant.stream.replay import (
        OUT,
        MinutePrior,
        matched_random,
        replay_day,
        replay_minutes,
    )

    costs = todays_costs()
    keys = ("trades", "win_rate", "net", "per_trade", "max_dd", "hash")

    def show(tag: str, m: dict[str, Any]) -> None:
        print(f"{tag}: " + ", ".join(f"{k} {m.get(k)}" for k in keys))
        for y, r in sorted(m.get("per_year", {}).items()):
            print(f"   {y}: {r}")

    if a.day:
        d = _date.fromisoformat(a.day)
        if a.policy == "brain":
            show("brain", replay_day(d, costs, seed=a.seed, label=a.label))
            return 0
        bf = OUT / f"{d}-brain" / "metrics.json"
        brain = json.loads(bf.read_text()) if bf.exists() else replay_day(d, costs, seed=a.seed)
        res = (replay_day(d, costs, policy="random", random_p=a.random_p, seed=a.seed,
                          label=a.label) if a.random_p else
               matched_random(brain, lambda p: replay_day(d, costs, policy="random", random_p=p,
                                                          seed=a.seed, label=a.label)))
        show("brain ", brain)
        show("random", res)
        return 0
    if not (a.minute_from and a.minute_to):
        print("give --day D or --minute-from A --minute-to B")
        return 2
    s, e = _date.fromisoformat(a.minute_from), _date.fromisoformat(a.minute_to)
    print(f"MODEL-PRICED minute replay {s}..{e} (Black-76, IV 0.85 x VIX, 0.5-pt spread)")
    prior = MinutePrior(s - timedelta(days=30), e, oos=not a.in_sample_prior)
    tag = f"minute-{s}-{e}"
    brain_lab = a.label or f"{tag}-brain"
    if a.policy == "brain":
        show("brain", replay_minutes(s, e, costs, seed=a.seed, label=brain_lab, prior=prior))
        return 0
    bf = OUT / f"{tag}-brain" / "metrics.json"
    brain = (json.loads(bf.read_text()) if bf.exists() else
             replay_minutes(s, e, costs, seed=a.seed, label=f"{tag}-brain", prior=prior))
    lab = a.label or f"{tag}-random"
    res = (replay_minutes(s, e, costs, policy="random", random_p=a.random_p, seed=a.seed,
                          label=lab, prior=prior) if a.random_p else
           matched_random(brain, lambda p: replay_minutes(s, e, costs, policy="random",
                                                          random_p=p, seed=a.seed, label=lab,
                                                          prior=prior)))
    show("brain ", brain)
    show("random", res)
    return 0


def cmd_ticks_derive(a: argparse.Namespace) -> int:
    from datetime import date as _date

    from kitequant.stream.derive import OUT, derive_day

    days = a.days or sorted(p.name for p in Path("data/raw").glob("20*") if p.is_dir())
    for d in days:
        r = derive_day(_date.fromisoformat(d))
        print(f"{d}: {r} -> {OUT / d}", flush=True)
    return 0


def cmd_stream_bench(a: argparse.Namespace) -> int:
    from datetime import date as _date

    from kitequant.daily_research import todays_costs
    from kitequant.stream.bench import run_bench
    from kitequant.stream.replay import replay_day

    d = _date.fromisoformat(a.day)
    core = run_bench(d, max_seconds=a.seconds or None)
    print(f"CORE (book + features) {d}: " + json.dumps({k: round(v, 3) for k, v in core.items()}))
    r = replay_day(d, todays_costs(), label=f"bench-{d}", save_out=True)
    print(f"FULL ENGINE per second (book..policy..risk..fills, async prior excluded): "
          f"{json.dumps(r['latency_ms'])}  (gate: p99 <= 10 ms)")
    return 0


def cmd_kill(a: argparse.Namespace) -> int:
    set_kill(a.reason)
    print(f"KILL SWITCH SET ({DEFAULT_KILL_FILE}). Engine will flatten and stop new entries.")
    return 0


def cmd_unkill(a: argparse.Namespace) -> int:
    reason = kill_reason()
    if reason is None:
        print("kill switch is not set")
        return 0
    print(f"Kill switch reason: {reason}")
    if not a.yes and input("Type RE-ARM to allow trading again: ").strip() != "RE-ARM":
        print("not re-armed")
        return 1
    clear_kill()
    print("kill switch cleared")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="kq", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("synth", help="generate synthetic 1m data")
    s.add_argument("--symbol", default="NIFTY-FUT")
    s.add_argument("--days", type=int, default=120)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--price", type=float, default=26000.0)
    s.add_argument("--out", default="data/synthetic_nifty_1m.csv")
    s.set_defaults(fn=cmd_synth)

    b = sub.add_parser("backtest", help="backtest a strategy with baselines")
    _strategy_args(b)
    b.add_argument("--data", help="CSV of bars (ts,open,high,low,close[,volume])")
    b.add_argument("--synthetic-days", type=int, default=120)
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--baselines", type=int, default=100, help="random-entry runs (0 = skip)")
    b.add_argument("--stress", action="store_true", help="also run with 2x slippage")
    b.add_argument(
        "--research",
        action="store_true",
        help="evaluate the full sample (no drawdown retirement / weekly stop)",
    )
    b.add_argument("--log", help="write JSONL event log here")
    b.set_defaults(fn=cmd_backtest)

    c = sub.add_parser("costs", help="round-trip cost calculator")
    c.add_argument("--symbol", default="NIFTY-FUT")
    c.add_argument("--price", type=float, required=True)
    c.add_argument("--qty", type=int, default=0)
    c.add_argument("--date", help="YYYY-MM-DD (default today)")
    c.set_defaults(fn=cmd_costs)

    lg = sub.add_parser("login", help="manual daily Kite login")
    lg.add_argument("--redirect", help="the redirect URL after logging in (non-interactive)")
    lg.add_argument("--url-only", action="store_true", help="only print the login URL")
    lg.set_defaults(fn=cmd_login)

    f = sub.add_parser("fetch", help="download Kite historical bars")
    f.add_argument("--symbol", default="NIFTY-FUT")
    f.add_argument("--days", type=int, default=60)
    f.add_argument("--interval", default="minute")
    f.add_argument(
        "--index-proxy",
        action="store_true",
        help="use the underlying index (longer history) instead of the future",
    )
    f.add_argument("--out")
    f.set_defaults(fn=cmd_fetch)

    pp = sub.add_parser("paper", help="paper trading (no real orders)")
    _strategy_args(pp)
    pp.add_argument("--brain", choices=["off", "shadow", "apply"], help="override profile")
    pp.add_argument("--replay", help="replay a bar CSV as ticks instead of live Kite data")
    pp.add_argument("--run-dir", default="runs/paper")
    pp.set_defaults(fn=cmd_paper)

    wr = sub.add_parser("winrate", help="walk-forward win-rate study with the ML filter")
    _strategy_args(wr)
    wr.add_argument("--data", required=True)
    wr.add_argument("--min-train", type=int, default=120, help="min trades before first test")
    wr.add_argument("--save", help="save the final model here, e.g. models/meta_orb.txt")
    wr.set_defaults(fn=cmd_winrate)

    br = sub.add_parser("brain", help="run one AI multi-agent debate and print the plan")
    _strategy_args(br)
    br.add_argument("--data", help="historical CSV instead of live Kite data")
    br.add_argument("--as-of", help="YYYY-MM-DD HH:MM within --data")
    br.add_argument("--dry-run", action="store_true", help="show the context, no API call")
    br.set_defaults(fn=cmd_brain)

    ch = sub.add_parser("chain", help="live option chain: OI, IV, PCR, max pain")
    ch.add_argument("--underlying", default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    ch.add_argument("--strikes", type=int, default=10, help="strikes each side of ATM")
    ch.add_argument("--record", action="store_true", help="append to data/options/")
    ch.set_defaults(fn=cmd_chain)

    oi = sub.add_parser("option-idea", help="payoff and probability of a defined-risk bet")
    oi.add_argument(
        "--structure",
        default="long_call",
        choices=["long_call", "long_put", "bull_call_spread", "bear_put_spread"],
    )
    oi.add_argument("--underlying", default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    oi.add_argument("--otm", type=float, default=0.0, help="points out of the money")
    oi.add_argument("--width", type=float, default=200.0, help="spread width in points")
    oi.add_argument("--live", action="store_true", help="use the live chain")
    oi.add_argument("--fwd", type=float, default=25750.0)
    oi.add_argument("--iv", type=float, default=0.12)
    oi.add_argument("--days", type=float, default=3.0)
    oi.add_argument("--capital", type=float)
    oi.set_defaults(fn=cmd_option_idea)

    sub.add_parser("bench", help="measure pipeline speed per stage").set_defaults(fn=cmd_bench)

    dy = sub.add_parser("daily", help="10-year daily/positional trend research")
    dy.add_argument("--data", default="data/nifty_index_daily_10y.csv")
    dy.add_argument("--vix", default="data/india_vix_daily_10y.csv")
    dy.add_argument("--random", type=int, default=200)
    dy.add_argument("--capital", type=float, default=30_00_000.0)
    dy.set_defaults(fn=cmd_daily)

    rg = sub.add_parser("regime", help="market regime (trend/range/high-vol) from live data")
    rg.add_argument("--days", type=int, default=10)
    rg.set_defaults(fn=cmd_regime)

    cd_ = sub.add_parser("condor", help="plan this week's VRP iron condor on the live chain")
    _strategy_args(cd_)
    cd_.add_argument("--paper", action="store_true", help="record it in the paper ledger")
    cd_.add_argument("--settle", action="store_true", help="settle expired paper condors")
    cd_.add_argument(
        "--risk-mult",
        type=float,
        default=8.0,
        help="condor risk budget = risk_per_trade x this (max loss is fixed)",
    )
    cd_.set_defaults(fn=cmd_condor)

    orr = sub.add_parser("options-research", help="option scalping vs iron condor studies")
    orr.add_argument("--minute", default="data/nifty_index_1m_2y.csv")
    orr.add_argument("--daily", default="data/nifty_index_daily_10y.csv")
    orr.add_argument("--vix", default="data/india_vix_daily_10y.csv")
    orr.add_argument("--skip-scalp", action="store_true")
    orr.set_defaults(fn=cmd_options_research)

    fs = sub.add_parser("fast", help="PAPER fast NIFTY option buying for a small account")
    fs.add_argument("--capital", type=float, default=10_000.0)
    fs.add_argument("--risk", type=float, default=0.10, help="max loss per trade, fraction")
    fs.add_argument("--tp", type=float, default=0.05, help="premium target, fraction")
    fs.add_argument("--sl", type=float, default=0.10, help="premium stop, fraction")
    fs.add_argument("--max-trades", type=int, default=3)
    fs.add_argument("--hold", type=int, default=20, help="max minutes per trade")
    fs.set_defaults(fn=cmd_fast)
    sm = sub.add_parser("smart", help="PAPER multi-factor 0DTE option trader (adaptive weights)")
    sm.add_argument("--capital", type=float, default=10_000.0)
    sm.add_argument("--risk", type=float, default=0.25, help="max loss per trade, fraction")
    sm.add_argument("--max-trades", type=int, default=999, help="paper: unlimited by default")
    sm.add_argument("--hold", type=int, default=30, help="max minutes per trade")
    sm.add_argument("--daily-loss", type=float, default=0.35, help="stop for the day, fraction")
    sm.add_argument("--threshold", type=float, default=0.55, help="min |score| to enter")
    sm.add_argument("--rr", type=float, default=2.0, help="target as a multiple of risk")
    sm.add_argument(
        "--rearm-day-lock",
        action="store_true",
        help="on restart, measure the day profit peak from the current P&L",
    )
    sm.set_defaults(fn=cmd_smart)
    rc = sub.add_parser(
        "record", help="record the full market feed (50 stocks, futures, options, depth)"
    )
    rc.set_defaults(fn=cmd_record)
    dlp = sub.add_parser("download", help="bulk historical data lake (resumable)")
    dlp.add_argument(
        "what",
        choices=[
            "kite", "kite-minute", "kite-fut", "kite-options", "kite-daily", "nse", "bse", "global"
        ],
    )
    dlp.set_defaults(fn=cmd_download)
    lb = sub.add_parser("lab", help="PAPER brain lab: several personas on one live feed")
    lb.add_argument("--personas", nargs="*", help="subset, e.g. balanced deep")
    lb.set_defaults(fn=cmd_lab)
    lr = sub.add_parser("lab-replay", help="replay brain personas over a past day (Kite minutes)")
    lr.add_argument("day", nargs="?", default="", help="YYYY-MM-DD (end day with --last)")
    lr.add_argument("--last", type=int, default=0, help="replay the last N trading days")
    lr.add_argument("--personas", nargs="*")
    lr.set_defaults(fn=cmd_lab_replay)
    ls_ = sub.add_parser("lab-synth", help="many-day persona ranking with model-priced options")
    ls_.add_argument("--start", default="2025-01-01")
    ls_.add_argument("--end", default="2026-11-20")
    ls_.add_argument("--personas", nargs="*")
    ls_.set_defaults(fn=cmd_lab_synth)
    sw = sub.add_parser(
        "sell-weekly", help="PAPER weekly trend credit spread (real-premium tested)"
    )
    sw.add_argument("--paper", action="store_true", help="record a TRADE in the paper ledger")
    sw.add_argument("--settle", action="store_true", help="settle expired paper spreads")
    sw.set_defaults(fn=cmd_sell_weekly)
    ps = sub.add_parser("pro-signal", help="evening: Pro-positioning swing signal (docs/19)")
    ps.add_argument("--no-fetch", action="store_true", help="skip downloading the latest NSE file")
    ps.set_defaults(fn=cmd_pro_signal)
    mt = sub.add_parser("ml-train", help="Qlib-style LightGBM direction model, purged walk-forward")
    mt.add_argument("--start", default="2019-01-01", help="first out-of-sample month")
    mt.add_argument("--horizon", type=int, default=30, help="label horizon, minutes")
    mt.add_argument("--k", type=float, default=1.0, help="barrier width in sigma")
    mt.add_argument("--tag", default="h30")
    mt.add_argument("--version", type=int, default=1, help="1 base, 2 + breadth/sectors/daily")
    mt.set_defaults(fn=cmd_ml_train)

    st = sub.add_parser("stream", help="PAPER streaming brain v2 on its own websocket (docs/23)")
    st.add_argument("--paper", action="store_true", help="required: paper only, never orders")
    st.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    st.set_defaults(fn=cmd_stream)
    sr = sub.add_parser("stream-replay", help="replay the streaming brain (ticks or minute lake)")
    sr.add_argument("--day", default="", help="recorded tick day YYYY-MM-DD (data/raw)")
    sr.add_argument("--minute-from", default="", help="minute replay start (model-priced)")
    sr.add_argument("--minute-to", default="", help="minute replay end")
    sr.add_argument("--policy", choices=("brain", "random"), default="brain")
    sr.add_argument("--random-p", type=float, default=0.0, help="random entry prob per second")
    sr.add_argument("--seed", type=int, default=7)
    sr.add_argument("--label", default="")
    sr.add_argument("--in-sample-prior", action="store_true",
                    help="use the final (all-years) prior instead of walk-forward fold models")
    sr.set_defaults(fn=cmd_stream_replay)
    sb = sub.add_parser("stream-bench", help="per-second latency of the streaming brain")
    sb.add_argument("--day", default="2026-11-25")
    sb.add_argument("--seconds", type=int, default=0)
    sb.set_defaults(fn=cmd_stream_bench)
    td = sub.add_parser("ticks-derive", help="per-second options+greeks and features from recorded ticks")
    td.add_argument("days", nargs="*", help="YYYY-MM-DD (default: every recorded day)")
    td.set_defaults(fn=cmd_ticks_derive)

    dr = sub.add_parser("doctor", help="read-only pre-flight check of the Kite pipeline")
    dr.add_argument("--symbols", nargs="+", default=["NIFTY-FUT"])
    dr.set_defaults(fn=cmd_doctor)

    k = sub.add_parser("kill", help="trip the kill switch")
    k.add_argument("--reason", default="manual")
    k.set_defaults(fn=cmd_kill)
    u = sub.add_parser("unkill", help="clear the kill switch")
    u.add_argument("--yes", action="store_true")
    u.set_defaults(fn=cmd_unkill)

    args = p.parse_args(argv)
    try:
        return int(args.fn(args))
    except Exception as exc:
        from kitequant.brokers.kite import KiteUnavailable

        if isinstance(exc, KiteUnavailable):
            print(f"error: {exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())
