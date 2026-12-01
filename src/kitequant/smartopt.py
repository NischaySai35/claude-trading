"""Smart multi-factor 0DTE NIFTY option PAPER trader (`kq smart`).

Built after trade 1 on 2026-11-23 (docs/14). The simple `kq fast` trader looks only at
"did NIFTY close outside the opening range". This one scores every minute from many inputs and
only trades when they agree and the setup is not a known trap.

Direction factors (each -1..+1, + = bullish):
  orb       position vs the 09:15-09:30 opening range
  trend     EMA9 vs EMA21 on 1-minute NIFTY
  momentum  last-5-minute move in ATR units
  session   price vs the session average price (TWAP)
  oi        options positioning: PCR(OI) and room to the call/put OI walls
  flow      ATM call premium change vs ATM put premium change (option buyers' pressure)
  maxpain   expiry-day pull toward max pain (after 12:00 only)
Weights: start at PRIOR and adapt online. Each minute's factors are scored against the NIFTY
move 5 minutes later (an exponentially weighted information coefficient), so factors that
are working today get more weight. Bounded to 0.2x-2.5x of the prior.

Trap gates (lessons H1-H4 from docs/14):
  H1 chasing    skip if price is > max_extension ATR from its 21-min average, or the last
                5 minutes were a climax bar
  H4 chop       skip if price crossed its 21-min average too often in the last 30 minutes
  spread        skip strikes whose bid/ask spread is too wide
  late / VIX    a higher score is needed after 13:30 or if India VIX jumps
Option choice: greeks from Black-76 with the live IV. Picks the strike nearest the target delta
that fits the capital.
Exits (H3): the stop is on the INDEX (ATR-based, delta+gamma converted to premium), not a fixed
premium %. A hard premium stop is kept at the risk cap. Target = rr x risk. After +1R the
stop trails to breakeven. Exits early on no follow-through, plus a time stop and a 15:00 flatten.
PAPER ONLY. No orders are sent.
"""
# REUSE-CHECKED: smart options|multi-factor across repo -> extends fastopt.FastOptionsTrader
# (bookkeeping, fills, charges, status); options/pricing (Black-76, IV); options/chain.summarise

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from kitequant.core.types import Bar, Side
from kitequant.fastopt import FastConfig, FastOptionsTrader, OpenPos
from kitequant.options.chain import RISK_FREE, OptionQuote, summarise, years_to_expiry
from kitequant.options.pricing import black76, implied_vol

PRIOR: dict[str, float] = {
    "orb": 0.20,
    "trend": 0.18,
    "momentum": 0.14,
    "session": 0.10,
    "oi": 0.12,
    "flow": 0.16,
    "maxpain": 0.10,
    "oi_flow": 0.10,  # fresh put writing (bullish) vs call writing (bearish) near ATM
    "iv_trend": 0.08,  # ATM IV rising = fear building (bearish)
    "bank": 0.12,  # Bank NIFTY (~35% of NIFTY) confirming the move
    "levels": 0.08,  # room to yesterday's high/low/close and round 100s
    "futoi": 0.10,  # futures OI build-up: long build-up / short covering / short build-up
    "vwap": 0.10,  # futures price vs its volume-weighted average price (the index has no volume)
    "breadth": 0.12,  # the 50 NIFTY stocks: share above their open + top-10 heavyweight push
    "global": 0.06,  # overnight US close, VIX, crude, USD/INR (pre-open, constant for the day)
    "fii": 0.06,  # FII index-futures positioning from NSE participant OI (previous day)
}
HEAVY = (
    "HDFCBANK",
    "RELIANCE",
    "ICICIBANK",
    "INFY",
    "BHARTIARTL",
    "LT",
    "ITC",
    "TCS",
    "AXISBANK",
    "SBIN",
)
BANK_SYMBOL = "BANKNIFTY-IDX"
BANK_TOKEN = 260105  # NSE: NIFTY BANK index


@dataclass(frozen=True)
class SmartConfig(FastConfig):
    threshold: float = 0.55  # 23 Nov: 0.40 lost ~10x more in 2023-26 model replays
    late_extra: float = 0.15
    late_after: time = time(13, 30)
    vix_jump: float = 0.08  # VIX up this much from the open -> stricter
    max_extension: float = 2.5  # |close - EMA21| in ATR5 units (H1)
    climax_bar: float = 3.0  # last-5-minute range in ATR5 units (H1)
    max_chop: int = 8  # EMA21 crossings in the last 30 minutes (H4)
    max_spread_pct: float = 0.05
    target_delta: float = 0.50
    stop_atr: float = 1.2  # index stop distance in ATR5 units (H3)
    min_stop_atr: float = 0.7  # never a stop tighter than normal noise
    rr: float = 2.0
    cooldown_min: int = 10
    learn_horizon: int = 5  # minutes ahead each factor is scored against
    learn_alpha: float = 0.1
    lock_frac: float = 0.5  # after +1R never give back more than this share of peak profit
    day_lock_from: float = 2000.0  # day profit level that arms the day profit lock
    day_lock_frac: float = 0.5  # stop for the day if day P&L falls below this x its peak
    rearm_day_lock: bool = False  # on restart, measure the day peak from the current P&L
    name: str = "balanced"  # persona label (brain lab)
    min_agree: int = 0  # deep thinker: at least this many signals must point the same way
    contrarian: bool = False  # fade over-stretched moves instead of following them
    open_guard_until: time = time(9, 45)  # no entries in the opening whipsaw (replay 23 Nov)
    reversal_gate: float = 2.5  # block if a recent 1-min bar this big went AGAINST the trade
    stretch_move: float = 2.0  # contrarian: 15-min move in session-ATR units to call "stretched"
    weights_file: str = ""  # learned weights persisted across days (empty = off)
    room_check: bool = True  # H6: skip if an OI wall / key level blocks the planned move
    room_frac: float = 0.6  # ...when the room to it is below this share of the aim
    core_agree: bool = True  # H7: at least one of orb / trend / session must agree
    vehicle: str = "single"  # "spread": buy the chosen strike, sell one spread_steps further OTM
    spread_steps: int = 3  # short leg distance in strikes (3 x 50 = 150 NIFTY pts)
    # "credit": SELL a protected spread in the predicted direction (bullish -> sell a put
    # spread). Time decay works FOR us; max loss = width - credit. (2026-11-23 pivot.)
    credit_delta: float = 0.35  # |delta| of the sold leg
    credit_take: float = 0.7  # take profit after keeping this share of the credit
    min_credit: float = 5.0  # points
    # 25 Nov "range seller": trade only when the brain sees NO direction (|score| <= this) and
    # sell the far-OTM spread on the Pro-bias side (sideways or with-bias move = profit).
    neutral_max: float = 0.0  # 0 = off
    credit_stop: str = "strike"  # "strike": exit only if NIFTY breaches the sold strike
    # (sellers need room + time); "atr": the buyer-style tight ATR stop (failed: -292/trade)
    daily_ctx_on: bool = False  # 23 Nov: hand-weighted FII/global cost -26k (ML uses them)
    # 24 Nov (docs/19): when the Pro-positioning swing signal is active (issued in the last 5
    # trading days), only trade in its direction. 2015-26 replay: either-side scalping
    # -23.5k/yr, against the bias -22.8k/yr, with the bias +0.9k to +4.4k/yr.
    pro_gate: bool = True
    # 24 Nov user rules, as % of capital so they scale with the budget: the day profit lock arms
    # at day_aim_pct (5%) and then protects max(day_floor_pct, day_lock_frac x peak); every
    # trade's risk is capped to what is LEFT before the daily loss cap (daily_loss_pct).
    day_aim_pct: float = 0.0  # 0 = use the absolute day_lock_from
    day_floor_pct: float = 0.04
    score_mode: str = "factors"  # "ml": score = P(up) - P(down) from the walk-forward model


