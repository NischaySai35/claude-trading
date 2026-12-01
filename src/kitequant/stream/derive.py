"""Per-second derived datasets from a recorded tick day (25 Nov 2026).

`kq ticks-derive DAY` turns data/raw/<day>/ticks-*.jsonl.gz into
data/derived/seconds/<day>/:
  options.parquet  - every NIFTY option, every second: bid, ask, mid, spread, ltp, volume, OI,
                     futures price, time to expiry, IV, delta, gamma, theta (per day), vega (per
                     1 vol point)
  features.parquet - the streaming brain's 140 multi-timescale features, every second
This is the training/research table for the seconds-level brain (Kite has no historical ticks:
every hour we record is an hour we own).
"""

# REUSE-CHECKED: derive|seconds dataset|greeks across src -> stream/vecpricing.py has price, vega
# and IV (reused); stream/features.run_features drives the feature engine (reused). No module
# writes per-second option greeks + features to parquet, so this is new.

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import ndtr

from kitequant.stream.book import SecondBook, Universe
from kitequant.stream.features import FeatureEngine
from kitequant.stream.fills import R, TRADING_YEAR_MIN, trading_years
from kitequant.stream.ticks import ReplaySource, batch_end
from kitequant.stream.vecpricing import black76_vega, implied_vol

OUT = Path("data") / "derived" / "seconds"
_SQ2PI = math.sqrt(2 * math.pi)


def greeks(f: np.ndarray, k: np.ndarray, t: np.ndarray, iv: np.ndarray, is_call: np.ndarray
           ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Black-76 delta, gamma, theta (Rs per trading day), vega (per 1 vol point)."""
    st = np.sqrt(np.maximum(t, 1e-9))
    sq = np.maximum(iv * st, 1e-9)
    d1 = (np.log(f / k) + 0.5 * sq * sq) / sq
    df = np.exp(-R * t)
    pdf = np.exp(-0.5 * d1 * d1) / _SQ2PI
    delta = np.where(is_call, df * ndtr(d1), -df * ndtr(-d1))
    gamma = df * pdf / (f * sq)
    theta_y = -df * f * pdf * iv / (2 * st)  # per trading year (r term negligible intraday)
    theta_d = theta_y / 252.0
    vega = black76_vega(f, k, t, iv, R) / 100.0
    return delta, gamma, theta_d, vega


def derive_day(day: date, root: Path = Path("data") / "raw", out: Path = OUT,
               every_s: int = 1) -> dict[str, int]:
    src = ReplaySource(day, root=root)
    uni = Universe.from_instruments(src.instruments)
    book = SecondBook(uni)
    fe = FeatureEngine(uni)
    opt = uni.slots_of("opt")
    k = uni.strike[opt]
    is_call = uni.is_call[opt]
    exp = uni.expiry[opt]
    syms = np.array([uni.syms[i] for i in opt])
    o_rows: list[pd.DataFrame] = []
    f_rows: list[np.ndarray] = []
    f_ts: list[float] = []
    n = 0
    for b in src:
        if not b:
            continue
        book.on_ticks(b)
        ts = batch_end(b)
        book.roll(ts)
        fv = fe.update(book, ts)
        f_rows.append(fv.x.copy())
        f_ts.append(ts)
        n += 1
        if n % every_s:
            continue
        fi = uni.near_fut(ts)
        fut = float(book.mid[fi]) if fi >= 0 and book.mid[fi] > 0 else float(book.last[fi]) if fi >= 0 else math.nan
        if not (fut > 0):
            continue
        bid, ask = book.bid1[opt], book.ask1[opt]
        ok = (bid > 0) & (ask >= bid)
        if not ok.any():
            continue
        mid = np.where(ok, 0.5 * (bid + ask), np.nan)
        t = np.array([trading_years(ts, e, floor_min=1.0) if e == e else math.nan for e in exp])
        fa = np.full(len(opt), fut)
        iv = implied_vol(np.nan_to_num(mid, nan=0.0), fa, k, t, R, is_call)
        d, g, th, vg = greeks(fa, k, t, np.where(iv == iv, iv, 0.15), is_call)
        bad = ~(iv == iv)
        o_rows.append(pd.DataFrame({
            "ts": np.full(len(opt), ts), "symbol": syms, "strike": k.astype(np.float32),
            "cp": np.where(is_call, "CE", "PE"), "bid": bid.astype(np.float32),
            "ask": ask.astype(np.float32), "mid": mid.astype(np.float32),
            "spread": (ask - bid).astype(np.float32), "ltp": book.last[opt].astype(np.float32),
            "vol": book.vol[opt].astype(np.float64), "oi": book.oi[opt].astype(np.float64),
            "fut": np.float32(fut), "t_min": (t * TRADING_YEAR_MIN).astype(np.float32),
            "iv": iv.astype(np.float32),
            "delta": np.where(bad, np.nan, d).astype(np.float32),
            "gamma": np.where(bad, np.nan, g).astype(np.float32),
            "theta_day": np.where(bad, np.nan, th).astype(np.float32),
            "vega_pt": np.where(bad, np.nan, vg).astype(np.float32),
        })[ok])
    d_out = out / str(day)
    d_out.mkdir(parents=True, exist_ok=True)
    od = pd.concat(o_rows, ignore_index=True) if o_rows else pd.DataFrame()
    if not od.empty:
        od["time"] = pd.to_datetime(od["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
        od.to_parquet(d_out / "options.parquet", index=False)
    fd = pd.DataFrame(np.vstack(f_rows), columns=fe.names) if f_rows else pd.DataFrame()
    if not fd.empty:
        fd.insert(0, "time", pd.to_datetime(np.array(f_ts), unit="s", utc=True).tz_convert("Asia/Kolkata"))
        fd.to_parquet(d_out / "features.parquet", index=False)
    return {"seconds": n, "option_rows": len(od), "options": int(len(opt)),
            "features": len(fe.names)}
