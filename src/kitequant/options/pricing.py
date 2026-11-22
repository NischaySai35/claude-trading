"""Option pricing on NSE index options: Black-76 on the futures/forward price.

Pure math, no I/O. Prices in index points, time in years, rates and vols as decimals.
"""
# REUSE-CHECKED: black|option pricing|greeks across repo -> none (new options package)

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

_N = NormalDist()


@dataclass(frozen=True, slots=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    vega: float  # per 1.00 vol (divide by 100 for per-vol-point)
    theta: float  # per year (divide by 365 for per day)


def black76(f: float, k: float, t: float, vol: float, r: float, call: bool) -> Greeks:
    """Black-76: an option on a forward/future F, discounted at r."""
    if t <= 0 or vol <= 0:
        intrinsic = max(0.0, f - k) if call else max(0.0, k - f)
        return Greeks(
            intrinsic, (1.0 if f > k else 0.0) if call else (-1.0 if f < k else 0.0), 0.0, 0.0, 0.0
        )
    sq = vol * math.sqrt(t)
    d1 = (math.log(f / k) + 0.5 * vol * vol * t) / sq
    d2 = d1 - sq
    df = math.exp(-r * t)
    pdf = _N.pdf(d1)
    if call:
        price = df * (f * _N.cdf(d1) - k * _N.cdf(d2))
        delta = df * _N.cdf(d1)
    else:
        price = df * (k * _N.cdf(-d2) - f * _N.cdf(-d1))
        delta = -df * _N.cdf(-d1)
    gamma = df * pdf / (f * sq)
    vega = df * f * pdf * math.sqrt(t)
    theta = -df * f * pdf * vol / (2 * math.sqrt(t)) + r * price
    return Greeks(price, delta, gamma, vega, theta)


def implied_vol(
    price: float,
    f: float,
    k: float,
    t: float,
    r: float,
    call: bool,
    lo: float = 1e-4,
    hi: float = 5.0,
    tol: float = 1e-6,
) -> float | None:
    """Bisection IV solver. Returns None if the price is outside no-arbitrage bounds."""
    if price <= 0 or t <= 0:
        return None
    df = math.exp(-r * t)
    intrinsic = df * (max(0.0, f - k) if call else max(0.0, k - f))
    if price < intrinsic - 1e-9:
        return None
    plo, phi = black76(f, k, t, lo, r, call).price, black76(f, k, t, hi, r, call).price
    if not (plo - tol <= price <= phi + tol):
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if black76(f, k, t, mid, r, call).price > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < tol:
            break
    return 0.5 * (lo + hi)


def prob_above(f: float, level: float, t: float, vol: float) -> float:
    """Risk-neutral probability that the underlying finishes above `level` (lognormal)."""
    if t <= 0 or vol <= 0:
        return 1.0 if f > level else 0.0
    d2 = (math.log(f / level) - 0.5 * vol * vol * t) / (vol * math.sqrt(t))
    return _N.cdf(d2)