@dataclass
class SmartPos(OpenPos):
    index_entry: float = 0.0
    index_stop: float = 0.0
    loss_prem: float = 0.0  # 1R in premium points
    hard_stop: float = 0.0
    delta: float = 0.0
    gamma: float = 0.0
    iv: float = 0.0
    trailed: bool = False
    why: str = ""
    peak_bid: float = 0.0
    best_index: float = 0.0
    short_symbol: str = ""  # debit spread: the sold, further-OTM leg
    wing_symbol: str = ""  # credit spread: the bought protective wing (symbol = sold leg)
    credit: bool = False
    width: float = 0.0  # spread width in points (max value of the spread)


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


@dataclass
class SmartOptionsTrader(FastOptionsTrader):
    cfg: SmartConfig  # type: ignore[assignment]
    expiry: date | None = None
    warming: bool = False
    closes: deque[float] = field(default_factory=lambda: deque(maxlen=400))
    highs: deque[float] = field(default_factory=lambda: deque(maxlen=400))
    lows: deque[float] = field(default_factory=lambda: deque(maxlen=400))
    trs: deque[float] = field(default_factory=lambda: deque(maxlen=14))
    tr_all: deque[float] = field(default_factory=lambda: deque(maxlen=400))
    side_hist: deque[int] = field(default_factory=lambda: deque(maxlen=30))
    ema9: float = 0.0
    ema21: float = 0.0
    twap_sum: float = 0.0
    twap_n: int = 0
    orb_hi: float = float("-inf")  # fixed opening range (the parent's or_hi/or_lo extend)
    orb_lo: float = float("inf")
    prem_hist: deque[dict[str, float]] = field(default_factory=lambda: deque(maxlen=30))
    chain: dict[str, float] | None = None
    vix: float | None = None
    vix_open: float | None = None
    ic: dict[str, float] = field(default_factory=lambda: dict.fromkeys(PRIOR, 0.0))
    pending: deque[tuple[dict[str, float], float, float]] = field(
        default_factory=lambda: deque(maxlen=60)
    )
    last_exit: datetime | None = None
    last_decision: dict[str, Any] = field(default_factory=dict)
    bank_last: float = 0.0
    bank_by_min: dict[str, float] = field(default_factory=dict)
    bank_series: deque[float] = field(default_factory=lambda: deque(maxlen=60))
    oi_hist: deque[tuple[datetime, float, float]] = field(default_factory=lambda: deque(maxlen=40))
    iv_hist: deque[float] = field(default_factory=lambda: deque(maxlen=30))
    levels: list[float] = field(default_factory=list)
    peak_day: float = 0.0
    daily_ctx: dict[str, float] = field(default_factory=dict)
    pro_bias: int = 0  # +1 calls only, -1 puts only, 0 no Pro signal active (set pre-open)
    ext_score: dict[datetime, float] = field(default_factory=dict)  # ml persona, naive minute
    fut_px: float = 0.0
    fut_oi: float = 0.0
    fut_pv: float = 0.0
    fut_v: float = 0.0
    fut_last_vol: float = 0.0
    fut_hist: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=40))
    stk_last: dict[str, float] = field(default_factory=dict)
    stk_open: dict[str, float] = field(default_factory=dict)
    heavy_hist: deque[float] = field(default_factory=lambda: deque(maxlen=30))
    bars_open: deque[float] = field(default_factory=lambda: deque(maxlen=400))

    # ------------------------------------------------------------ indicators
    @property
    def atr1(self) -> float:
        return sum(self.trs) / len(self.trs) if self.trs else 0.0

    @property
    def atr5(self) -> float:
        return self.atr1 * math.sqrt(5)

    @property
    def base5(self) -> float:
        """Session-median 1-min range x sqrt(5): a volatility yardstick one burst cannot inflate
        (used by the chase/climax gates; ATR inflates during the very move we must not chase)."""
        if not self.tr_all:
            return 0.0
        xs = sorted(self.tr_all)
        return xs[len(xs) // 2] * math.sqrt(5)

    def weights(self) -> dict[str, float]:
        raw = {k: p * _clip(1 + 3 * self.ic[k], 0.2, 2.5) for k, p in PRIOR.items()}
        s = sum(raw.values())
        return {k: v / s for k, v in raw.items()}

    def _update_indicators(self, bar: Bar) -> None:
        prev = self.closes[-1] if self.closes else bar.open
        tr = max(bar.high - bar.low, abs(bar.high - prev), abs(bar.low - prev))
        self.trs.append(tr)
        self.tr_all.append(tr)
        self.closes.append(bar.close)
        self.highs.append(bar.high)
        self.lows.append(bar.low)
        if self.ema9 == 0.0:
            self.ema9 = self.ema21 = bar.close
        self.ema9 += (bar.close - self.ema9) * 2 / 10
        self.ema21 += (bar.close - self.ema21) * 2 / 22
        self.twap_sum += (bar.high + bar.low + bar.close) / 3
        self.twap_n += 1
        self.side_hist.append(1 if bar.close >= self.ema21 else -1)

    def _mid(self, sym: str | None) -> float | None:
        q = self.quotes.get(sym) if sym else None
        if q is None:
            return None
        if q.bid and q.ask:
            return (q.bid + q.ask) / 2
        return q.ltp or None

    def _snapshot_premiums(self, spot: float) -> None:
        atm = round(spot / self.cfg.step) * self.cfg.step
        snap: dict[str, float] = {}
        for k in (atm - self.cfg.step, atm, atm + self.cfg.step):
            for call in (True, False):
                m = self._mid(self.option_symbol(k, call))
                if m:
                    snap[f"{k:.0f}{'C' if call else 'P'}"] = m
        self.prem_hist.append(snap)
        ivs = []
        t = years_to_expiry(self.expiry or self._now_dt.date(), self._now_dt)
        for call in (True, False):
            m = snap.get(f"{atm:.0f}{'C' if call else 'P'}")
            if m:
                iv = implied_vol(m, spot, atm, t, RISK_FREE, call)
                if iv:
                    ivs.append(iv)
        if ivs:
            self.iv_hist.append(sum(ivs) / len(ivs))

    # --------------------------------------------------------------- factors
    def factors(self, c: float) -> dict[str, float] | None:
        a5 = self.atr5
        if a5 <= 0 or len(self.closes) < 21 or self.orb_hi == float("-inf"):
            return None
        hi, lo = self.orb_hi, self.orb_lo
        mid, half = (hi + lo) / 2, max((hi - lo) / 2, a5 * 0.5)
        if c > hi:
            orb = min(1.0, 0.5 + (c - hi) / (2 * a5))
        elif c < lo:
            orb = max(-1.0, -0.5 - (lo - c) / (2 * a5))
        else:
            orb = 0.5 * (c - mid) / half
        f = {
            "orb": orb,
            "trend": math.tanh((self.ema9 - self.ema21) / (0.5 * a5)),
            "momentum": math.tanh((c - self.closes[-6]) / a5) if len(self.closes) > 6 else 0.0,
            "session": math.tanh((c - self.twap_sum / self.twap_n) / a5) if self.twap_n else 0.0,
            "oi": 0.0,
            "flow": 0.0,
            "maxpain": 0.0,
            "oi_flow": 0.0,
            "iv_trend": 0.0,
            "bank": 0.0,
            "levels": 0.0,
            "futoi": 0.0,
            "vwap": 0.0,
            "breadth": 0.0,
            "global": float(self.daily_ctx.get("global", 0.0)),
            "fii": float(self.daily_ctx.get("fii", 0.0)),
        }
        if len(self.fut_hist) > 15 and self.fut_hist[-16][1] > 0:
            p0, oi0 = self.fut_hist[-16]
            p1, oi1 = self.fut_hist[-1]
            dp = math.tanh((p1 - p0) / a5)
            doi = math.tanh((oi1 / oi0 - 1) / 0.01)  # 1% OI change in 15 min is big
            # +P +OI long build-up (+1) | +P -OI short covering (+0.5)
            # -P +OI short build-up (-1) | -P -OI long unwinding (-0.5)
            f["futoi"] = dp * (0.75 + 0.25 * doi)  # OI rising strengthens either direction
        if self.fut_v > 0 and self.fut_px:
            f["vwap"] = math.tanh((self.fut_px - self.fut_pv / self.fut_v) / a5)
        if len(self.stk_last) >= 25:
            up = [s for s, px in self.stk_last.items() if px > self.stk_open.get(s, px)]
            adv = len(up) / len(self.stk_last)
            heavy = 0.0
            if len(self.heavy_hist) > 5 and self.heavy_hist[-6]:
                heavy = math.tanh((self.heavy_hist[-1] / self.heavy_hist[-6] - 1) / 0.001)
            f["breadth"] = 0.5 * (2 * adv - 1) + 0.5 * heavy
        if len(self.bank_series) > 5 and self.bank_series[-6] > 0:
            r = self.bank_series[-1] / self.bank_series[-6] - 1
            f["bank"] = math.tanh(r / 0.0015)
        if len(self.oi_hist) >= 2:
            ts_now, ce_now, pe_now = self.oi_hist[-1]
            old = next(
                (h for h in self.oi_hist if ts_now - h[0] <= timedelta(minutes=12)), self.oi_hist[0]
            )
            d_ce, d_pe = ce_now - old[1], pe_now - old[2]
            scale = 0.01 * (ce_now + pe_now) + 1.0
            f["oi_flow"] = math.tanh((d_pe - d_ce) / scale)
        if len(self.iv_hist) > 10:
            f["iv_trend"] = -math.tanh((self.iv_hist[-1] - self.iv_hist[-11]) / 0.02)
        lv = [*self.levels, math.floor(c / 100) * 100, math.ceil(c / 100) * 100]
        above = [x for x in lv if x > c + 1]
        below = [x for x in lv if x < c - 1]
        if above and below:
            up, dn = min(above) - c, c - max(below)
            f["levels"] = (up - dn) / (up + dn + a5)
        if self.chain:
            pcr = _clip((self.chain["pcr"] - 1.0) / 0.4)
            up = max(self.chain["call_wall"] - c, 0.0)
            dn = max(c - self.chain["put_wall"], 0.0)
            f["oi"] = 0.5 * pcr + 0.5 * (up - dn) / (up + dn + a5)
            if self.expiry is not None and self.closes and self._now_t >= time(12, 0):
                f["maxpain"] = math.tanh((self.chain["max_pain"] - c) / (3 * a5))
        if len(self.prem_hist) > 5:
            atm = round(c / self.cfg.step) * self.cfg.step
            now, then = self.prem_hist[-1], self.prem_hist[-6]
            kc, kp = f"{atm:.0f}C", f"{atm:.0f}P"
            if kc in now and kc in then and kp in now and kp in then:
                rce, rpe = now[kc] / then[kc] - 1, now[kp] / then[kp] - 1
                f["flow"] = math.tanh((rce - rpe) / 0.3)
        return {k: round(v, 3) for k, v in f.items()}

    _now_t: time = time(9, 15)
    _now_dt: datetime = datetime(2000, 1, 1)

    def _learn(self, f: dict[str, float], c: float) -> None:
        self.pending.append((f, c, self.atr5))
        h = self.cfg.learn_horizon
        if len(self.pending) > h:
            f0, c0, a0 = self.pending[-1 - h]
            r = math.tanh((c - c0) / a0) if a0 > 0 else 0.0
            al = self.cfg.learn_alpha
            for k in self.ic:
                self.ic[k] = (1 - al) * self.ic[k] + al * f0[k] * r

    def _blocked(self, c: float, now: datetime, score: float) -> list[str]:
        cfg, why = self.cfg, []
        a5 = max(self.base5, 1e-9)
        thr = cfg.threshold + (cfg.late_extra if now.time() >= cfg.late_after else 0.0)
        if self.vix and self.vix_open and self.vix / self.vix_open - 1 > cfg.vix_jump:
            thr += 0.10
            why.append(f"VIX jumped {self.vix / self.vix_open - 1:.0%} (stricter)")
        if cfg.neutral_max:
            if abs(score) > cfg.neutral_max:
                why.append(f"range seller: score {score:+.2f} shows a direction (needs |s| <= "
                           f"{cfg.neutral_max:.2f})")
            if not self.pro_bias:
                why.append("range seller: no Pro bias to pick the safe side")
        elif abs(score) < thr:
            why.append(f"score {score:+.2f} below the {thr:.2f} needed")
        ext = abs(c - self.ema21) / a5
        if ext > cfg.max_extension:
            why.append(f"chasing: price {ext:.1f} ATR from its 21-min average (H1)")
        rng5 = (max(list(self.highs)[-5:]) - min(list(self.lows)[-5:])) / a5
        if rng5 > cfg.climax_bar:
            why.append(f"climax: last 5 min moved {rng5:.1f} ATR (H1)")
        crosses = sum(
            1
            for a, b in zip(list(self.side_hist), list(self.side_hist)[1:], strict=False)
            if a != b
        )
        if crosses > cfg.max_chop:
            why.append(f"choppy: {crosses} crossings of the 21-min average in 30 min (H4)")
        if self.pos is not None:
            why.append("already in a trade")
        if self.halted:
            why.append("halted for the day")
        if len(self.trades) >= cfg.max_trades:
            why.append("max trades used")
        if not (cfg.entry_start <= now.time() <= cfg.entry_end):
            why.append("outside the entry window")
        if self.last_exit and now - self.last_exit < timedelta(minutes=cfg.cooldown_min):
            why.append("cooldown after the last exit")
        if self.kill_switch():
            why.append("kill switch")
        if self.warming:
            why.append("warming up on history")
        if now.time() < cfg.open_guard_until:
            why.append(f"opening guard until {cfg.open_guard_until:%H:%M} (whipsaw zone)")
        b1 = a5 / math.sqrt(5)
        sgn_t = 1 if score > 0 else -1
        if cfg.neutral_max and self.pro_bias:
            sgn_t = self.pro_bias
        if cfg.contrarian:
            sgn_t = -sgn_t
        for o, c_ in list(zip(list(self.bars_open)[-3:], list(self.closes)[-3:], strict=False)):
            if (c_ - o) * sgn_t < 0 and abs(c_ - o) > cfg.reversal_gate * b1:
                why.append(f"whipsaw: a {abs(c_ - o):.0f}-pt bar just went against this trade")
                break
        if cfg.pro_gate and self.pro_bias and sgn_t != self.pro_bias:
            why.append(f"against the Pro-positioning bias ({'UP' if self.pro_bias > 0 else 'DOWN'};"
                       " docs/19)")
        if cfg.core_agree and self._last_f and not cfg.contrarian and not cfg.neutral_max:
            sg = 1 if score > 0 else -1
            if not any(self._last_f.get(k, 0) * sg > 0.2 for k in ("orb", "trend", "session")):
                why.append("core: none of range/trend/session agrees (H7)")
        if cfg.min_agree and self._last_f:
            sgn = 1 if score > 0 else -1
            agree = sum(1 for v in self._last_f.values() if v * sgn > 0.1)
            if agree < cfg.min_agree:
                why.append(f"only {agree} signals agree (needs {cfg.min_agree})")
        return why

    def _lock_from(self) -> float:
        cfg = self.cfg
        return cfg.capital * cfg.day_aim_pct if cfg.day_aim_pct else cfg.day_lock_from

    def _day_floor(self) -> float:
        """The day P&L the brain must never go below: -daily loss cap, or once the day has
        reached the aim, the locked profit floor."""
        cfg = self.cfg
        if self.peak_day >= self._lock_from():
            keep = cfg.day_lock_frac * self.peak_day
            return max(keep, cfg.capital * cfg.day_floor_pct) if cfg.day_aim_pct else keep
        return -cfg.capital * cfg.daily_loss_pct

    _last_f: dict[str, float] | None = None
    _armed: tuple[int, int] | None = None

    # ---------------------------------------------------------------- inputs
    def on_future_tick(self, px: float, oi: float | None, cum_vol: float) -> None:
        if self.fut_last_vol and cum_vol > self.fut_last_vol:
            dv = cum_vol - self.fut_last_vol
            self.fut_pv += px * dv
            self.fut_v += dv
        self.fut_last_vol = cum_vol or self.fut_last_vol
        self.fut_px = px
        if oi:
            self.fut_oi = oi

    def on_stock_tick(self, sym: str, px: float, day_open: float | None = None) -> None:
        self.stk_last[sym] = px
        if day_open:
            self.stk_open[sym] = day_open
        elif sym not in self.stk_open:
            self.stk_open[sym] = px

    def save_weights(self) -> None:
        if self.cfg.weights_file:
            Path(self.cfg.weights_file).parent.mkdir(parents=True, exist_ok=True)
            Path(self.cfg.weights_file).write_text(json.dumps(self.ic, indent=1), "utf-8")

    def load_weights(self) -> bool:
        f = Path(self.cfg.weights_file) if self.cfg.weights_file else None
        if f is None or not f.exists():
            return False
        saved = json.loads(f.read_text("utf-8"))
        for k in self.ic:
            self.ic[k] = 0.5 * float(saved.get(k, 0.0))  # carry half: yesterday is a hint
        return True

    def on_bank_tick(self, px: float) -> None:
        self.bank_last = px

    def on_index_tick(self, px: float, now: datetime) -> None:
        self.last_index = px
        if self.pos is not None:
            self._manage(now)

    def on_index_bar(self, bar: Bar) -> None:
        now = bar.end
        self._now_t = now.time()
        self._now_dt = now
        self.last_index = bar.close
        bank = self.bank_by_min.get(f"{bar.ts:%H:%M}") if self.warming else self.bank_last
        if bank:
            self.bank_series.append(bank)
        if self.fut_px:
            self.fut_hist.append((self.fut_px, self.fut_oi))
        hv = [
            self.stk_last[h] / self.stk_open[h]
            for h in HEAVY
            if h in self.stk_last and self.stk_open.get(h)
        ]
        if hv:
            self.heavy_hist.append(sum(hv) / len(hv))
        self.bars_open.append(bar.open)
        self._update_indicators(bar)
        if bar.ts.time() < self.cfg.entry_start:
            self.orb_hi, self.orb_lo = max(self.orb_hi, bar.high), min(self.orb_lo, bar.low)
            self.or_hi, self.or_lo = self.orb_hi, self.orb_lo
            return
        if not self.warming:
            self.on_time(now)
            self._snapshot_premiums(bar.close)
        f = self.factors(bar.close)
        if f is None:
            return
        self._learn(f, bar.close)
        w = self.weights()
        score = round(sum(w[k] * f[k] for k in f), 3)
        if self.cfg.score_mode == "ml":
            score = round(self.ext_score.get(bar.ts.replace(tzinfo=None), 0.0), 3)
        self._last_f = f
        blocked = self._blocked(bar.close, now, score)
        go_call = score > 0
        if self.cfg.neutral_max and self.pro_bias:
            go_call = self.pro_bias > 0
        if self.cfg.contrarian:  # fade a stretched 15-min move once a reversal bar appears
            base = max(self.base5, 1e-9)
            move = bar.close - self.closes[-16] if len(self.closes) > 16 else 0.0
            if abs(move) / base > self.cfg.stretch_move:
                self._armed = (len(self.closes) + 5, 1 if move > 0 else -1)
            armed = self._armed is not None and len(self.closes) <= self._armed[0]
            mdir = self._armed[1] if armed and self._armed else (1 if move > 0 else -1)
            reversal = (bar.close - bar.open) * mdir < 0 and abs(bar.close - bar.open) > 0.3 * (
                base / math.sqrt(5)
            )
            blocked = [
                b for b in blocked if not b.startswith(("chasing", "climax", "score", "core"))
            ]
            if not (armed and reversal):
                blocked.append(
                    f"contrarian: needs a stretched move ({abs(move) / base:.1f}/"
                    f"{self.cfg.stretch_move} ATR, armed={armed}) then a reversal bar"
                )
            go_call = mdir < 0
        self.last_decision = {
            "ts": now.isoformat(),
            "nifty": bar.close,
            "score": score,
            "direction": "CALL" if score > 0 else "PUT",
            "factors": f,
            "weights": {k: round(v, 3) for k, v in w.items()},
            "blocked": blocked,
            "atr5": round(self.atr5, 1),
            "ema21": round(self.ema21, 1),
            "chain": self.chain,
            "vix": self.vix,
            "levels": self.levels,
            "bank": self.bank_series[-1] if self.bank_series else None,
        }
        if not self.warming:
            self._log_decision()
        if not blocked:
            self._enter_smart(go_call, bar.close, now, f, w, score)

    def _log_decision(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        day = self.last_decision["ts"][:10]
        with (self.log_dir / f"decisions-{day}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(self.last_decision, default=str) + "\n")

    def update_chain(self, qs: list[OptionQuote], now: datetime) -> None:
        """OI snapshot -> PCR / walls / max pain + near-ATM OI history (live poll or replay)."""
        if not qs:
            return
        spot = self.last_index or qs[0].strike
        s = summarise("NIFTY", self.expiry or now.date(), spot, qs)
        atm = round(spot / self.cfg.step) * self.cfg.step
        near = [q for q in qs if abs(q.strike - atm) <= 3 * self.cfg.step]
        self.oi_hist.append(
            (now, sum(q.oi for q in near if q.call), sum(q.oi for q in near if not q.call))
        )
        self.chain = {
            "pcr": round(s.pcr_oi, 3),
            "call_wall": s.call_wall,
            "put_wall": s.put_wall,
            "max_pain": s.max_pain,
        }

    def poll(self, kite: Any, symbols: dict[tuple[float, bool], str], now: datetime) -> None:
        """Slow data (every ~90 s): option OI -> PCR / walls / max pain, and India VIX."""
        try:
            keys = {f"NFO:{s}": (k, c) for (k, c), s in symbols.items()}
            raw = kite.quote(list(keys))
            qs = [
                OptionQuote(
                    k,
                    c,
                    float(raw[key].get("last_price") or 0.0),
                    float(raw[key].get("oi") or 0.0),
                    float(raw[key].get("volume") or 0.0),
                    None,
                )
                for key, (k, c) in keys.items()
                if key in raw
            ]
            self.update_chain(qs, now)
        except Exception as exc:  # slow data is optional; never crash the trader
            self._note(now, f"chain poll failed: {exc}")
        try:
            v = float(kite.ltp(["NSE:INDIA VIX"])["NSE:INDIA VIX"]["last_price"])
            self.vix = v
            if self.vix_open is None:
                q = kite.quote(["NSE:INDIA VIX"])["NSE:INDIA VIX"]
                self.vix_open = float((q.get("ohlc") or {}).get("open") or v) or v
        except Exception as exc:
            self._note(now, f"VIX poll failed: {exc}")

    # ----------------------------------------------------------------- logic
    def _enter_smart(
        self,
        call: bool,
        spot: float,
        now: datetime,
        f: dict[str, float],
        w: dict[str, float],
        score: float,
    ) -> None:
        if self.cfg.vehicle == "credit":
            self._enter_credit(call, spot, now, f, w, score)
            return
        cfg = self.cfg
        t = years_to_expiry(self.expiry or now.date(), now)
        atm = round(spot / cfg.step) * cfg.step
        sgn = 1 if call else -1
        best: tuple[float, float, str, float, Any, float] | None = None
        for n in range(-1, cfg.max_otm_steps + 1):  # 1 ITM .. N OTM
            k = atm + sgn * n * cfg.step
            sym = self.option_symbol(k, call)
            q = self.quotes.get(sym) if sym else None
            if sym is None or q is None or q.ltp <= 0 or (now - q.ts).total_seconds() > 120:
                continue
            if q.bid and q.ask and (q.ask - q.bid) / ((q.ask + q.bid) / 2) > cfg.max_spread_pct:
                continue
            px = self._buy_px(q)
            eff = px
            if cfg.vehicle == "spread":
                q2 = self.quotes.get(
                    self.option_symbol(k + sgn * cfg.spread_steps * cfg.step, call) or ""
                )
                if q2 is None or (now - q2.ts).total_seconds() > 120:
                    continue
                eff = px - self._sell_px(q2)
                if eff <= 0.5:
                    continue
            if eff * self.lot > cfg.capital * 0.95 or px < cfg.min_premium:
                continue
            mid = self._mid(sym) or px
            iv = implied_vol(mid, spot, k, t, RISK_FREE, call) or 0.15
            g = black76(spot, k, t, iv, RISK_FREE, call)
            cand = (abs(abs(g.delta) - cfg.target_delta), k, sym, px, g, iv)
            if best is None or cand[0] < best[0]:
                best = cand
        if best is None:
            self._note(
                now, f"signal {'CALL' if call else 'PUT'} skipped: no liquid affordable strike"
            )
            self.last_exit = now  # cooldown so we do not spam
            return
        _, k, sym, px, g, iv = best
        d, gm = abs(g.delta), g.gamma
        cost = self._leg(Side.BUY, px, now)
        charges = 2 * cost + 2 * cfg.spread_pts * self.lot
        short_sym, width = "", 0.0
        if cfg.vehicle == "spread":
            k2 = k + sgn * cfg.spread_steps * cfg.step
            short_sym = self.option_symbol(k2, call) or ""
            q2 = self.quotes[short_sym]
            sp = self._sell_px(q2)
            iv2 = implied_vol(self._mid(short_sym) or sp, spot, k2, t, RISK_FREE, call) or iv
            g2 = black76(spot, k2, t, iv2, RISK_FREE, call)
            d, gm = abs(g.delta) - abs(g2.delta), g.gamma - g2.gamma
            cost = cost + self._leg(Side.SELL, sp, now)  # both entry legs
            charges = 2 * cost + 4 * cfg.spread_pts * self.lot
            px, width = px - sp, abs(k2 - k)
        cap = min(cfg.capital * cfg.risk_pct, self.day_net - self._day_floor())
        if cap <= charges:
            self._note(
                now,
                f"signal {'CALL' if call else 'PUT'} skipped: only Rs {max(cap, 0):,.0f} left "
                f"before the daily limit (Rs {self._day_floor():,.0f}), less than the costs",
            )
            self.last_exit = now
            return

        def loss_prem(x: float) -> float:
            return max(d * x - 0.5 * gm * x * x, 0.3 * d * x)

        x = cfg.stop_atr * self.atr5
        for _ in range(20):  # shrink the index stop until the loss fits the risk cap
            if loss_prem(x) * self.lot + charges <= cap:
                break
            x *= 0.9
        if x < cfg.min_stop_atr * self.atr5:
            self._note(
                now,
                f"signal {'CALL' if call else 'PUT'} skipped: a stop that fits Rs "
                f"{cap:,.0f} would sit inside normal noise ({x:.0f} pts)",
            )
            self.last_exit = now
            return
        lp = loss_prem(x)
        breakeven = px + (2 * cost) / self.lot + 2 * cfg.spread_pts
        em = spot * iv * math.sqrt(cfg.max_hold_min / (365 * 24 * 60))  # 1-sd move in the hold
        m = min(max(em, 1.2 * x), cfg.rr * x)  # realistic index move to aim for
        if cfg.room_check:
            walls = list(self.levels)
            if self.chain:
                walls += [self.chain["call_wall"], self.chain["put_wall"]]
            ahead = [abs(wl - spot) for wl in walls if (wl - spot) * sgn > 5]
            if ahead and min(ahead) < cfg.room_frac * m:
                self._note(
                    now,
                    f"signal {'CALL' if call else 'PUT'} skipped: support/resistance "
                    f"{min(ahead):.0f} pts away blocks the {m:.0f}-pt aim (H6)",
                )
                self.last_exit = now
                return
        target = max(px + d * m + 0.5 * gm * m * m, px + 1.2 * lp, breakeven)
        if width:
            target = min(target, 0.9 * width)  # a spread is worth at most its width
            if target <= breakeven:
                self._note(now, "signal skipped: spread cannot pay its costs")
                self.last_exit = now
                return
        hard = max(px - (cap - 2 * cost) / self.lot, 0.05)
        top = sorted(f, key=lambda kk: -abs(w[kk] * f[kk]))[:3]
        why = ", ".join(f"{kk} {f[kk]:+.2f}" for kk in top)
        self.pos = SmartPos(
            sym,
            call,
            k,
            self.lot,
            px,
            hard,
            target,
            now,
            cost,
            index_entry=spot,
            index_stop=spot - sgn * x,
            loss_prem=lp,
            hard_stop=hard,
            delta=round(g.delta, 3),
            gamma=round(gm, 5),
            iv=round(iv, 3),
            why=why,
            peak_bid=px,
            best_index=spot,
            short_symbol=short_sym,
            width=width,
        )
        legs = f" / SELL {short_sym}" if short_sym else ""
        self._note(
            now,
            f"BUY {sym}{legs} @ {px:.2f} x{self.lot} (Rs {px * self.lot:,.0f}) target {target:.2f} "
            f"stop {px - lp:.2f} | NIFTY {spot:,.1f} broke range {self.orb_lo:,.1f}-"
            f"{self.orb_hi:,.1f} | SMART score {score:+.2f} [{why}] delta {g.delta:+.2f} "
            f"IV {iv:.0%} index stop {spot - sgn * x:,.1f} ({x:.0f} pts) aim {m:.0f} pts "
            f"(1-sd move in {cfg.max_hold_min}m = {em:.0f})",
        )

    def _manage(self, now: datetime) -> None:
        p = self.pos
        if not isinstance(p, SmartPos):
            super()._manage(now)
            return
        bid = self._value(p)
        sgn = 1 if p.call else -1
        if bid is not None and bid <= p.hard_stop:
            self._close(now, "HARD_STOP")
            return
        if self.last_index and sgn * (self.last_index - p.index_stop) <= 0:
            self._close(now, "STOP" if not p.trailed else "TRAIL")
            return
        if bid is not None and bid >= p.target:
            self._close(now, "TARGET")
            return
        if bid is not None:
            p.peak_bid = max(p.peak_bid, bid)
        if self.last_index:
            p.best_index = (
                max(p.best_index, self.last_index) if p.call else min(p.best_index, self.last_index)
            )
        roomy = p.credit and self.cfg.credit_stop == "strike"  # sellers keep their room
        if bid is not None and not p.trailed and bid >= p.entry + p.loss_prem:
            p.trailed = True
            if not roomy:
                p.index_stop = p.index_entry
            self._note(
                now,
                f"{p.symbol} reached +1R: profit lock on (keeps >= {1 - self.cfg.lock_frac:.0%} "
                "of peak)" + ("" if roomy else ", stop trails 1 ATR behind the best NIFTY price"),
            )
        if p.trailed:
            if not roomy:
                trail = p.best_index - sgn * self.atr5
                if sgn * (trail - p.index_stop) > 0:
                    p.index_stop = trail  # only ever tightens
            lock = p.entry + (1 - self.cfg.lock_frac) * (p.peak_bid - p.entry)
            if bid is not None and bid <= lock:
                self._close(now, "LOCK")
                return
        held = now - p.opened
        if (
            held >= timedelta(minutes=self.cfg.max_hold_min / 2)
            and bid is not None
            and bid < p.entry + 0.3 * p.loss_prem
            and not p.trailed
        ):
            self._close(now, "STALL")
        elif held >= timedelta(minutes=self.cfg.max_hold_min):
            self._close(now, "TIME")
        elif now.time() >= self.cfg.flat_at:
            self._close(now, "FLAT")

    def _enter_credit(
        self,
        bull: bool,
        spot: float,
        now: datetime,
        f: dict[str, float],
        w: dict[str, float],
        score: float,
    ) -> None:
        """Sell a protected spread in the predicted direction. Value units: entry = credit,
        value = 2*credit - cost_to_close, so value rises as the trade makes money."""
        cfg = self.cfg
        t = years_to_expiry(self.expiry or now.date(), now)
        atm = round(spot / cfg.step) * cfg.step
        opt_call = not bull  # bullish -> sell puts below; bearish -> sell calls above
        out = -1 if bull else 1  # OTM direction of the sold leg
        best: tuple[Any, ...] | None = None
        for n in range(0, cfg.max_otm_steps + 4):
            k = atm + out * n * cfg.step
            k2 = k + out * cfg.spread_steps * cfg.step
            s1, s2 = self.option_symbol(k, opt_call), self.option_symbol(k2, opt_call)
            q1 = self.quotes.get(s1) if s1 else None
            q2 = self.quotes.get(s2) if s2 else None
            if q1 is None or q2 is None:
                continue
            if (now - q1.ts).total_seconds() > 120 or (now - q2.ts).total_seconds() > 120:
                continue
            credit = self._sell_px(q1) - self._buy_px(q2)
            if credit < cfg.min_credit:
                continue
            iv1 = implied_vol(self._mid(s1) or q1.ltp, spot, k, t, RISK_FREE, opt_call) or 0.15
            g1 = black76(spot, k, t, iv1, RISK_FREE, opt_call)
            cand = (abs(abs(g1.delta) - cfg.credit_delta), k, k2, s1, s2, credit, g1, iv1)
            if best is None or cand[0] < best[0]:
                best = cand
        if best is None:
            self._note(now, "credit signal skipped: no liquid spread with enough credit")
            self.last_exit = now
            return
        _, k, k2, s1, s2, credit, g1, iv1 = best
        q1, q2 = self.quotes[s1], self.quotes[s2]
        iv2 = implied_vol(self._mid(s2) or q2.ltp, spot, k2, t, RISK_FREE, opt_call) or iv1
        g2 = black76(spot, k2, t, iv2, RISK_FREE, opt_call)
        width = abs(k2 - k)
        d = abs(g1.delta) - abs(g2.delta)
        gm = abs(g1.gamma - g2.gamma)
        cost = self._leg(Side.SELL, self._sell_px(q1), now) + self._leg(
            Side.BUY, self._buy_px(q2), now
        )
        charges = 2 * cost + 4 * cfg.spread_pts * self.lot
        cap = cfg.capital * cfg.risk_pct
        if (width - credit) * self.lot > cfg.capital * 0.95:
            self._note(now, "credit signal skipped: margin (max loss) exceeds capital")
            self.last_exit = now
            return

        def loss(x: float) -> float:
            return min(d * x + 0.5 * gm * x * x, width - credit)

        if cfg.credit_stop == "strike":
            x = abs(spot - k) + 1.0  # stop = NIFTY through the sold strike
        else:
            x = cfg.stop_atr * self.atr5
            for _ in range(20):
                if loss(x) * self.lot + charges <= cap:
                    break
                x *= 0.9
            if x < cfg.min_stop_atr * self.atr5:
                self._note(now, "credit signal skipped: stop would sit inside normal noise")
                self.last_exit = now
                return
        target = credit + cfg.credit_take * credit
        if (target - credit) * self.lot <= charges:
            self._note(now, "credit signal skipped: credit too small to pay costs")
            self.last_exit = now
            return
        hard = max(credit - (cap - charges) / self.lot, 2 * credit - width)
        sgn = 1 if bull else -1
        top = sorted(f, key=lambda kk: -abs(w[kk] * f[kk]))[:3]
        why = ", ".join(f"{kk} {f[kk]:+.2f}" for kk in top)
        self.pos = SmartPos(
            s1,
            bull,
            k,
            self.lot,
            credit,
            hard,
            target,
            now,
            cost,
            index_entry=spot,
            index_stop=spot - sgn * x,
            loss_prem=loss(x),
            hard_stop=hard,
            delta=round(d * sgn, 3),
            gamma=round(-gm, 5),
            iv=round(iv1, 3),
            why=why,
            peak_bid=credit,
            best_index=spot,
            wing_symbol=s2,
            width=width,
            credit=True,
        )
        self._note(
            now,
            f"SELL {s1} / BUY {s2} credit {credit:.2f} x{self.lot} (max loss Rs "
            f"{(width - credit) * self.lot:,.0f}) take {target - credit:.2f} | NIFTY {spot:,.1f} "
            f"| {'BULL' if bull else 'BEAR'} score {score:+.2f} [{why}] index stop "
            f"{spot - sgn * x:,.1f} ({x:.0f} pts)",
        )

    def _close_credit(self, now: datetime, reason: str) -> None:
        from kitequant.fastopt import FastTrade

        p = self.pos
        assert isinstance(p, SmartPos)
        q1, q2 = self.quotes.get(p.symbol), self.quotes.get(p.wing_symbol)
        buy_back = self._buy_px(q1) if q1 else p.width
        sell_wing = self._sell_px(q2) if q2 else 0.05
        close_cost = buy_back - sell_wing
        charges = (
            p.entry_cost + self._leg(Side.BUY, buy_back, now) + self._leg(Side.SELL, sell_wing, now)
        )
        net = round((p.entry - close_cost) * p.qty - charges, 2)
        self.trades.append(
            FastTrade(
                f"-{p.symbol}/+{p.wing_symbol}",
                "BULL" if p.call else "BEAR",
                p.strike,
                p.qty,
                round(p.entry, 2),
                round(close_cost, 2),
                p.opened.isoformat(),
                now.isoformat(),
                reason,
                round(charges, 2),
                net,
            )
        )
        self.pos = None
        self._note(
            now,
            f"EXIT credit -{p.symbol}/+{p.wing_symbol} buy back {close_cost:.2f} "
            f"({reason}) net Rs {net:,.0f} | day Rs {self.day_net:,.0f} | trades "
            f"{len(self.trades)}",
        )
        if self.day_net <= -self.cfg.capital * self.cfg.daily_loss_pct:
            self.halted = True
            self._note(now, f"DAILY LOSS LIMIT hit (Rs {self.day_net:,.0f}): no more trades today")

    def _value(self, p: SmartPos) -> float | None:
        if p.credit:
            q1, q2 = self.quotes.get(p.symbol), self.quotes.get(p.wing_symbol)
            if q1 is None or q2 is None:
                return None
            return 2 * p.entry - (self._buy_px(q1) - self._sell_px(q2))
        q = self.quotes.get(p.symbol)
        if q is None:
            return None
        if not p.short_symbol:
            return self._sell_px(q)
        q2 = self.quotes.get(p.short_symbol)
        if q2 is None:
            return None
        return self._sell_px(q) - self._buy_px(q2)

    def _close_spread(self, now: datetime, reason: str) -> None:
        from kitequant.fastopt import FastTrade

        p = self.pos
        assert isinstance(p, SmartPos)
        q, q2 = self.quotes.get(p.symbol), self.quotes.get(p.short_symbol)
        lp = self._sell_px(q) if q else 0.05
        sp = self._buy_px(q2) if q2 else 0.05
        val = lp - sp
        charges = p.entry_cost + self._leg(Side.SELL, lp, now) + self._leg(Side.BUY, sp, now)
        net = round((val - p.entry) * p.qty - charges, 2)
        self.trades.append(
            FastTrade(
                f"{p.symbol}/{p.short_symbol}",
                "CE" if p.call else "PE",
                p.strike,
                p.qty,
                round(p.entry, 2),
                round(val, 2),
                p.opened.isoformat(),
                now.isoformat(),
                reason,
                round(charges, 2),
                net,
            )
        )
        self.pos = None
        self._note(
            now,
            f"EXIT spread {p.symbol}/{p.short_symbol} @ {val:.2f} ({reason}) net Rs "
            f"{net:,.0f} | day Rs {self.day_net:,.0f} | trades {len(self.trades)}",
        )
        if self.day_net <= -self.cfg.capital * self.cfg.daily_loss_pct:
            self.halted = True
            self._note(now, f"DAILY LOSS LIMIT hit (Rs {self.day_net:,.0f}): no more trades today")

    def _close(self, now: datetime, reason: str) -> None:
        had = self.pos is not None
        if isinstance(self.pos, SmartPos) and self.pos.credit:
            self._close_credit(now, reason)
        elif isinstance(self.pos, SmartPos) and self.pos.short_symbol:
            self._close_spread(now, reason)
        else:
            super()._close(now, reason)
        if had:
            self.last_exit = now
            self.peak_day = max(self.peak_day, self.day_net)
            cfg = self.cfg
            if (
                not self.halted
                and self.peak_day >= self._lock_from()
                and self.day_net <= self._day_floor()
            ):
                self.halted = True
                self._note(
                    now,
                    f"DAY PROFIT LOCK: day fell from Rs {self.peak_day:,.0f} to Rs "
                    f"{self.day_net:,.0f}; no more trades today",
                )

    # ----------------------------------------------------------------- output
    def status(self, now: datetime) -> dict[str, object]:
        s = super().status(now)
        s["opening_range"] = [self.orb_lo, self.orb_hi]
        s["smart"] = self.last_decision
        s["max_trades"] = self.cfg.max_trades
        return s

    def restore_state(self, now: datetime) -> None:
        """After a restart with today's trades reloaded: rebuild the cooldown clock, the day's
        profit peak and the day profit lock (a 2026-11-23 restart forgot both)."""
        if not self.trades:
            return
        self.last_exit = max(datetime.fromisoformat(t.closed) for t in self.trades)
        run = 0.0
        for t in sorted(self.trades, key=lambda x: x.closed):
            run += t.net
            self.peak_day = max(self.peak_day, run)
        cfg = self.cfg
        if cfg.rearm_day_lock:  # user decision 2026-11-23 11:15: keep trading, lock from here
            self.peak_day = self.day_net
            self._note(now, f"day profit lock re-armed from Rs {self.day_net:,.0f}")
        if self.peak_day >= self._lock_from() and self.day_net <= self._day_floor():
            self.halted = True
            self._note(
                now,
                f"DAY PROFIT LOCK: day fell from Rs {self.peak_day:,.0f} to Rs "
                f"{self.day_net:,.0f}; no more trades today",
            )
        if self.day_net <= -cfg.capital * cfg.daily_loss_pct:
            self.halted = True
            self._note(now, f"DAILY LOSS LIMIT already hit (Rs {self.day_net:,.0f})")

    def bootstrap(self, kite: Any, token: int, now: datetime) -> int:
        """Replay today's 1-minute NIFTY bars so indicators, the opening range and the learned
        weights are warm when starting mid-session. No trades are taken on history."""
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        try:
            for r in kite.historical_data(BANK_TOKEN, start, now, "minute"):
                self.bank_by_min[f"{r['date']:%H:%M}"] = float(r["close"])
        except Exception as exc:
            self._note(now, f"bank history unavailable: {exc}")
        try:
            days = kite.historical_data(token, start - timedelta(days=10), start, "day")
            prev = [d for d in days if d["date"].date() < now.date()][-1]
            self.levels = [float(prev["high"]), float(prev["low"]), float(prev["close"])]
        except Exception as exc:
            self._note(now, f"prior-day levels unavailable: {exc}")
        # 27 Nov: started pre-open (09:14) -> start > now and Kite rejects the request.
        rows = kite.historical_data(token, start, now, "minute") if now > start else []
        self.warming = True
        n = 0
        for r in rows:
            ts = r["date"]
            if ts + timedelta(minutes=1) > now - timedelta(seconds=5):
                continue  # still forming
            self.on_index_bar(
                Bar(
                    "NIFTY",
                    ts,
                    1,
                    float(r["open"]),
                    float(r["high"]),
                    float(r["low"]),
                    float(r["close"]),
                )
            )
            n += 1
        self.warming = False
        return n


def default_log_dir() -> Path:
    return Path("runs") / "smart"
