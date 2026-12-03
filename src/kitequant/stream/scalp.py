"""Scalping layer for the streaming brain (25 Nov 2026, user design).

The user's spec, in their words: trades of seconds to a few minutes (shorter is better), about 5-10
a day, "think like a human". Nothing is a hard number:

* ENTRY. Every second the order-flow / momentum clues are standardised into one score. A trade
  starts when |score| is unusually strong *relative to today's own distribution* (a percentile).
  The percentile adapts so the day lands near the wanted trade count (a rate governor).
* EXIT. No fixed stop or target. Each second an "urge to exit" in (0, 1) is computed from:
  time held vs the preferred hold, how far the trade is against us, how much open profit was given
  back, how far beyond the expected move we already are (take the gift), and whether the clues
  still support the trade. Each pressure grows smoothly and without an upper bound, so the urge
  creeps toward 1 the longer things go wrong. Exit when the urge crosses 0.5.

All distances are in volatility units (sigma of the option over the preferred hold), so the same
logic works on calm and wild days. The user's compulsory daily loss cap and profit lock still sit
underneath (RiskState), and a trade's nominal worst case is checked against the remaining cap.
"""

# REUSE-CHECKED: urge|hazard|exit_prob|soft exit|scalp across src -> options/sim.py scalp_grid
# and fastopt/smartopt use fixed premium stop/target exits; no smooth exit-urge or percentile
# entry governor exists, so this is new. Contract/quote/fill/risk plumbing reuses stream/*.

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

# (feature name, weight): clues that lead the next seconds/minutes (CORE feature names)
CLUES: tuple[tuple[str, float], ...] = (
    ("fut_ofi_h5", 1.0),
    ("fut_ofi_h15", 1.0),
    ("fut_ofi_h60", 0.5),
    ("fut_micro_h5", 1.0),
    ("fut_imb1_h5", 0.7),
    ("fut_imb5_h15", 0.7),
    ("opt_flow_h15", 0.7),
    ("idx_ret_h15", 0.6),
    ("idx_ret_h60", 0.4),
    ("bank_ret_h15", 0.4),
    ("breadth_h60", 0.3),
)


@dataclass
class ScalpConfig:
    hold_pref_s: float = 30.0  # the hold the user prefers; urge rises past it (no hard limit)
    trades_target: float = 8.0  # wanted trades per day (governor aim, not a cap)
    max_trades: int = 14  # sanity ceiling
    min_gap_s: float = 90.0  # breathing room between trades
    base_quantile: float = 0.97
    q_lo: float = 0.90
    q_hi: float = 0.995
    pro_tilt: float = 0.3  # Pro bias nudges the score (z units) instead of blocking
    window_s: int = 3600  # score distribution memory
    min_obs: int = 300
    # exit-urge weights (logit space); inputs are in sigma units of the preferred hold
    u0: float = -3.0
    w_time: float = 1.2
    p_time: float = 1.5
    w_adv: float = 1.6
    p_adv: float = 1.3
    w_take: float = 1.4
    take_from: float = 1.0
    w_give: float = 1.5
    w_against: float = 0.8
    w_support: float = 0.6
    urge_exit: float = 0.5
    # 26 Nov experiment: share of the time pressure that applies while the trade is in profit
    # (1.0 = original design; 0.0 = let winners run, exits then come from take/giveback/against)
    time_when_winning: float = 1.0
    otm_steps: tuple[int, ...] = (0, 1, 2, 3, 4)  # nearest strike whose worst case fits the cap
    soft_gates_ignored: tuple[str, ...] = ("against the Pro bias", "chasing", "climax", "choppy",
                                           "whipsaw", "outside entry window")
    entry_end_sod: int = 15 * 3600 + 5 * 60  # scalps may start until 15:05
    # 26 Nov user rule: trade only if the brain's own expected move, priced on the chosen strike
    # (move x delta x qty) minus round-trip charges, is at least this many rupees.
    min_exp_profit_rs: float = 200.0
    profit_horizons: tuple[int, ...] = (120, 300)  # seconds; best agreeing horizon counts
    # 26 Nov 14:45 user choice: judge "may give Rs 200+" by REALISTIC UPSIDE, not the average
    # predicted move (1-4 pts, never passed): a strong follow-through of upside_sigmas x the
    # option's volatility over upside_horizon_s, priced on the strike, minus charges.
    upside_sigmas: float = 1.5
    upside_horizon_s: float = 120.0
    # 26 Nov 14:45 user choice: HARD MONEY STOP so a trade fits the Rs 500 cap. If the natural
    # (urge) stop's worst case is above the room, the stop is pulled in until it fits, but never
    # tighter than min_stop_sigmas x the option's 30 s volatility (that is pure noise).
    money_stop: bool = True
    money_stop_use: float = 0.95  # use at most this share of the remaining room
    min_stop_sigmas: float = 0.5
    # 2 Dec plan B (cost gate, OFF by default until tested): enter only if the models' own
    # predicted index move, priced on the strike (move x |delta| x qty), is at least this many
    # times the round-trip cost (bid-ask spread x qty + charges). 5 of 7 losers had ~0 predicted
    # move and lost exactly spread + charges.
    min_edge_cost_mult: float = 0.0


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(min(x, 50.0), -50.0)))


