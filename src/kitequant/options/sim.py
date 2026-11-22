"""Model-based options research on real NIFTY index paths.

Kite has no history for expired option contracts, so option prices are MODELLED with
Black-76 on the real index path, using the real India VIX (previous close) as implied vol plus
a simple skew. This tests the *economics* (geometry, theta, charges, spreads), not exact
historical fills. Treat the results as approximate and confirm them in paper trading.

Two studies:
1. scalp_grid: buying ATM options intraday with a premium target/stop. Can it give 80%+
   win rates after charges, with positive expectancy?
2. condor_backtest: selling weekly defined-risk iron condors (the classic high-win-rate
   structure). What are the win rate, expectancy and tail risk after charges?
"""
# REUSE-CHECKED: options sim|condor|scalp across repo -> none; uses options/pricing.py,
# costs.py (OPT segment), data/bars.py

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from kitequant.core.types import Bar, Segment, Side
from kitequant.costs import CostModel
from kitequant.options.pricing import black76

R = 0.065
LOT = 65
EXPIRY_SWITCH = date(2025, 9, 1)  # NIFTY weekly expiry moved Thursday -> Tuesday


def next_expiry(d: date) -> date:
    wd = 3 if d < EXPIRY_SWITCH else 1  # Thu=3, Tue=1
    days = (wd - d.weekday()) % 7
    return d + timedelta(days=days)


def t_years(now: datetime, expiry: date) -> float:
    end = datetime.combine(expiry, time(15, 30), tzinfo=now.tzinfo)
    return max((end - now).total_seconds(), 300.0) / (365 * 24 * 3600)


def skew_iv(atm_iv: float, f: float, k: float, t: float) -> float:
    """Simple equity skew: OTM puts richer, OTM calls slightly cheaper."""
    m = math.log(k / f) / max(atm_iv * math.sqrt(t), 1e-6)  # moneyness in std devs
    adj = -0.06 * m if m < 0 else -0.02 * m
    return max(0.05, atm_iv * (1 + adj))


def leg_cost(costs: CostModel, side: Side, premium: float, d: date) -> float:
    return costs.leg(Segment.OPT, side, LOT, max(premium, 0.05), d).total


# ------------------------------------------------------------------ 1. scalping
@dataclass(frozen=True)
class ScalpRow:
    tp_pct: float
    sl_pct: float
    trades: int
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float  # Rs per trade per lot, after charges + spread


