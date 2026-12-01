"""Policy of the streaming brain (docs/23, owner RUN): signals -> expected move -> action.

1. Components (each standardised online to a z-score): prior (LightGBM P(up)-P(down) on the
   minute history, mapped to the nearest prior horizon), online (FTRL P(up)-P(down), used only
   once its prequential log-loss beats the base rate), rules (weighted ORB/trend/VWAP/OI/levels).
2. A Calibrator learns, per horizon and component, the information coefficient between the
   z-score and the realised move / sigma_h (labels resolved causally at t + h, shrunk to a small
   prior IC). Expected move E_h = sigma_h * sum_i IC_i z_i * memory multiplier, sigma_h =
   ATR1 * sqrt(h / 60) (index points).
3. Vehicle + edge after FULL cost:
   - BUY the ATM / 1-OTM / 2-OTM option in the direction: expected gain = Black-76 repricing at
     S + E_h +- sigma_h after h seconds (delta + gamma - theta) minus the full spread and
     CostModel charges; trade only if edge > margin.
   - SELL a protected 1-strike credit spread on the Pro-bias side when the regime is calm and
     there is no direction (|E_h| / sigma_h small): edge = expected decay to the hold horizon
     minus spreads and four legs of charges. Risk then demands (width - credit) x qty <= room.
4. Exits (engine): stop / target in option price terms from sigma_h and E_h, time stop at h,
   model-flip exit, trailing profit lock after +1R, the day-floor lock, flat by 15:15.
"""
# REUSE-CHECKED: expected edge|calibration|ic|vehicle across repo -> smartopt._enter_smart sizes
# a fixed-threshold factor score; nothing turns probabilities into rupee edge after cost.

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
from scipy.special import ndtr

from kitequant.core.types import Side
from kitequant.stream.fills import Contract, FillSim, Quote, Quotes, R, trading_years
from kitequant.stream.model import HORIZONS
from kitequant.stream.regime import CALM
from kitequant.stream.risk import LOT, RiskState
from kitequant.stream.rules import RuleLayer, sod
from kitequant.stream.vecpricing import black76_price, implied_vol

COMPONENTS = ("prior", "online", "rules")
PRIOR_MAP = {30: 5, 120: 5, 300: 5, 900: 15}  # stream horizon (s) -> prior horizon (min)
IC0 = {"prior": 0.04, "online": 0.0, "rules": 0.02}


@dataclass
class PolicyConfig:
    horizons: tuple[int, ...] = (300, 900)  # tradable horizons (30/120 s cannot pay costs)
    margin_rs: float = 25.0  # edge per lot after all costs must beat this
    n0: float = 500.0  # calibrator shrinkage (pseudo-observations at IC0)
    ic_cap: float = 0.15
    otm_steps: tuple[int, ...] = (0, 1, 2)
    step: float = 50.0
    target_k: float = 0.5  # target = |delta| * (|E| + k sigma)
    stop_k: float = 0.6  # stop = |delta| * k sigma (then capped by the risk room)
    min_stop_k: float = 0.2  # skip if the room only allows a stop below |delta| * k sigma
    flip_z: float = 0.1  # model-flip exit when E/sigma turns this far against
    credit_on: bool = True
    credit_neutral: float = 0.03  # |E|/sigma below this = "no direction"
    credit_delta: float = 0.30
    credit_width_steps: int = 1
    credit_hold_s: float = 3600.0
    credit_take: float = 0.7
    online_min_n: int = 2000
    use_online: bool = True
    use_prior: bool = True
    use_rules: bool = True
    use_memory: bool = True


@dataclass
class Plan:
    action: str  # "buy" | "credit" | "none"
    direction: int = 0
    horizon: int = 0
    exp_move: float = 0.0
    sigma: float = 0.0
    edge_rs: float = 0.0
    contract: Contract | None = None
    wing: Contract | None = None
    entry_ref: float = 0.0
    stop_pts: float = 0.0
    target_pts: float = 0.0
    delta: float = 0.0
    width: float = 0.0
    credit: float = 0.0
    lots: int = 0
    worst_case_rs: float = 0.0
    gap_pts: float = 0.0
    why: str = ""
    contrib: dict[str, float] = field(default_factory=dict)


