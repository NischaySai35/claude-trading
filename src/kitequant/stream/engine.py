"""Streaming brain engine (docs/23, owner RUN). PAPER only: nothing here can place an order.

Per second (`on_second(ts)`, after `on_ticks(batch)` folded that second's ticks):
  book.roll -> features -> regime -> prior (once a minute) -> online model (resolve, then
  observe) -> rules -> memory -> policy signal -> pending fills (latency) -> manage the open
  position (exits) -> hard gates + risk -> policy.decide -> risk sizing -> paper order.
Writes (when `out_dir` is set): status.json every `status_every_s`, decisions-<day>.jsonl (on
change + every 10 s), trades-<day>.jsonl appended on EACH close (crash-safe), and restores
today's trades + day P&L on restart.
"""
# REUSE-CHECKED: engine|status.json|trades jsonl|restore across repo -> fastopt.write_status /
# restore_today do this for the minute brain (FastTrade objects, datetime clock); this engine
# runs on the epoch-second stream pipeline, so it keeps its own (same-spirit) files.

from __future__ import annotations

import json
import math
import os
import time as _time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import numpy as np

from kitequant.core.timeutil import IST
from kitequant.core.types import Side
from kitequant.costs import CostModel
from kitequant.stream.book import KINDS, SecondBook, Universe, ist_day
from kitequant.stream.features import FeatureEngine
from kitequant.stream.fills import Contract, Fill, FillSim, Quotes, trading_years
from kitequant.stream.memory import DecisionMemory
from kitequant.stream.model import HORIZONS, N_REGIMES, OnlineModel
from kitequant.stream.policy import Plan, Policy, PolicyConfig, b76_delta
from kitequant.stream.regime import Regime
from kitequant.stream.risk import RiskConfig, RiskState
from kitequant.stream.rules import RuleConfig, RuleLayer, sod
from kitequant.stream.scalp import ScalpBrain, ScalpConfig
from kitequant.stream.ticks import Tick

PriorFn = Callable[[float], "dict[int, float] | None"]


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).isoformat(timespec="seconds")


def day_of(ts: float) -> date:
    return datetime.fromtimestamp(ts, IST).date()