class ScalpBrain:
    def __init__(self, cfg: ScalpConfig | None = None) -> None:
        self.cfg = cfg or ScalpConfig()
        self.m: dict[str, float] = {}
        self.v: dict[str, float] = {}
        self.hist: deque[float] = deque(maxlen=self.cfg.window_s)
        self.score = 0.0
        self.q = self.cfg.base_quantile
        self.thr = math.inf
        self.last_entry_ts = -math.inf
        self.trades_today = 0
        self.day = -1
        self.last_urge: dict[str, float] = {}
        self.last_clues: list[dict[str, float | str]] = []  # live view: what drives the score

    # ------------------------------------------------------------ score
    def update(self, fv: Any, pro_bias: int, day: int) -> float:
        if day != self.day:
            self.day, self.trades_today = day, 0
        a = 0.002  # ~8 min memory for standardising each clue
        tot, wsum = 0.0, 0.0
        clues: list[dict[str, float | str]] = []
        for name, w in CLUES:
            x = fv.get(name) if fv is not None else None
            if x is None or not math.isfinite(float(x)):
                continue
            x = float(x)
            m = self.m.get(name, x)
            v = self.v.get(name, 1e-6)
            m += a * (x - m)
            v += a * ((x - m) ** 2 - v)
            self.m[name], self.v[name] = m, v
            z = (x - m) / math.sqrt(max(v, 1e-12))
            zc = float(np.clip(z, -4, 4))
            tot += w * zc
            wsum += abs(w)
            clues.append({"clue": name, "value": x, "z": zc, "weight": w, "push": w * zc})
        s = tot / wsum if wsum else 0.0
        for r in clues:
            r["push"] = float(r["push"]) / wsum if wsum else 0.0
        self.last_clues = clues
        if abs(s) > 0.2:
            s += self.cfg.pro_tilt * pro_bias
        self.score = s
        self.hist.append(abs(s))
        return s

    def _governor(self, secs_left: float) -> None:
        c = self.cfg
        if len(self.hist) < c.min_obs:
            self.thr = math.inf
            return
        left = max(c.trades_target - self.trades_today, 0.5)
        want = left / max(secs_left / max(c.min_gap_s, 1.0), 1.0)
        self.q = float(np.clip(1.0 - want, c.q_lo, c.q_hi))
        self.thr = float(np.quantile(np.fromiter(self.hist, float), self.q))

    def want_entry(self, ts: float, secs_left: float) -> int:
        """+1 / -1 for a new trade, 0 otherwise."""
        c = self.cfg
        if self.trades_today >= c.max_trades or ts - self.last_entry_ts < c.min_gap_s:
            return 0
        self._governor(secs_left)
        if abs(self.score) >= self.thr:
            return 1 if self.score > 0 else -1
        return 0

    def on_entry(self, ts: float) -> None:
        self.last_entry_ts = ts
        self.trades_today += 1

    # ------------------------------------------------------------ exit
    def urge(self, *, held_s: float, gain: float, peak_gain: float, sref: float,
             direction: int) -> float:
        """Exit urge in (0,1). gain/peak_gain in option points (bid based); sref = option sigma
        over the preferred hold (points)."""
        c = self.cfg
        s = max(sref, 1e-6)
        tau = max(held_s, 0.0) / c.hold_pref_s
        g = gain / s
        # giveback matters in proportion to how real the peak profit was (smooth, no cutoff)
        weight = min(max(peak_gain, 0.0) / (0.5 * s), 1.0)
        give = weight * max(peak_gain - gain, 0.0) / s
        along = self.score * direction
        parts = {
            "time": c.w_time * tau**c.p_time * (c.time_when_winning if gain > 0 else 1.0),
            "adverse": c.w_adv * max(-g, 0.0) ** c.p_adv,
            "take": c.w_take * max(g - c.take_from, 0.0),
            "giveback": c.w_give * give,
            "against": c.w_against * max(-along, 0.0),
            "support": -c.w_support * max(along, 0.0),
        }
        u = _sigmoid(c.u0 + sum(parts.values()))
        self.last_urge = {k: round(v, 2) for k, v in parts.items()} | {"urge": round(u, 3)}
        return u

    def expected_profit_rs(self, direction: int, exp_move: dict[int, float], delta: float,
                           qty: int, charges: float) -> float:
        """Net rupees the brain expects: the best horizon's predicted index move in the trade's
        direction, times delta and quantity, minus round-trip charges. Negative if no horizon
        agrees with the direction."""
        best = max((direction * float(exp_move.get(h, 0.0)) for h in self.cfg.profit_horizons),
                   default=0.0)
        if not math.isfinite(best):
            best = 0.0
        return max(best, 0.0) * abs(delta) * qty - charges

    def upside_rs(self, delta: float, atr1: float, qty: int, charges: float) -> float:
        """Net rupees of a realistic strong follow-through: upside_sigmas x the option's
        volatility over upside_horizon_s (delta x 1-min ATR x sqrt(minutes)), minus charges."""
        c = self.cfg
        move = c.upside_sigmas * abs(delta) * atr1 * math.sqrt(c.upside_horizon_s / 60.0)
        return move * qty - charges

    def nominal_stop_sigmas(self) -> float:
        """Adverse distance (sigma units) where the urge alone crosses the exit line at t=0;
        used only to size the worst case against the remaining day cap."""
        c = self.cfg
        need = math.log(c.urge_exit / (1 - c.urge_exit)) - c.u0
        return (need / c.w_adv) ** (1.0 / c.p_adv)