class _Z:
    """Online standardiser (EW mean/var) for one component."""

    def __init__(self, hl: float = 20000.0) -> None:
        self.a = 1.0 - 0.5 ** (1.0 / hl)
        self.m = 0.0
        self.v = 1e-4
        self.n = 0

    def z(self, x: float) -> float:
        self.n += 1
        if self.n == 1:
            self.m = x
        d = x - self.m
        self.m += self.a * d
        self.v = (1 - self.a) * (self.v + self.a * d * d)
        return (
            float(np.clip((x - self.m) / math.sqrt(max(self.v, 1e-8)), -4, 4))
            if self.n > 30
            else 0.0
        )


class Calibrator:
    """Per-horizon IC of each component's z-score vs realised move / sigma (causal labels)."""

    def __init__(
        self, horizons: tuple[int, ...] = HORIZONS, n0: float = 500.0, max_lag: float = 120.0
    ) -> None:
        self.horizons = horizons
        self.n0 = n0
        self.max_lag = max_lag
        k = len(COMPONENTS)
        self.szy = {h: np.zeros(k) for h in horizons}
        self.szz = {h: np.zeros(k) for h in horizons}
        self.syy = {h: 0.0 for h in horizons}
        self.n = {h: 0.0 for h in horizons}  # EFFECTIVE independent samples
        self.q: dict[int, deque[tuple[float, float, float, np.ndarray, float]]] = {
            h: deque() for h in horizons
        }
        self.last_ts = -math.inf

    def observe(self, ts: float, price: float, sigma1: float, z: np.ndarray) -> None:
        """Queue a row. Overlapping labels are down-weighted: weight = min(dt, h) / h, so one
        horizon's worth of per-second rows counts as one independent sample."""
        if not (price > 0 and sigma1 > 0):
            return
        dt = ts - self.last_ts
        self.last_ts = ts
        for h in self.horizons:
            w = min(max(dt, 0.0), float(h)) / h
            self.q[h].append((ts, price, sigma1 * math.sqrt(h / 60.0), z.copy(), w))

    def resolve(self, ts: float, price: float) -> None:
        if not price > 0:
            return
        for h in self.horizons:
            q = self.q[h]
            while q and q[0][0] + h <= ts:
                t0, p0, sg, z, w = q.popleft()
                if ts - (t0 + h) > self.max_lag:
                    continue
                y = max(-5.0, min(5.0, (price - p0) / sg))
                self.szy[h] += w * z * y
                self.szz[h] += w * z * z
                self.syy[h] += w * y * y
                self.n[h] += w

    def ic(self, h: int, cap: float = 0.25) -> np.ndarray:
        ic0 = np.array([IC0[c] for c in COMPONENTS])
        n = self.n[h]
        if n < 5:
            return ic0
        den = np.sqrt(self.szz[h] * self.syy[h]) + 1e-12
        raw = self.szy[h] / den
        return np.clip((n * raw + self.n0 * ic0) / (n + self.n0), -cap, cap)

    def report(self) -> dict[int, dict[str, float]]:
        return {
            h: {
                "n_eff": round(self.n[h], 1),
                **{c: round(float(v), 4) for c, v in zip(COMPONENTS, self.ic(h), strict=True)},
            }
            for h in self.horizons
        }


def b76_delta(f: float, k: float, t: float, iv: float, is_call: bool) -> float:
    sq = max(iv * math.sqrt(max(t, 1e-9)), 1e-9)
    d1 = (math.log(f / k) + 0.5 * sq * sq) / sq
    df = math.exp(-R * t)
    return float(df * (ndtr(d1) if is_call else ndtr(d1) - 1.0))


def _px(f: Any, k: float, t: Any, iv: float, is_call: bool) -> np.ndarray:
    f = np.asarray(f, dtype=float)
    return black76_price(
        f,
        np.full_like(f, k),
        np.full_like(f, max(t, 1e-7)),
        np.full_like(f, iv),
        R,
        np.full(f.shape, is_call),
    )