def scalp_grid(
    bars_1m: Sequence[Bar],
    vix_by_day: dict[date, float],
    costs: CostModel,
    tps: Sequence[float] = (0.05, 0.10, 0.20, 0.40),
    sls: Sequence[float] = (0.10, 0.20, 0.40, 0.80),
    max_hold_min: int = 30,
    spread_pts: float = 0.5,
    seed: int = 7,
    entries_per_day: int = 6,
) -> list[ScalpRow]:
    """Buy ATM CE/PE at random 15-min marks (direction = last 15-min move), exit at
    premium target/stop/time. Spread cost: `spread_pts` paid on entry and on exit."""
    rng = random.Random(seed)
    by_day: dict[date, list[Bar]] = {}
    for b in bars_1m:
        by_day.setdefault(b.ts.date(), []).append(b)
    days = sorted(by_day)
    prev_vix: dict[date, float] = {}
    last = None
    for d in days:
        if last is not None and last in vix_by_day:
            prev_vix[d] = vix_by_day[last] / 100
        last = d
    # pre-compute entries: (day, index into day bars, call?)
    entries: list[tuple[date, int, bool]] = []
    for d in days:
        if d not in prev_vix:
            continue
        day = by_day[d]
        marks = [
            i
            for i, b in enumerate(day)
            if b.ts.time() >= time(9, 30)
            and b.ts.time() <= time(14, 45)
            and b.ts.minute % 15 == 0
            and i >= 15
        ]
        for i in rng.sample(marks, min(entries_per_day, len(marks))):
            entries.append((d, i, day[i].close >= day[i - 15].close))
    rows = []
    for tp in tps:
        for sl in sls:
            nets: list[float] = []
            for d, i, call in entries:
                day = by_day[d]
                iv = prev_vix[d]
                exp = next_expiry(d)
                f0 = day[i].close
                k = round(f0 / 50) * 50
                p0 = black76(
                    f0, k, t_years(day[i].end, exp), skew_iv(iv, f0, k, 1 / 52), R, call
                ).price
                if p0 < 2:
                    continue
                entry = p0 + spread_pts
                exit_px = None
                for j in range(i + 1, min(len(day), i + 1 + max_hold_min)):
                    b = day[j]
                    if b.ts.time() >= time(15, 15):
                        break
                    # check intrabar extremes favourable/unfavourable for the option
                    fav = b.high if call else b.low
                    adv = b.low if call else b.high
                    t = t_years(b.end, exp)
                    p_adv = black76(adv, k, t, iv, R, call).price
                    p_fav = black76(fav, k, t, iv, R, call).price
                    if p_adv <= entry * (1 - sl):  # stop first (conservative)
                        exit_px = entry * (1 - sl)
                        break
                    if p_fav >= entry * (1 + tp):
                        exit_px = entry * (1 + tp)
                        break
                if exit_px is None:
                    b = day[min(len(day) - 1, i + max_hold_min)]
                    exit_px = black76(b.close, k, t_years(b.end, exp), iv, R, call).price
                exit_px -= spread_pts
                gross = (exit_px - entry) * LOT
                charges = leg_cost(costs, Side.BUY, entry, d) + leg_cost(
                    costs, Side.SELL, exit_px, d
                )
                nets.append(gross - charges)
            wins = [x for x in nets if x > 0]
            losses = [x for x in nets if x <= 0]
            rows.append(
                ScalpRow(
                    tp,
                    sl,
                    len(nets),
                    len(wins) / len(nets) if nets else 0,
                    sum(wins) / len(wins) if wins else 0,
                    sum(losses) / len(losses) if losses else 0,
                    sum(nets) / len(nets) if nets else 0,
                )
            )
    return rows


# ------------------------------------------------------------------ 2. iron condor
@dataclass(frozen=True)
class CondorTrade:
    entry_day: date
    expiry: date
    credit: float  # points received (net)
    exit_value: float  # points paid to close (or intrinsic at expiry)
    net_rs: float  # after charges and spreads
    stopped: bool
    regime_vol_pct: float


@dataclass(frozen=True)
class CondorStats:
    label: str
    trades: int
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float
    total: float
    worst: float
    max_dd: float


