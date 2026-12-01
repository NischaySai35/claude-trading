"""Vectorised Black-76 price / vega / implied vol (numpy, safeguarded Newton).

Same model and conventions as `kitequant.options.pricing` (forward F, discount r, t in years,
vol as a decimal) but over arrays, for per-second IV of a whole strike strip.
"""
# REUSE-CHECKED: black76|implied_vol across repo -> options/pricing.py is scalar bisection
# (200 iterations, ~ms per strike); this is the array version used every second.

from __future__ import annotations

import numpy as np
from scipy.special import ndtr

_SQRT_2PI = np.sqrt(2.0 * np.pi)


def black76_price(
    f: np.ndarray, k: np.ndarray, t: np.ndarray, vol: np.ndarray, r: float, is_call: np.ndarray
) -> np.ndarray:
    """Black-76 price, elementwise (arrays broadcast)."""
    f, k, t, vol = (np.asarray(x, dtype=np.float64) for x in (f, k, t, vol))
    sq = np.maximum(vol * np.sqrt(np.maximum(t, 0.0)), 1e-12)
    d1 = (np.log(f / k) + 0.5 * sq * sq) / sq
    d2 = d1 - sq
    df = np.exp(-r * t)
    call = df * (f * ndtr(d1) - k * ndtr(d2))
    put = df * (k * ndtr(-d2) - f * ndtr(-d1))
    return np.asarray(np.where(is_call, call, put))


def black76_vega(
    f: np.ndarray, k: np.ndarray, t: np.ndarray, vol: np.ndarray, r: float
) -> np.ndarray:
    """dPrice/dVol (per 1.00 vol), same for calls and puts."""
    f, k, t, vol = (np.asarray(x, dtype=np.float64) for x in (f, k, t, vol))
    st = np.sqrt(np.maximum(t, 0.0))
    sq = np.maximum(vol * st, 1e-12)
    d1 = (np.log(f / k) + 0.5 * sq * sq) / sq
    return np.asarray(np.exp(-r * t) * f * np.exp(-0.5 * d1 * d1) / _SQRT_2PI * st)


def implied_vol(
    price: np.ndarray,
    f: np.ndarray,
    k: np.ndarray,
    t: np.ndarray,
    r: float,
    is_call: np.ndarray,
    iters: int = 12,
    lo: float = 1e-4,
    hi: float = 5.0,
) -> np.ndarray:
    """Vectorised IV: Newton steps kept inside a shrinking [lo, hi] bracket (bisection fallback).

    Returns nan where the price is non-positive, t <= 0, or outside the no-arbitrage range.
    """
    price, f, k, t = np.broadcast_arrays(
        *(np.asarray(x, dtype=np.float64) for x in (price, f, k, t))
    )
    is_call = np.broadcast_to(np.asarray(is_call, dtype=bool), price.shape)
    out = np.full(price.shape, np.nan)
    ok = (price > 0) & (t > 0) & (f > 0) & (k > 0)
    if not ok.any():
        return out
    p, ff, kk, tt, cc = price[ok], f[ok], k[ok], t[ok], is_call[ok]
    # Solve on the OTM side (put-call parity C - P = df (F - K)): ITM vega/price is ill-conditioned.
    par = np.exp(-r * tt) * (ff - kk)
    itm = np.where(cc, ff > kk, ff < kk)
    otm_p = np.where(cc, p - par, p + par)
    flip = itm & (otm_p > 1e-9)
    p = np.where(flip, otm_p, p)
    cc = np.where(flip, ~cc, cc)
    a = np.full(p.shape, lo)
    b = np.full(p.shape, hi)
    pa = black76_price(ff, kk, tt, a, r, cc)
    pb = black76_price(ff, kk, tt, b, r, cc)
    valid = (p >= pa - 1e-9) & (p <= pb + 1e-9)
    # Brenner-Subrahmanyam start on the time value, clipped into the bracket
    df = np.exp(-r * tt)
    intrinsic = df * np.where(cc, np.maximum(ff - kk, 0.0), np.maximum(kk - ff, 0.0))
    tv = np.maximum(p - intrinsic, 1e-8)
    s = np.clip(tv / (df * ff) * _SQRT_2PI / np.sqrt(tt), lo * 2, hi / 2)
    for _ in range(iters):
        ps = black76_price(ff, kk, tt, s, r, cc)
        diff = ps - p
        a = np.where(diff < 0, s, a)
        b = np.where(diff > 0, s, b)
        v = black76_vega(ff, kk, tt, s, r)
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            step = np.where(v > 1e-12, diff / v, np.inf)
        nxt = s - step
        bad = ~np.isfinite(nxt) | (nxt < a) | (nxt > b)
        done = np.abs(diff) <= 1e-10 * np.maximum(p, 1.0)
        s = np.where(done, s, np.where(bad, 0.5 * (a + b), nxt))
    res = np.where(valid, s, np.nan)
    out[ok] = res
    return out
