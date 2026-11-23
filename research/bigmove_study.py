# REUSE-CHECKED: big-move label study; reuses realbt.build_eod (expiries) and the minute lake.
# Black-76 is vectorised here (scipy ndtr) because pricing.black76 is scalar.
"""When does an ATM NIFTY option gain +30% before losing -15% within 60 minutes?

Every 5 minutes 09:20-14:30 (2019-03 .. 2026-11): price the ATM CE and PE with Black-76 at
IV = 0.85 x VIX (calibrated on real closes: research/bigmove_calibrate.py), time in trading
minutes to the nearest weekly expiry, then walk NIFTY's real minute path for 60 minutes.
Label WIN if the option hits +30% before -15% (else LOSS/TIMEOUT). Records ~40 context
features per entry so patterns can be studied (research/bigmove_patterns.py).
Output: data/lake/derived/bigmove_labels.parquet
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.special import ndtr

from kitequant.options.realbt import DERIVED, build_eod

M = "data/lake/kite/minute"
IV_K, TP, SL, H, STEP = 0.85, 0.30, -0.15, 60, 5
MIN_PER_YEAR = 375 * 252


def b76(f: np.ndarray, k: np.ndarray, t: np.ndarray, v: np.ndarray, call: bool) -> np.ndarray:
    t = np.maximum(t, 1e-9)
    sq = v * np.sqrt(t)
    d1 = (np.log(f / k) + 0.5 * sq * sq) / sq
    d2 = d1 - sq
    if call:
        return f * ndtr(d1) - k * ndtr(d2)
    return k * ndtr(-d2) - f * ndtr(-d1)


def load(name: str) -> pd.DataFrame:
    m = pd.read_parquet(f"{M}/{name}.parquet", columns=["date", "open", "high", "low", "close"])
    m = m[m["date"] >= "2019-01-01"]
    m["d"] = m["date"].dt.normalize()
    return m


def main() -> None:
    nf, bn, vx = load("NIFTY_50"), load("NIFTY_BANK"), load("INDIA_VIX")
    bn_close = bn.set_index("date")["close"]
    vx_close = vx.set_index("date")["close"]
    exps = np.array(sorted(build_eod()["expiry"].unique()), dtype="datetime64[ns]")
    days = sorted(nf["d"].unique())
    daily = nf.groupby("d").agg(o=("open", "first"), h=("high", "max"), l=("low", "min"),
                                c=("close", "last"))
    daily["rng"] = (daily["h"] - daily["l"]) / daily["c"]
    daily["rng20"] = daily["rng"].rolling(20).mean().shift(1)
    daily["ret20"] = daily["c"] / daily["c"].shift(20) - 1
    rows = []
    groups = dict(tuple(nf.groupby("d")))
    for i, d in enumerate(days):
        if d < pd.Timestamp("2019-03-01") or i == 0:
            continue
        g = groups[d].reset_index(drop=True)
        if len(g) < 300:
            continue
        nxt = exps[exps >= np.datetime64(d)]
        if not len(nxt):
            continue
        e = pd.Timestamp(nxt[0])
        dte = sum(1 for x in days if d < x <= e)  # trading days after today until expiry
        prev = daily.loc[days[i - 1]]
        c = g["close"].to_numpy()
        hi, lo = g["high"].to_numpy(), g["low"].to_numpy()
        tm = g["date"].dt.hour.to_numpy() * 60 + g["date"].dt.minute.to_numpy()
        vix_d = vx_close.reindex(g["date"]).ffill().bfill().to_numpy()
        bn_d = bn_close.reindex(g["date"]).ffill().bfill().to_numpy()
        orb_h, orb_l = hi[:15].max(), lo[:15].min()
        n = len(c)
        for j in range(5, n - 1, STEP):
            if tm[j] > 14 * 60 + 30:
                break
            end = min(j + H, n - 1)
            path = c[j:end + 1]
            mins_left = (15 * 60 + 30 - tm[j:end + 1]) + 375 * dte
            t = mins_left / MIN_PER_YEAR
            iv = IV_K * vix_d[j] / 100
            k = round(c[j] / 50) * 50
            out = {}
            for side, call in (("ce", True), ("pe", False)):
                val = b76(path, np.full_like(path, k), t, np.full_like(path, iv), call)
                r = val / val[0] - 1
                tp_i = np.argmax(r >= TP) if (r >= TP).any() else 10**6
                sl_i = np.argmax(r <= SL) if (r <= SL).any() else 10**6
                out[f"{side}_win"] = int(tp_i < sl_i)
                out[f"{side}_loss"] = int(sl_i < tp_i)
                out[f"{side}_mins"] = int(min(tp_i, sl_i)) if min(tp_i, sl_i) < 10**6 else H
                out[f"{side}_max"] = float(r.max())
                out[f"{side}_ret"] = TP if tp_i < sl_i else (SL if sl_i < tp_i else float(r[-1]))
                out[f"{side}_prem"] = float(val[0])
            w30 = c[max(0, j - 30):j + 1]
            rows.append({
                "ts": g["date"][j], "d": d, "dte": dte, "tod": tm[j], "wd": d.weekday(),
                "spot": c[j], "vix": vix_d[j],
                "vix_chg_day": vix_d[j] / vix_d[0] - 1,
                "gap": g["open"][0] / prev["c"] - 1,
                "ret_day": c[j] / g["open"][0] - 1,
                "ret5": c[j] / c[j - 5] - 1,
                "ret15": c[j] / c[max(0, j - 15)] - 1,
                "ret30": c[j] / c[max(0, j - 30)] - 1,
                "rng30": (w30.max() - w30.min()) / c[j],
                "rng_day_sofar": (hi[:j + 1].max() - lo[:j + 1].min()) / c[j],
                "prev_rng": prev["rng"], "rng20": prev["rng20"], "ret20d": prev["ret20"],
                "pos_in_day": (c[j] - lo[:j + 1].min()) / max(hi[:j + 1].max() - lo[:j + 1].min(), 1e-9),
                "orb_state": 1 if c[j] > orb_h else (-1 if c[j] < orb_l else 0),
                "bn_lead5": (bn_d[j] / bn_d[j - 5] - 1) - (c[j] / c[j - 5] - 1),
                "dist_k": (c[j] - k) / c[j],
                **out,
            })
        if i % 200 == 0:
            print(f"{d.date()} rows {len(rows):,}", flush=True)
    df = pd.DataFrame(rows)
    df.to_parquet(DERIVED / "bigmove_labels.parquet")
    print("saved", len(df), "| CE win", df.ce_win.mean().round(3), "PE win", df.pe_win.mean().round(3))


if __name__ == "__main__":
    main()