def condor_backtest(
    daily: Sequence[Bar],
    vix: Sequence[Bar],
    costs: CostModel,
    short_sd: float = 1.0,
    wing_pts: float = 300.0,
    stop_mult: float = 2.0,
    entry_dte: int = 5,
    spread_pts: float = 1.0,
    skip_vix_pct_above: float | None = None,
    allowed_days: set[date] | None = None,
) -> list[CondorTrade]:
    """Each week: at the close `entry_dte` calendar days before the weekly expiry, sell
    the call and put `short_sd` standard deviations OTM and buy wings `wing_pts` further out.
    Exit at expiry (intrinsic), or at any daily close where the condor costs
    >= stop_mult x credit. Max loss is capped by the wings (defined risk)."""
    vix_by = {b.ts.date(): b.close / 100 for b in vix}
    vix_hist: list[float] = []
    closes = {b.ts.date(): b for b in daily}
    days = sorted(closes)
    trades: list[CondorTrade] = []
    traded: set[date] = set()
    i = 0
    while i < len(days):
        d = days[i]
        if d in vix_by:
            vix_hist.append(vix_by[d])
        exp = next_expiry(d + timedelta(days=1))
        dte = (exp - d).days
        if allowed_days is not None and d not in allowed_days:
            i += 1
            continue
        if not (0 < dte <= entry_dte) or exp in traded or d not in vix_by:
            i += 1
            continue
        traded.add(exp)
        iv = vix_by[d]
        vol_pct = sum(1 for v in vix_hist[-250:] if v <= iv) / len(vix_hist[-250:])
        if skip_vix_pct_above is not None and vol_pct > skip_vix_pct_above:
            i += 1
            continue
        f = closes[d].close
        now = datetime.combine(d, time(15, 25), tzinfo=closes[d].ts.tzinfo)
        t0 = t_years(now, exp)
        sd = f * iv * math.sqrt(t0)
        ks_c = math.ceil((f + short_sd * sd) / 50) * 50
        ks_p = math.floor((f - short_sd * sd) / 50) * 50
        legs = [
            (ks_c, True, -1),
            (ks_c + wing_pts, True, 1),
            (ks_p, False, -1),
            (ks_p - wing_pts, False, 1),
        ]

        def value(
            fwd: float, t: float, vol: float, legs: list[tuple[float, bool, int]] = legs
        ) -> float:
            return sum(
                -q * black76(fwd, k, t, skew_iv(vol, fwd, k, t), R, c).price for k, c, q in legs
            )  # cost to buy back (positive = we owe)

        def leg_prices(
            fwd: float, t: float, vol: float, legs: list[tuple[float, bool, int]] = legs
        ) -> list[float]:
            return [black76(fwd, k, t, skew_iv(vol, fwd, k, t), R, c).price for k, c, _ in legs]

        credit = value(f, t0, iv) - 4 * spread_pts
        if credit <= 2:
            i += 1
            continue
        entry_prices = leg_prices(f, t0, iv)
        stopped, exit_val, exit_day = False, None, exp
        j = i + 1
        while j < len(days) and days[j] <= exp:
            dj = days[j]
            fj = closes[dj].close
            if dj == exp:
                exit_val = sum(
                    -q * (max(0.0, fj - k) if c else max(0.0, k - fj)) for k, c, q in legs
                )
                break
            nowj = datetime.combine(dj, time(15, 25), tzinfo=closes[dj].ts.tzinfo)
            vj = vix_by.get(dj, iv)
            cost_back = value(fj, t_years(nowj, exp), vj) + 4 * spread_pts
            if cost_back >= stop_mult * credit:
                stopped, exit_val, exit_day = True, cost_back, dj
                break
            j += 1
        if exit_val is None:
            if exp > days[-1]:  # data ends before this expiry
                break
            # expiry fell on a holiday: settle at the last close on or before expiry
            last_j = j - 1
            fj = closes[days[last_j]].close
            exit_val = sum(-q * (max(0.0, fj - k) if c else max(0.0, k - fj)) for k, c, q in legs)
            exit_day = days[last_j]
            j = last_j
        gross = (credit - exit_val) * LOT
        charges = sum(
            leg_cost(costs, Side.SELL if q < 0 else Side.BUY, p, d)
            for (_, _, q), p in zip(legs, entry_prices, strict=True)
        )
        if stopped:
            charges += 4 * leg_cost(costs, Side.BUY, max(exit_val / 4, 0.05), exit_day)
        trades.append(CondorTrade(d, exp, credit, exit_val, gross - charges, stopped, vol_pct))
        i = j + 1 if j > i else i + 1
    return trades