@dataclass
class EngineConfig:
    mode: str = "tick"  # "tick" (real quotes, latency) | "minute" (model-priced)
    risk: RiskConfig = field(default_factory=RiskConfig)
    rules: RuleConfig = field(default_factory=RuleConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    seed: int = 7
    random_p: float = 0.0  # > 0: random-entry baseline policy
    trade_from: float = -math.inf  # warm-up: no entries before this epoch
    status_every_s: float | None = 2.0  # wall clock seconds (None = only at the end)
    decisions_log: bool = True
    decisions_every_s: float = 10.0
    stale_s: float = 5.0
    deterministic: bool = True  # replays: pick up the async prior at exactly t + 1 s
    # 25 Nov user design: seconds-to-minutes scalps, percentile entries + smooth exit urge
    scalp: bool = field(default_factory=lambda: os.environ.get("KQ_SCALP", "") == "1")
    scalp_cfg: ScalpConfig = field(default_factory=ScalpConfig)


@dataclass
class Position:
    kind: str  # "buy" | "credit"
    contract: Contract
    qty: int
    entry: float  # option price paid (buy) / credit received (credit)
    entry_charges: float
    entry_ts: float
    direction: int
    horizon: int
    stop_px: float = 0.0
    target_px: float = 0.0
    stop_pts: float = 0.0
    wing: Contract | None = None
    width: float = 0.0
    peak: float = 0.0
    mark: float = 0.0  # buy: bid; credit: cost to close
    worst_case_rs: float = 0.0
    exp_move: float = 0.0
    edge_rs: float = 0.0
    idx_entry: float = 0.0
    model_priced: bool = False
    latency_ms: float = 0.0
    decision_id: str = ""
    why: str = ""
    sref: float = 0.0  # scalp: option volatility unit at entry (points)

    def unrealised(self, est_exit_charges: float) -> float:
        if self.kind == "buy":
            return (self.mark - self.entry) * self.qty - self.entry_charges - est_exit_charges
        return (self.entry - self.mark) * self.qty - self.entry_charges - est_exit_charges

    def view(self) -> dict[str, Any]:
        d = {k: v for k, v in asdict(self).items() if k not in ("contract", "wing")}
        d["symbol"] = self.contract.label()
        d["wing"] = self.wing.label() if self.wing else None
        d["entry_time"] = iso(self.entry_ts)
        return d


@dataclass
class _Pending:
    due: float
    what: str  # "open" | "close"
    plan: Plan | None
    reason: str
    latency_ms: float
    decided_ts: float


class Engine:
    def __init__(
        self,
        uni: Universe,
        costs: CostModel,
        cfg: EngineConfig | None = None,
        *,
        prior: PriorFn | None = None,
        pro_bias: Callable[[date], int] | None = None,
        out_dir: Path | None = None,
        memory_path: Path | None = None,
    ) -> None:
        self.cfg = cfg = cfg or EngineConfig()
        self.uni = uni
        self.book = SecondBook(uni)
        self.fe = FeatureEngine(uni)
        self.regime = Regime()
        self.model = OnlineModel(self.fe.names)
        self.rules = RuleLayer(self.book, cfg.rules)
        self.quotes = Quotes(self.book, model=cfg.mode == "minute")
        self.fills = FillSim(
            costs,
            self.quotes,
            seed=cfg.seed,
            max_spread_pct=cfg.rules.max_spread_pct,
            min_spread_floor=cfg.rules.min_spread_floor,
        )
        self.risk = RiskState(cfg.risk)
        self.policy = Policy(
            cfg.policy,
            self.rules,
            self.quotes,
            self.fills,
            self.risk,
            random_p=cfg.random_p,
            seed=cfg.seed + 4,
        )
        self.policy.stale_s = cfg.stale_s
        self.memory = DecisionMemory(path=memory_path, reload=memory_path is not None)
        self.scalp = ScalpBrain(cfg.scalp_cfg) if cfg.scalp else None
        self.prior_fn = prior
        self.pro_bias_fn = pro_bias
        self.out_dir = out_dir
        self.pos: Position | None = None
        self.pending: _Pending | None = None
        self.trades: list[dict[str, Any]] = []
        self.all_trades: list[dict[str, Any]] = []
        self.day = -1
        self.day_date: date | None = None
        self.ts = math.nan
        self.prior: dict[int, float] | None = None
        self._prior_min = -1
        self.online: dict[int, tuple[float, float]] = {}
        self.online_ok = False
        self.rule_score = 0.0
        self.last_plan: Plan | None = None
        self.last_gates: list[str] = []
        self.last_exp: dict[int, float] = {}
        self.decisions: list[dict[str, Any]] = []  # in-memory decision trace (tests/replay)
        self.keep_trace = False
        self.lat_ms: list[float] = []
        self.eligible = 0
        self.entries = 0
        self.rejects = 0
        self._last_status_wall = 0.0
        self._last_dec_ts = -math.inf
        self._last_dec_key: tuple[Any, ...] | None = None
        self.idx = math.nan
        self.vix = math.nan
        self.fv = None
        self.n_ticks = 0  # live view: ticks received (rate shown on the dashboard)
        self._lv_ticks, self._lv_wall = 0, 0.0
        self._pool: Any = None
        self._prior_fut: Any = None
        self._prior_due = math.inf

    # =============================================================== inputs
    def on_ticks(self, batch: list[Tick]) -> None:
        self.n_ticks += len(batch)
        self.book.on_ticks(batch)
        self.quotes.on_ticks(batch)

    def _new_day(self, ts: float) -> None:
        if self.pos is not None:  # data ended before 15:15: settle at the last mark
            self._settle(
                self.ts, "end of data (last mark)", self.pos.mark, Fill(True, self.ts, "", 0)
            )
        self.pending = None
        self.risk.new_day()
        self.trades = []
        self.day = ist_day(ts)
        self.day_date = day_of(ts)
        if self.pro_bias_fn is not None:
            try:
                self.rules.pro_bias = int(self.pro_bias_fn(self.day_date))
            except Exception:  # missing participant files never stop the engine
                self.rules.pro_bias = 0
        if self.quotes.model:
            from kitequant.options.sim import next_expiry

            exp = next_expiry(self.day_date)
            self.policy.model_expiry = datetime.combine(exp, time(15, 30), tzinfo=IST).timestamp()

    # =============================================================== main
    def on_second(self, ts: float) -> dict[str, Any] | None:
        t0 = _time.perf_counter()
        if ist_day(ts) != self.day:
            self._new_day(ts)
        book = self.book
        book.roll(ts)
        fv = self.fe.update(book, ts)
        self.fv = fv
        self.ts = ts
        uni = self.uni
        idx = float(book.last[uni.nifty]) if uni.nifty >= 0 else math.nan
        vix = float(book.last[uni.vix]) if uni.vix >= 0 else math.nan
        self.idx, self.vix = idx, vix
        reg = self.regime.update(ts=ts, price=idx if idx > 0 else None, vix=vix)
        # prior: once a minute. A prior with `job(ts)` (the live LightGBM scorer, ~30 ms) runs
        # on a worker thread and is picked up one second later, so it never stalls a second;
        # `deterministic` replays wait for it at exactly that second (wait time not counted).
        mk = int(ts // 60)
        wait = 0.0
        if self._prior_fut is not None and (ts >= self._prior_due or self._prior_fut.done()):
            if ts >= self._prior_due or not self.cfg.deterministic:
                w0 = _time.perf_counter()
                p = self._prior_fut.result()
                wait = _time.perf_counter() - w0
                self._prior_fut = None
                if p is not None:
                    self.prior = p
        if self.prior_fn is not None and mk != self._prior_min:
            self._prior_min = mk
            job = getattr(self.prior_fn, "job", None)
            if job is not None:
                fn = job(ts)
                if fn is not None and self._prior_fut is None:
                    if self._pool is None:
                        from concurrent.futures import ThreadPoolExecutor

                        self._pool = ThreadPoolExecutor(1, thread_name_prefix="prior")
                    self._prior_fut = self._pool.submit(fn)
                    self._prior_due = ts + 1.0
            else:
                p = self.prior_fn(ts)
                if p is not None:
                    self.prior = p
        # online model: label the past first, then observe now
        if idx > 0:
            self.model.resolve(ts, idx)
            self.online = self.model.observe(ts, fv.x, idx, reg)
            rep = self.model.loss[300].summary()
            self.online_ok = rep["n"] >= self.cfg.policy.online_min_n and rep["skill"] > 0
        self.rules.update(ts)
        self.rule_score, _ = self.rules.score()
        if idx > 0:
            self.memory.resolve(ts, idx)
        mem = self.memory.feature_dict(ts)
        self.last_exp = self.policy.signal(
            ts, self.prior, self.online, self.online_ok, self.rule_score, mem
        )
        if self.scalp is not None:
            self.scalp.update(fv, self.rules.pro_bias, self.day)
        # fills due now (latency realised against THIS second's book)
        if self.pending is not None and ts >= self.pending.due:
            self._execute_pending(ts)
        if self.pos is not None and self.pending is None:
            self._manage(ts)
        plan = None
        if self.pos is None and self.pending is None:
            plan = self._consider(ts, reg)
        dec = self._log_decision(ts, reg, plan)
        self.lat_ms.append((_time.perf_counter() - t0 - wait) * 1e3)
        if self.out_dir is not None and self.cfg.status_every_s is not None:
            now = _time.monotonic()
            if now - self._last_status_wall >= self.cfg.status_every_s:
                self._last_status_wall = now
                self.write_status()
            if now - self._lv_wall >= 1.0:
                self.write_live_view(now)
        return dec

    # =============================================================== entries
    def _consider_scalp(self, ts: float) -> Plan | None:
        sc = self.scalp
        assert sc is not None
        c = sc.cfg
        s = sod(ts)
        g: list[str] = []
        if s < self.cfg.rules.open_guard_end or s > c.entry_end_sod:
            g.append("outside scalp window (09:30-15:05)")
        r = self.risk.can_enter(ts)
        if r:
            g.append(r)
        if not self.rules.ready:
            g.append("rules warming up")
        else:
            g += [x for x in self.rules.gates(ts, 1, self.cfg.stale_s)
                  if not x.startswith(c.soft_gates_ignored)]
        self.last_gates = g
        if g:
            return None
        self.eligible += 1
        d = sc.want_entry(ts, c.entry_end_sod - s)
        if d == 0:
            return None
        pol = self.policy
        expiry = pol._expiry(ts) if not self.quotes.model else pol.model_expiry
        a1 = self.rules.atr1
        f = self.rules.px
        if expiry != expiry or not (a1 == a1 and a1 > 0):
            return None
        day = self.day_date or day_of(ts)
        atm = round(f / pol.cfg.step) * pol.cfg.step
        why = []
        for n in c.otm_steps:
            k = atm + d * n * pol.cfg.step
            con = pol._contract(k, d > 0, expiry)
            q = self.quotes.quote(con, ts) if con is not None else None
            if con is None or q is None or not self.fills.spread_ok(q):
                why.append(f"{k:.0f}: no quote / wide spread")
                continue
            t = trading_years(ts, expiry)
            iv = pol._iv(con, q, f, t)
            delta = abs(b76_delta(f, k, t, iv, con.is_call))
            sref = delta * a1 * math.sqrt(c.hold_pref_s / 60.0)
            stop = sc.nominal_stop_sigmas() * sref
            charges = self.fills.round_trip_charges(q.ask, 65, day)
            gap = delta * a1 * self.cfg.risk.gap_atr_tick
            sz = self.risk.size_buy(q.ask, stop, charges, 1, gap)
            capped = False
            if not sz.ok and c.money_stop:
                # pull the stop in until 1 lot's worst case fits the room (user, 26 Nov)
                room = self.risk.room() * c.money_stop_use
                lo, hi = 0.0, stop
                for _ in range(30):
                    mid = 0.5 * (lo + hi)
                    if self.risk.worst_case_buy(q.ask, mid, charges, 1, gap) <= room:
                        lo = mid
                    else:
                        hi = mid
                if lo >= c.min_stop_sigmas * sref:
                    stop, capped = lo, True
                    sz = self.risk.size_buy(q.ask, stop, charges, 1, gap)
            if not sz.ok:
                why.append(f"{k:.0f}: risk {sz.why}")
                continue
            exp_rs = sc.upside_rs(delta, a1, sz.qty, charges * sz.lots)
            if exp_rs < c.min_exp_profit_rs:
                why.append(f"{k:.0f}: upside Rs {exp_rs:.0f} < Rs {c.min_exp_profit_rs:.0f}")
                continue
            if c.min_edge_cost_mult > 0:
                edge = sc.expected_profit_rs(d, self.last_exp, delta, sz.qty, 0.0)
                cost = max(q.ask - q.bid, 0.0) * sz.qty + charges * sz.lots
                if edge < c.min_edge_cost_mult * cost:
                    why.append(f"{k:.0f}: predicted edge Rs {edge:.0f} < "
                               f"{c.min_edge_cost_mult:g}x cost Rs {cost:.0f}")
                    continue
            plan = Plan("buy", d, int(c.hold_pref_s), 0.0, sref, 0.0, con, entry_ref=q.ask,
                        stop_pts=round(stop, 2), target_pts=1e9, delta=round(delta, 3),
                        gap_pts=round(gap, 2), lots=sz.lots, worst_case_rs=sz.worst_case_rs,
                        why=f"scalp score {sc.score:+.2f} >= top {1 - sc.q:.1%} ({sc.thr:.2f}); "
                            f"upside +Rs {exp_rs:.0f} net"
                            + (f"; money stop {stop:.1f} pts" if capped else ""))
            self.last_plan = plan
            lat = self.fills.latency_ms() if not self.quotes.model else 0.0
            self.pending = _Pending(ts + lat / 1000.0, "open", plan, "", lat, ts)
            sc.on_entry(ts)
            if self.quotes.model:
                self._execute_pending(ts)
            return plan
        self.rejects += 1
        self.last_plan = Plan("none", d, why="; ".join(why[:5]))
        return self.last_plan

    def _consider(self, ts: float, reg: int) -> Plan | None:
        if ts < self.cfg.trade_from or self.rules.must_be_flat(ts):
            return None
        if self.scalp is not None:
            return self._consider_scalp(ts)
        g = self.rules.time_gates(ts)
        r = self.risk.can_enter(ts)
        if r:
            g = [*g, r]
        if not self.rules.ready:
            g = [*g, "rules warming up"]
        self.last_gates = g
        if g:
            return None
        self.eligible += 1
        plan = self.policy.decide(ts, self.day_date or day_of(ts), reg, True)
        self.last_plan = plan
        if plan.action == "none":
            return plan
        lots_want = 1
        if plan.action == "buy":
            charges = self.fills.round_trip_charges(plan.entry_ref, 65, self.day_date or day_of(ts))
            sz = self.risk.size_buy(plan.entry_ref, plan.stop_pts, charges, lots_want, plan.gap_pts)
        else:
            charges = 2 * self.fills.round_trip_charges(
                plan.credit, 65, self.day_date or day_of(ts)
            )
            sz = self.risk.size_spread(plan.width, plan.credit, charges, lots_want)
        if not sz.ok:
            plan.why = f"risk: {sz.why}"
            plan.action = "none"
            self.rejects += 1
            return plan
        plan.lots, plan.worst_case_rs = sz.lots, sz.worst_case_rs
        lat = self.fills.latency_ms() if not self.quotes.model else 0.0
        self.pending = _Pending(ts + lat / 1000.0, "open", plan, "", lat, ts)
        if self.quotes.model:
            self._execute_pending(ts)
        return plan

    def _execute_pending(self, ts: float) -> None:
        p = self.pending
        assert p is not None
        self.pending = None
        d = self.day_date or day_of(ts)
        if p.what == "open":
            pl = p.plan
            assert pl is not None and pl.contract is not None
            qty = pl.lots * 65
            if pl.action == "buy":
                f = self.fills.execute(pl.contract, Side.BUY, qty, ts, d, p.latency_ms)
                if not f.ok:
                    self.rejects += 1
                    self.last_gates = [f"fill rejected: {f.why}"]
                    return
                stop_px = f.price - pl.stop_pts
                pos = Position(
                    "buy",
                    pl.contract,
                    qty,
                    f.price,
                    f.charges,
                    ts,
                    pl.direction,
                    pl.horizon,
                    stop_px=stop_px,
                    target_px=f.price + pl.target_pts,
                    stop_pts=pl.stop_pts,
                    peak=f.price,
                    mark=f.price,
                    exp_move=pl.exp_move,
                    edge_rs=pl.edge_rs,
                    idx_entry=self.idx,
                    model_priced=f.model_priced,
                    latency_ms=f.latency_ms,
                    why=pl.why,
                    sref=pl.sigma,
                )
                ch = self.fills.charges(Side.SELL, qty, f.price, d)
                pos.worst_case_rs = round(
                    self.risk.worst_case_buy(f.price, pl.stop_pts, f.charges + ch, 1, pl.gap_pts)
                    * pl.lots,
                    2,
                )
            else:
                assert pl.wing is not None
                f1 = self.fills.execute(pl.contract, Side.SELL, qty, ts, d, p.latency_ms)
                f2 = self.fills.execute(pl.wing, Side.BUY, qty, ts, d, p.latency_ms)
                if not (f1.ok and f2.ok):
                    self.rejects += 1
                    self.last_gates = [f"fill rejected: {f1.why or f2.why}"]
                    return
                credit = f1.price - f2.price
                pos = Position(
                    "credit",
                    pl.contract,
                    qty,
                    credit,
                    f1.charges + f2.charges,
                    ts,
                    pl.direction,
                    pl.horizon,
                    wing=pl.wing,
                    width=pl.width,
                    peak=credit,
                    mark=credit,
                    edge_rs=pl.edge_rs,
                    idx_entry=self.idx,
                    model_priced=f1.model_priced,
                    latency_ms=f1.latency_ms,
                    why=pl.why,
                )
                pos.worst_case_rs = round(
                    self.risk.worst_case_spread(
                        pl.width, credit, 2 * (f1.charges + f2.charges), pl.lots
                    ),
                    2,
                )
            if pos.worst_case_rs > self.risk.room() + 1e-6:  # fill moved price: re-check
                self.rejects += 1
                self.last_gates = [f"fill skipped: worst case Rs {pos.worst_case_rs:.0f} > room"]
                return
            self.pos = pos
            self.risk.on_open()
            self.entries += 1
            conf = 0.5 + min(abs(pl.exp_move) / max(pl.sigma, 1e-9), 0.5) if pl.sigma else 0.5
            pos.decision_id = self.memory.record(
                {
                    "ts": ts,
                    "action": pl.direction,
                    "size": qty,
                    "price": self.idx,
                    "confidence": conf,
                    "symbol": "",
                }
            )
        else:
            self._close_now(ts, p.reason, p.latency_ms)

    # =============================================================== exits
    def _mark(self, ts: float) -> None:
        pos = self.pos
        assert pos is not None
        q = self.quotes.quote(pos.contract, ts)
        if pos.kind == "buy":
            if q is not None:
                pos.mark = q.bid
        else:
            assert pos.wing is not None
            q2 = self.quotes.quote(pos.wing, ts)
            if q is not None and q2 is not None:
                pos.mark = max(q.ask - q2.bid, 0.0)

    def _manage(self, ts: float) -> None:
        pos = self.pos
        assert pos is not None
        self._mark(ts)
        d = self.day_date or day_of(ts)
        est = self.fills.charges(Side.SELL, pos.qty, max(pos.mark, 0.05), d)
        reason = ""
        if pos.kind == "buy" and self.scalp is not None:
            sc = self.scalp
            pos.peak = max(pos.peak, pos.mark)
            sref = pos.sref or pos.stop_pts / max(sc.nominal_stop_sigmas(), 1e-9)
            u = sc.urge(held_s=ts - pos.entry_ts, gain=pos.mark - pos.entry,
                        peak_gain=pos.peak - pos.entry, sref=sref, direction=pos.direction)
            if pos.stop_pts > 0 and pos.mark <= pos.stop_px:
                reason = "money stop"  # hard exit that keeps the trade inside the day cap
            elif u >= sc.cfg.urge_exit:
                parts = {k: v for k, v in sc.last_urge.items() if k != "urge"}
                top = max(parts, key=lambda k: parts[k])
                reason = f"urge {u:.2f} ({top})"
        elif pos.kind == "buy":
            pos.peak = max(pos.peak, pos.mark)
            if pos.peak - pos.entry >= pos.stop_pts > 0:  # +1R: lock half the open gain
                pos.stop_px = max(pos.stop_px, pos.entry + 0.5 * (pos.peak - pos.entry))
            e, sg = self.last_exp.get(pos.horizon, 0.0), self.policy.sig.get(pos.horizon, math.nan)
            if pos.mark <= pos.stop_px:
                reason = "stop" if pos.stop_px < pos.entry else "trail lock"
            elif pos.mark >= pos.target_px:
                reason = "target"
            elif ts >= pos.entry_ts + pos.horizon:
                reason = "time stop"
            elif (
                self.cfg.random_p <= 0
                and sg == sg
                and sg > 0
                and e * pos.direction / sg <= -self.cfg.policy.flip_z
            ):
                reason = "model flip"
        else:
            pos.peak = min(pos.peak, pos.mark) if pos.peak else pos.mark
            k = pos.contract.strike
            if pos.mark <= pos.entry * (1 - self.cfg.policy.credit_take):
                reason = "credit take"
            elif (pos.direction > 0 and self.idx < k) or (pos.direction < 0 and self.idx > k):
                reason = "sold strike breached"
            elif ts >= pos.entry_ts + pos.horizon:
                reason = "time stop"
        if not reason and self.risk.lock_breached(pos.unrealised(est)):
            reason = "day floor lock"
        if not reason and self.rules.must_be_flat(ts):
            reason = "flat by 15:15"
        if reason:
            lat = self.fills.latency_ms() if not self.quotes.model else 0.0
            if self.quotes.model:
                self._close_now(ts, reason, 0.0)
            else:
                self.pending = _Pending(ts + lat / 1000.0, "close", None, reason, lat, ts)

    def _close_now(self, ts: float, reason: str, lat: float) -> None:
        pos = self.pos
        if pos is None:
            return
        d = self.day_date or day_of(ts)
        if pos.kind == "buy":
            f = self.fills.execute(pos.contract, Side.SELL, pos.qty, ts, d, lat, force=True)
            if not f.ok:  # no quote: retry next second
                self.pending = _Pending(ts + 1.0, "close", None, reason, lat, ts)
                return
            self._settle(ts, reason, f.price, f)
        else:
            assert pos.wing is not None
            f1 = self.fills.execute(pos.contract, Side.BUY, pos.qty, ts, d, lat, force=True)
            f2 = self.fills.execute(pos.wing, Side.SELL, pos.qty, ts, d, lat, force=True)
            if not (f1.ok and f2.ok):
                self.pending = _Pending(ts + 1.0, "close", None, reason, lat, ts)
                return
            f1.charges += f2.charges
            self._settle(ts, reason, f1.price - f2.price, f1)

    def _settle(self, ts: float, reason: str, px: float, f: Fill) -> None:
        pos = self.pos
        assert pos is not None
        d = self.day_date or day_of(ts)
        exit_ch = f.charges if f.side else self.fills.charges(Side.SELL, pos.qty, max(px, 0.05), d)
        gross = (px - pos.entry) * pos.qty if pos.kind == "buy" else (pos.entry - px) * pos.qty
        charges = pos.entry_charges + exit_ch
        net = gross - charges
        tr = {
            "day": str(d),
            "entry_time": iso(pos.entry_ts),
            "exit_time": iso(ts),
            "kind": pos.kind,
            "symbol": pos.contract.label(),
            "wing": pos.wing.label() if pos.wing else "",
            "direction": pos.direction,
            "qty": pos.qty,
            "entry": round(pos.entry, 2),
            "exit": round(px, 2),
            "gross": round(gross, 2),
            "charges": round(charges, 2),
            "net": round(net, 2),
            "reason": reason,
            "horizon": pos.horizon,
            "exp_move": round(pos.exp_move, 2),
            "edge_rs": round(pos.edge_rs, 2),
            "worst_case_rs": pos.worst_case_rs,
            "idx_entry": round(pos.idx_entry, 2),
            "idx_exit": round(self.idx, 2) if self.idx == self.idx else None,
            "model_priced": pos.model_priced,
            "latency_ms": pos.latency_ms,
            "hold_s": round(ts - pos.entry_ts, 1),
        }
        self.trades.append(tr)
        self.all_trades.append(tr)
        self.risk.on_close(ts, net)
        if pos.decision_id:
            self.memory.close(pos.decision_id, ts, px, net)
        self.pos = None
        self._append_trade(tr)

    def finish(self) -> None:
        """End of a replay: settle any open position at its last mark."""
        if self.pos is not None:
            self._settle(
                self.ts, "end of data (last mark)", self.pos.mark, Fill(True, self.ts, "", 0)
            )
        if self.out_dir is not None:
            self.write_status()
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None

    # =============================================================== files
    def _append_trade(self, tr: dict[str, Any]) -> None:
        if self.out_dir is None:
            return
        self.out_dir.mkdir(parents=True, exist_ok=True)
        p = self.out_dir / f"trades-{tr['day']}.jsonl"
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(tr) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def restore(self, day: date) -> int:
        """Reload today's closed trades + day P&L (after a crash / restart)."""
        if self.out_dir is None:
            return 0
        p = self.out_dir / f"trades-{day}.jsonl"
        if not p.exists():
            return 0
        rows = []
        for line in p.read_text("utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # torn last line
        if self.day_date != day:
            ts0 = datetime.combine(day, time(9, 0), tzinfo=IST).timestamp()
            self._new_day(ts0)
        for tr in rows:
            self.trades.append(tr)
            self.all_trades.append(tr)
            ts = datetime.fromisoformat(tr["exit_time"]).timestamp()
            self.risk.open_positions = 1
            self.risk.on_close(ts, float(tr["net"]))
        return len(rows)

    def top_features(self, k: int = 6) -> list[tuple[str, float]]:
        if self.fv is None:
            return []
        hi = HORIZONS.index(300)
        xs = self.model._std(self.fv.x)
        w = self.model.w[hi, N_REGIMES]
        c = (w[0] - w[1]) * xs
        idx = np.argsort(-np.abs(c[:-1]))[:k]
        return [(self.fe.names[i], round(float(c[i]), 4)) for i in idx if c[i] != 0]

    def _log_decision(self, ts: float, reg: int, plan: Plan | None) -> dict[str, Any] | None:
        act = plan.action if plan is not None else ("hold" if self.pos else "wait")
        why = plan.why if plan is not None else (self.last_gates[0] if self.last_gates else "")
        dirn = plan.direction if plan is not None else 0
        key = (act, dirn, why[:40])
        changed = key != self._last_dec_key
        due = ts - self._last_dec_ts >= self.cfg.decisions_every_s
        if not (changed or due):
            return None
        self._last_dec_key = key
        self._last_dec_ts = ts
        dec = {
            "ts": iso(ts),
            "t": ts,
            "action": act,
            "direction": dirn,
            "why": why,
            "exp_move": {h: round(v, 2) for h, v in self.last_exp.items()},
            "sigma": {h: round(v, 2) for h, v in self.policy.sig.items() if v == v},
            "edge_rs": round(plan.edge_rs, 1) if plan is not None else None,
            "prior": self.prior,
            "online": {h: [round(a, 3), round(b, 3)] for h, (a, b) in self.online.items()},
            "online_ok": self.online_ok,
            "rule_score": round(self.rule_score, 3),
            "rule_parts": self.rules.score_parts,
            "gates": self.last_gates,
            "regime": reg,
            "nifty": self.idx,
        }
        if self.keep_trace:
            self.decisions.append(dec)
        if self.out_dir is not None and self.cfg.decisions_log and self.day_date is not None:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            with (self.out_dir / f"decisions-{self.day_date}.jsonl").open(
                "a", encoding="utf-8"
            ) as fh:
                fh.write(json.dumps(dec, default=str) + "\n")
        self.last_decision = dec
        return dec

    last_decision: dict[str, Any] | None = None

    def status(self) -> dict[str, Any]:
        wins = sum(1 for t in self.trades if t["net"] > 0)
        unreal = 0.0
        if self.pos is not None:
            unreal = self.pos.unrealised(0.0)
        dec = dict(self.last_decision or {})
        dec["top_features"] = self.top_features()
        dec["contrib"] = self.policy.contrib(300)
        lat = np.array(self.lat_ms[-3600:]) if self.lat_ms else np.zeros(1)
        return {
            "ts": iso(self.ts) if self.ts == self.ts else None,
            "mode": "PAPER",
            "engine": f"stream-{self.cfg.mode}",
            "capital": self.cfg.risk.capital,
            "equity": round(self.cfg.risk.capital + self.risk.day_net + unreal, 2),
            "day_net": round(self.risk.day_net, 2),
            "trades": len(self.trades),
            "wins": wins,
            "win_rate": round(wins / len(self.trades), 3) if self.trades else None,
            "halted": self.risk.halted,
            "risk": self.risk.snapshot(),
            "nifty": self.idx,
            "vix": self.vix,
            "open_position": self.pos.view() if self.pos else None,
            "pending": asdict(self.pending)
            if self.pending and self.pending.plan is None
            else ({"what": self.pending.what, "due": self.pending.due} if self.pending else None),
            "trade_log": self.trades,
            "last_decision": dec,
            "model_probabilities": {
                h: [round(a, 3), round(b, 3)] for h, (a, b) in self.online.items()
            },
            "online_loss": {
                h: {k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()}
                for h, r in self.model.loss_report().items()
            },
            "calibration_ic": self.policy.cal.report(),
            "prior": self.prior,
            "rule_gates": self.last_gates,
            "scalp": None
            if self.scalp is None
            else {
                "score": round(self.scalp.score, 3),
                "threshold": round(self.scalp.thr, 3) if self.scalp.thr < 1e9 else None,
                "top_pct": round(1 - self.scalp.q, 4),
                "trades_today": self.scalp.trades_today,
                "urge": self.scalp.last_urge if self.pos else None,
                "last_plan": (self.last_plan.why if self.last_plan else None),
            },
            "rules": self.rules.info(),
            "regime": self.regime.info(),
            "latency_ms": {
                "p50": round(float(np.percentile(lat, 50)), 3),
                "p99": round(float(np.percentile(lat, 99)), 3),
            },
            "counts": {
                "eligible_s": self.eligible,
                "entries": self.entries,
                "rejects": self.rejects,
            },
        }

    def live_view(self, wall: float) -> dict[str, Any]:
        """Everything the brain is looking at this second (dashboard 'Brain X-ray')."""
        b, u = self.book, self.uni
        dt = max(wall - self._lv_wall, 1e-9) if self._lv_wall else 1.0
        rate = (self.n_ticks - self._lv_ticks) / dt
        self._lv_ticks, self._lv_wall = self.n_ticks, wall

        def f(x: Any) -> float | None:
            x = float(x)
            return round(x, 4) if math.isfinite(x) else None

        feats: list[dict[str, Any]] = []
        if self.fv is not None:
            infl = np.zeros(len(self.fv.names))
            try:
                hi = HORIZONS.index(300)
                xs = self.model._std(self.fv.x)
                w = self.model.w[hi, N_REGIMES]
                infl = ((w[0] - w[1]) * xs)[: len(infl)]
            except Exception:
                pass
            feats = [{"feature": n, "value": f(v), "model_push": f(infl[i])}
                     for i, (n, v) in enumerate(zip(self.fv.names, self.fv.x.tolist()))]
        opt = KINDS.index("opt")
        exps = sorted({float(e) for e in u.expiry[u.kind == opt] if e == e})
        near = exps[0] if exps else math.nan
        chain: dict[float, dict[str, Any]] = {}
        for i in np.flatnonzero((u.kind == opt) & (u.expiry == near)):
            k = float(u.strike[i])
            side = "CE" if u.is_call[i] else "PE"
            row = chain.setdefault(k, {"strike": k})
            row[f"{side} ltp"] = f(b.last[i])
            row[f"{side} bid"] = f(b.bid1[i])
            row[f"{side} ask"] = f(b.ask1[i])
            row[f"{side} oi"] = f(b.oi[i])
            row[f"{side} vol"] = f(b.vol[i])
            row[f"{side} imb"] = f(b.depth_imb5[i])
        others = [{"symbol": u.syms[i], "kind": KINDS[int(u.kind[i])], "ltp": f(b.last[i]),
                   "bid": f(b.bid1[i]), "ask": f(b.ask1[i]), "imb5": f(b.depth_imb5[i]),
                   "oi": f(b.oi[i]), "age_s": f(self.ts - b.last_ts[i])}
                  for i in range(u.n) if int(u.kind[i]) != opt]
        sc = self.scalp
        return {
            "ts": iso(self.ts) if self.ts == self.ts else None,
            "ticks_per_s": round(rate, 1),
            "ticks_total": self.n_ticks,
            "instruments": int(u.n),
            "nifty": self.idx,
            "vix": self.vix,
            "score": round(sc.score, 3) if sc else None,
            "threshold": round(sc.thr, 3) if sc and sc.thr < 1e9 else None,
            "warmup": [len(sc.hist), sc.cfg.min_obs] if sc else None,
            "clues": sc.last_clues if sc else [],
            "exp_move": {h: round(v, 2) for h, v in self.last_exp.items()},
            "rule_parts": self.rules.score_parts,
            "gates": self.last_gates,
            "regime": self.regime.info(),
            "last_plan": self.last_plan.why if self.last_plan else None,
            "expiry": iso(near) if near == near else None,
            "chain": [chain[k] for k in sorted(chain)],
            "others": others,
            "features": feats,
        }

    def write_live_view(self, wall: float) -> None:
        if self.out_dir is None:
            return
        try:
            data = json.dumps(self.live_view(wall), default=str)
            tmp = self.out_dir / "live.json.tmp"
            tmp.write_text(data, "utf-8")
            tmp.replace(self.out_dir / "live.json")
        except (PermissionError, OSError):
            pass  # a reader holds the file; next second wins

    def write_status(self) -> None:
        if self.out_dir is None:
            return
        self.out_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.out_dir / "status.json.tmp"
        tmp.write_text(json.dumps(self.status(), indent=1, default=str), "utf-8")
        try:
            tmp.replace(self.out_dir / "status.json")
        except PermissionError:
            pass  # Windows: a reader holds the file; next write wins


def run(engine: Engine, batches: Any, max_batches: int | None = None) -> Engine:
    """Drive an engine over tick batches (one roll per batch, at the end of its second)."""
    from kitequant.stream.ticks import batch_end

    for i, b in enumerate(batches):
        if not b:
            continue
        if max_batches is not None and i >= max_batches:
            break
        engine.on_ticks(b)
        engine.on_second(batch_end(b))
    engine.finish()
    return engine