class Policy:
    def __init__(
        self,
        cfg: PolicyConfig,
        rules: RuleLayer,
        quotes: Quotes,
        fills: FillSim,
        risk: RiskState,
        *,
        random_p: float = 0.0,
        seed: int = 11,
    ) -> None:
        self.cfg = cfg
        self.rules = rules
        self.quotes = quotes
        self.fills = fills
        self.risk = risk
        self.cal = Calibrator(n0=cfg.n0)
        self.zs = {c: _Z() for c in COMPONENTS}
        self.random_p = random_p
        self.rng = np.random.default_rng(seed)
        self.last_z = np.zeros(len(COMPONENTS))
        self.last_raw: dict[str, float] = {}
        self.exp: dict[int, float] = {}
        self.sig: dict[int, float] = {}

    # ------------------------------------------------------------- signal
    def signal(
        self,
        ts: float,
        prior: dict[int, float] | None,
        online: dict[int, tuple[float, float]],
        online_ok: bool,
        rule_score: float,
        mem: dict[str, float],
    ) -> dict[int, float]:
        """Update standardisers + calibrator; return E_h (index points) per horizon."""
        cfg, rules = self.cfg, self.rules
        px, a1 = rules.px, rules.atr1
        raw = {
            "prior": float(np.mean([prior[v] for v in (5, 15) if v in prior])) if prior else 0.0,
            "online": float(
                np.mean([online[h][0] - online[h][1] for h in (300, 900) if h in online])
            )
            if online
            else 0.0,
            "rules": rule_score,
        }
        self.last_raw = raw
        z = np.array([self.zs[c].z(raw[c]) for c in COMPONENTS])
        use = np.array(
            [cfg.use_prior and prior is not None, cfg.use_online and online_ok, cfg.use_rules]
        )
        z = np.where(use, z, 0.0)
        self.last_z = z
        if a1 == a1 and a1 > 0:
            self.cal.resolve(ts, px)
            self.cal.observe(ts, px, a1, z)
        mult = 1.0
        if cfg.use_memory and mem.get("mem_n", 0) >= 10:
            mult = float(np.clip(1.0 + 2.0 * (mem.get("mem_hit_rate_recent", 0.5) - 0.5), 0.5, 1.5))
        out: dict[int, float] = {}
        for h in HORIZONS:
            sg = a1 * math.sqrt(h / 60.0) if a1 == a1 else math.nan
            ic = self.cal.ic(h, cfg.ic_cap)
            if prior and h in PRIOR_MAP and PRIOR_MAP[h] in prior and cfg.use_prior:
                # horizon-specific prior where one exists
                zp = self.zs["prior"]
                zz = z.copy()
                zz[0] = (
                    float(np.clip((prior[PRIOR_MAP[h]] - zp.m) / math.sqrt(max(zp.v, 1e-8)), -4, 4))
                    if zp.n > 30
                    else 0.0
                )
            else:
                zz = z
            out[h] = float(sg * float(ic @ zz) * mult) if sg == sg else 0.0
            self.sig[h] = sg
        self.exp = out
        return out

    def contrib(self, h: int) -> dict[str, float]:
        ic = self.cal.ic(h, self.cfg.ic_cap)
        sg = self.sig.get(h, math.nan)
        return {
            c: round(float(sg * ic[i] * self.last_z[i]), 3) if sg == sg else 0.0
            for i, c in enumerate(COMPONENTS)
        }

    # ------------------------------------------------------------- vehicles
    def _expiry(self, ts: float) -> float:
        uni = self.quotes.book.uni
        e = uni.near_opt_expiry(ts)
        return e

    def _contract(self, strike: float, is_call: bool, expiry: float) -> Contract | None:
        uni = self.quotes.book.uni
        if self.quotes.model:
            return Contract(strike, is_call, expiry)
        sel = np.flatnonzero(
            (uni.kind == 2)
            & (uni.expiry == expiry)
            & (uni.strike == strike)
            & (uni.is_call == is_call)
        )
        if not len(sel):
            return None
        i = int(sel[0])
        return Contract(strike, is_call, expiry, i, uni.syms[i])

    def _iv(self, c: Contract, q: Quote, f: float, t: float) -> float:
        if q.model:
            from kitequant.options.sim import skew_iv

            return skew_iv(self.quotes.iv_mult * self.quotes.vix() / 100.0, f, c.strike, t)
        iv = implied_vol(
            np.array([q.mid]),
            np.array([f]),
            np.array([c.strike]),
            np.array([t]),
            R,
            np.array([c.is_call]),
        )[0]
        return float(iv) if iv == iv and iv > 0 else 0.15

    def plan_buy(
        self,
        ts: float,
        day: date,
        direction: int,
        h: int,
        e: float,
        sg: float,
        expiry: float,
        force: bool = False,
    ) -> Plan:
        cfg = self.cfg
        f = self.rules.px
        atm = round(f / cfg.step) * cfg.step
        best: Plan | None = None
        reasons = []
        for n in cfg.otm_steps:
            k = atm + direction * n * cfg.step
            c = self._contract(k, direction > 0, expiry)
            if c is None:
                continue
            q = self.quotes.quote(c, ts)
            if q is None or not self.fills.spread_ok(q):
                reasons.append(f"{k:.0f}: no quote / spread too wide")
                continue
            t = trading_years(ts, expiry)
            iv = self._iv(c, q, f, t)
            th = trading_years(ts + h, expiry, floor_min=1.0)
            fut = _px(np.array([f + e + sg, f + e - sg]), k, th, iv, c.is_call)
            m_now = float(_px(np.array([f]), k, t, iv, c.is_call)[0])
            gain = float(fut.mean()) - m_now  # model-consistent expected change of the mid
            charges = self.fills.round_trip_charges(q.ask, LOT, day)
            edge = gain * LOT - q.spread * LOT - charges
            d = abs(b76_delta(f, k, t, iv, c.is_call))
            rc = self.risk.cfg
            a1 = self.rules.atr1 if self.rules.atr1 == self.rules.atr1 else 0.0
            gap = d * a1 * (rc.gap_atr_minute if self.quotes.model else rc.gap_atr_tick)
            stop = d * cfg.stop_k * sg
            stop = min(stop, self.risk.max_stop_pts(q.ask, charges, gap))
            if stop < d * cfg.min_stop_k * sg or stop <= 0:
                reasons.append(f"{k:.0f}: room only allows a {stop:.1f}-pt stop (noise)")
                continue
            target = d * (abs(e) + cfg.target_k * sg)
            p = Plan(
                "buy",
                direction,
                h,
                e,
                sg,
                edge,
                c,
                entry_ref=q.ask,
                stop_pts=round(stop, 2),
                target_pts=round(target, 2),
                delta=round(d, 3),
                gap_pts=round(gap, 2),
            )
            if force or edge > cfg.margin_rs:
                if best is None or p.edge_rs > best.edge_rs:
                    best = p
            else:
                reasons.append(f"{k:.0f}: edge Rs {edge:+.0f} < margin {cfg.margin_rs:.0f}")
        return best or Plan("none", direction, h, e, sg, why="; ".join(reasons[:3]))

    def plan_credit(self, ts: float, day: date, bias: int, expiry: float, regime: int) -> Plan:
        cfg = self.cfg
        if not cfg.credit_on or regime != CALM or not bias:
            return Plan("none", why="credit: needs calm regime + Pro bias")
        f = self.rules.px
        is_call = bias < 0  # bias up -> sell puts below
        out = -1 if bias > 0 else 1
        atm = round(f / cfg.step) * cfg.step
        t = trading_years(ts, expiry)
        hold = min(cfg.credit_hold_s, max(self.rules.cfg.flat_by - sod(ts), 0.0))
        th = trading_years(ts + hold, expiry, floor_min=1.0)
        best: Plan | None = None
        for n in range(0, 8):
            k1 = atm + out * n * cfg.step
            k2 = k1 + out * cfg.credit_width_steps * cfg.step
            c1, c2 = self._contract(k1, is_call, expiry), self._contract(k2, is_call, expiry)
            if c1 is None or c2 is None:
                continue
            q1, q2 = self.quotes.quote(c1, ts), self.quotes.quote(c2, ts)
            if (
                q1 is None
                or q2 is None
                or not (self.fills.spread_ok(q1) and self.fills.spread_ok(q2))
            ):
                continue
            iv1, iv2 = self._iv(c1, q1, f, t), self._iv(c2, q2, f, t)
            d1 = abs(b76_delta(f, k1, t, iv1, is_call))
            if d1 > cfg.credit_delta + 0.1:
                continue
            credit = q1.bid - q2.ask
            if credit <= 0.5:
                continue
            v_end = float(
                _px(np.array([f]), k1, th, iv1, is_call)[0]
                - _px(np.array([f]), k2, th, iv2, is_call)[0]
            )
            charges = 2 * (
                self.fills.charges(Side.SELL, LOT, q1.bid, day)
                + self.fills.charges(Side.BUY, LOT, q2.ask, day)
            )
            edge = (credit - v_end) * LOT - (q1.spread + q2.spread) * LOT * 0.5 - charges
            width = abs(k2 - k1)
            p = Plan(
                "credit",
                bias,
                int(hold),
                0.0,
                0.0,
                edge,
                c1,
                c2,
                credit,
                width=width,
                credit=round(credit, 2),
                delta=round(d1, 3),
            )
            if edge > cfg.margin_rs and (
                best is None or abs(d1 - cfg.credit_delta) < abs(best.delta - cfg.credit_delta)
            ):
                best = p
        return best or Plan("none", why="credit: no spread with edge after cost")

    # ------------------------------------------------------------- decide
    def decide(self, ts: float, day: date, regime: int, eligible: bool) -> Plan:
        """Called only when hard time/risk gates allow an entry; returns the plan (or none)."""
        expiry = self._expiry(ts) if not self.quotes.model else self.model_expiry
        if expiry != expiry:
            return Plan("none", why="no option expiry")
        if self.random_p > 0:
            return self._random(ts, day, expiry)
        best: Plan | None = None
        why = []
        for h in self.cfg.horizons:
            e, sg = self.exp.get(h, 0.0), self.sig.get(h, math.nan)
            if sg != sg or sg <= 0:
                continue
            if abs(e) / sg < self.cfg.credit_neutral:
                continue
            d = 1 if e > 0 else -1
            gates = self.rules.gates(ts, d, self.stale_s)
            if gates:
                why.append(f"h{h} {'UP' if d > 0 else 'DOWN'}: {gates[0]}")
                continue
            p = self.plan_buy(ts, day, d, h, e, sg, expiry)
            if p.action == "buy" and (
                best is None or p.edge_rs / math.sqrt(h) > best.edge_rs / math.sqrt(best.horizon)
            ):
                best = p
            elif p.why:
                why.append(f"h{h}: {p.why}")
        if best is not None:
            best.contrib = self.contrib(best.horizon)
            return best
        e900, s900 = self.exp.get(900, 0.0), self.sig.get(900, math.nan)
        if s900 == s900 and s900 > 0 and abs(e900) / s900 < self.cfg.credit_neutral:
            bias = self.rules.pro_bias
            g = self.rules.gates(ts, bias or 1, self.stale_s)
            if bias and not g:
                p = self.plan_credit(ts, day, bias, expiry, regime)
                if p.action == "credit":
                    return p
                why.append(p.why)
        return Plan("none", why=" | ".join(why[:3]) or "no expected edge")

    def _random(self, ts: float, day: date, expiry: float) -> Plan:
        if self.rng.random() >= self.random_p:
            return Plan("none", why="random: no draw")
        d = 1 if self.rng.random() < 0.5 else -1
        h = int(self.rng.choice(self.cfg.horizons))
        sg = self.sig.get(h, math.nan)
        if sg != sg or sg <= 0:
            return Plan("none", why="random: no sigma")
        gates = self.rules.gates(ts, d, self.stale_s)
        if gates:
            return Plan("none", why=f"random: {gates[0]}")
        p = self.plan_buy(ts, day, d, h, d * 0.1 * sg, sg, expiry, force=True)
        if p.action == "buy":
            p.why = "random baseline"
        return p

    stale_s: float = 5.0
    model_expiry: float = math.nan