def condor_stats(label: str, trades: Sequence[CondorTrade]) -> CondorStats:
    nets = [t.net_rs for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return CondorStats(
        label,
        len(nets),
        len(wins) / len(nets) if nets else 0,
        sum(wins) / len(wins) if wins else 0,
        sum(losses) / len(losses) if losses else 0,
        sum(nets) / len(nets) if nets else 0,
        sum(nets),
        min(nets, default=0),
        mdd,
    )


# ------------------------------------------------------------------ 3. fast ORB option buying
@dataclass(frozen=True)
class FastRow:
    label: str
    trades: int
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float
    worst_day: float
    days_traded: int


def fast_orb_options(
    bars_1m: Sequence[Bar],
    vix_by_day: dict[date, float],
    costs: CostModel,
    tp: float,
    sl: float,
    max_hold_min: int = 20,
    max_trades: int = 2,
    expiry_day_options: bool = False,
    spread_pts: float = 0.5,
    calls_only_up_days: bool = False,
) -> FastRow:
    """The exact rule set for a Rs 10k account: opening range = 09:15-09:30. After 09:30, the
    first 5-minute close beyond the range buys an ATM CE (up) or PE (down). Exit at premium
    target/stop/time. At most `max_trades` per day, flat by 15:00."""
    by_day: dict[date, list[Bar]] = {}
    for b in bars_1m:
        by_day.setdefault(b.ts.date(), []).append(b)
    days = sorted(by_day)
    nets: list[float] = []
    per_day: dict[date, float] = {}
    for di in range(1, len(days)):
        d, prev = days[di], days[di - 1]
        if prev not in vix_by_day:
            continue
        iv = vix_by_day[prev] / 100
        day = by_day[d]
        rng_bars = [b for b in day if b.ts.time() < time(9, 30)]
        if len(rng_bars) < 10:
            continue
        hi, lo = max(b.high for b in rng_bars), min(b.low for b in rng_bars)
        exp = next_expiry(d) if expiry_day_options else next_expiry(d + timedelta(days=1))
        trades = 0
        i = len(rng_bars)
        while i < len(day) and trades < max_trades:
            b = day[i]
            if b.ts.time() > time(14, 30):
                break
            if (b.ts.minute + 1) % 5 != 0:
                i += 1
                continue
            call = b.close > hi
            put = b.close < lo
            if not (call or put) or (calls_only_up_days and put):
                i += 1
                continue
            f0 = b.close
            k = round(f0 / 50) * 50
            p0 = black76(f0, k, t_years(b.end, exp), iv, R, call).price
            if p0 < 3 or p0 * LOT > 10_000:
                i += 1
                continue
            entry = p0 + spread_pts
            exit_px = None
            j = i + 1
            while j < len(day) and j <= i + max_hold_min:
                bj = day[j]
                if bj.ts.time() >= time(15, 0):
                    break
                t = t_years(bj.end, exp)
                adv = bj.low if call else bj.high
                fav = bj.high if call else bj.low
                if black76(adv, k, t, iv, R, call).price <= entry * (1 - sl):
                    exit_px = entry * (1 - sl)
                    break
                if black76(fav, k, t, iv, R, call).price >= entry * (1 + tp):
                    exit_px = entry * (1 + tp)
                    break
                j += 1
            if exit_px is None:
                bj = day[min(j, len(day) - 1)]
                exit_px = black76(bj.close, k, t_years(bj.end, exp), iv, R, call).price
            exit_px -= spread_pts
            net = (
                (exit_px - entry) * LOT
                - leg_cost(costs, Side.BUY, entry, d)
                - leg_cost(costs, Side.SELL, exit_px, d)
            )
            nets.append(net)
            per_day[d] = per_day.get(d, 0.0) + net
            trades += 1
            i = j + 1
            hi, lo = max(hi, b.high), min(lo, b.low)  # next trade needs a fresh extreme
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    label = f"tp {tp:.0%} / sl {sl:.0%}{' expiry-day opts' if expiry_day_options else ''}"
    return FastRow(
        label,
        len(nets),
        len(wins) / len(nets) if nets else 0,
        sum(wins) / len(wins) if wins else 0,
        sum(losses) / len(losses) if losses else 0,
        sum(nets) / len(nets) if nets else 0,
        min(per_day.values(), default=0),
        len(per_day),
    )
