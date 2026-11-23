# REUSE-CHECKED: hindsight "which trade would have made 30%" study + 09:45 predictor. Reuses
# bigmove_study.b76, fii_positioning.load, realbt.build_eod (expiries). New: breadth/global
# morning features and the oracle day labels.
"""Work backwards from the winners.

1. ORACLE (hindsight): every day 2016-2026, buy the ATM CE and the ATM PE at 09:45 (nearest
   expiry, model-priced at 0.85 x live VIX). UP day = the CE hits +30% before -25% by 15:15;
   DOWN day = the PE does. Also the best possible gain of each side from 09:45.
2. What was KNOWN at 09:45: overnight US/global moves (Yahoo daily bars dated before today),
   Pro/FII positioning (yesterday's file), gap, first-30-min NIFTY/BANKNIFTY move and range,
   breadth of the 50 NIFTY stocks at 09:44, VIX level/change, prior-day shape, DTE, weekday.
3. Walk-forward LightGBM (train on earlier years only) -> P(UP day), P(DOWN day) at 09:45.
   Strategy: if the larger probability > THR, buy that side at 09:45, +30% target / -25% stop /
   15:15. Compared with the base rate (always buy, or buy the opening direction).
Output: data/lake/derived/oracle_days.parquet + printed tables.
"""
from __future__ import annotations

import glob
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
from bigmove_study import b76  # noqa: E402
from fii_positioning import load as load_positions  # noqa: E402

from kitequant.options.realbt import DERIVED, build_eod  # noqa: E402

MIN_PER_YEAR, TP, SL = 375 * 252, 0.30, -0.25
M = "data/lake/kite/minute"


def minute(name: str) -> pd.DataFrame:
    m = pd.read_parquet(f"{M}/{name}.parquet", columns=["date", "open", "high", "low", "close"])
    m = m[m["date"] >= "2015-10-01"]
    m["d"] = m["date"].dt.normalize()
    return m


def breadth() -> pd.DataFrame:
    syms = pd.read_csv("config/nifty50.csv")["Symbol"].tolist()
    parts = []
    for s in syms:
        f = f"{M}/{s.replace('&', '_').replace('-', '-')}.parquet"
        if not glob.glob(f):
            continue
        m = minute(f.split("/")[-1][:-8])
        g = m.groupby("d")
        close = g["close"].last()
        at = m[(m["date"].dt.hour == 9) & (m["date"].dt.minute == 44)].set_index("d")["close"]
        parts.append(pd.DataFrame({s: at / close.shift(1) - 1}))
    b = pd.concat(parts, axis=1)
    return pd.DataFrame({"breadth": (b > 0).mean(axis=1), "stocks_ret": b.mean(axis=1),
                         "stocks_disp": b.std(axis=1)})


def global_feats(days: pd.DatetimeIndex) -> pd.DataFrame:
    out = pd.DataFrame(index=days)
    for name in ("ES_F", "NQ_F", "_GSPC", "_IXIC", "_VIX", "DX-Y.NYB", "CL_F", "GC_F", "USDINR_X",
                 "_TNX", "EPI", "INDA", "_HSI", "_N225"):
        g = pd.read_parquet(f"data/lake/global/daily/{name}.parquet")
        s = g.set_index(pd.to_datetime(g["Date"]))["Close"].astype(float).sort_index()
        r = s.pct_change()
        # last bar dated strictly BEFORE the Indian session (US/EU bars of day-1 close before 09:15 IST)
        out[f"g_{name}"] = r.reindex(days, method="ffill").shift(1)
        if name == "_VIX":
            out["g_vix_lvl"] = s.reindex(days, method="ffill").shift(1)
    return out


def oracle_and_features() -> pd.DataFrame:
    nf, bn, vx = minute("NIFTY_50"), minute("NIFTY_BANK"), minute("INDIA_VIX")
    exps = np.array(sorted(build_eod()["expiry"].unique()), dtype="datetime64[ns]")
    days = sorted(nf["d"].unique())
    dly = nf.groupby("d").agg(o=("open", "first"), h=("high", "max"), l=("low", "min"), c=("close", "last"))
    dly["rng"] = (dly.h - dly.l) / dly.c
    bnd = bn.groupby("d").agg(o=("open", "first"), c=("close", "last"))
    vxc = vx.groupby("d")["close"].last()
    p = load_positions()
    pro_z = ((p["fut_Pro"] - p["fut_Pro"].rolling(60).mean()) / p["fut_Pro"].rolling(60).std())
    fii_z = ((p["opt_FII"] - p["opt_FII"].rolling(60).mean()) / p["opt_FII"].rolling(60).std())
    groups = dict(tuple(nf.groupby("d")))
    bgroups = dict(tuple(bn.groupby("d")))
    vgroups = dict(tuple(vx.groupby("d")))
    rows = []
    for i, d in enumerate(days):
        if i < 25 or d < pd.Timestamp("2016-01-01"):
            continue
        g = groups[d].reset_index(drop=True)
        if len(g) < 300 or d not in bgroups or d not in vgroups:
            continue
        tm = g["date"].dt.hour * 60 + g["date"].dt.minute
        j = int(np.argmax(tm.to_numpy() >= 9 * 60 + 45))
        last = int(np.where(tm.to_numpy() <= 915)[0][-1])
        c = g["close"].to_numpy()
        nxt = exps[exps >= np.datetime64(d)]
        if not len(nxt):
            continue
        dte = sum(1 for x in days[i + 1:i + 40] if x <= pd.Timestamp(nxt[0]))
        v = vgroups[d].set_index("date")["close"].reindex(g["date"]).ffill().bfill().to_numpy()
        t = np.maximum(((930 - tm.to_numpy()[j:last + 1]) + 375 * dte) / MIN_PER_YEAR, 1e-7)
        iv = 0.85 * v[j:last + 1] / 100
        k = round(c[j] / 50) * 50
        lab = {}
        for side, call in (("up", True), ("dn", False)):
            val = np.maximum(b76(c[j:last + 1], np.full(last + 1 - j, k), t, iv, call), 0.05)
            r = val / val[0] - 1
            a = np.where(r >= TP)[0]
            b = np.where(r <= SL)[0]
            ta, tb = (a[0] if len(a) else 10**6), (b[0] if len(b) else 10**6)
            lab[side] = int(ta < tb)
            lab[f"{side}_ret"] = TP if ta < tb else (SL if tb < ta else float(r[-1]))
            lab[f"{side}_best"] = float(r.max())
            lab[f"{side}_prem"] = float(val[0])
        prev = dly.loc[days[i - 1]]
        bg = bgroups[d].reset_index(drop=True)
        bj = min(j, len(bg) - 1)
        prev_d = days[i - 1]
        rows.append({
            "d": d, "dte": dte, "wd": d.weekday(), **lab,
            "gap": g["open"][0] / prev.c - 1,
            "r30": c[j] / g["open"][0] - 1,
            "rng30": (g["high"][:j + 1].max() - g["low"][:j + 1].min()) / c[j],
            "rng30_rel": (g["high"][:j + 1].max() - g["low"][:j + 1].min()) / c[j]
            / dly["rng"].iloc[i - 20:i].mean(),
            "loc30": (c[j] - g["low"][:j + 1].min()) / max(g["high"][:j + 1].max() - g["low"][:j + 1].min(), 1e-9),
            "bn_gap": bg["open"][0] / bnd.loc[prev_d, "c"] - 1 if prev_d in bnd.index else 0.0,
            "bn_r30": bg["close"][bj] / bg["open"][0] - 1,
            "vix": v[j], "vix_chg": v[j] / vxc.get(prev_d, v[j]) - 1,
            "prev_ret": prev.c / dly.loc[days[i - 2], "c"] - 1, "prev_rng": prev.rng,
            "prev_loc": (prev.c - prev.l) / max(prev.h - prev.l, 1e-9),
            "ret5": prev.c / dly.loc[days[i - 6], "c"] - 1, "ret20": prev.c / dly.loc[days[i - 21], "c"] - 1,
            "pro_z": pro_z.asof(prev_d) if len(pro_z) else 0.0,
            "fii_z": fii_z.asof(prev_d) if len(fii_z) else 0.0,
        })
        if i % 400 == 0:
            print(d.date(), len(rows), flush=True)
    df = pd.DataFrame(rows).set_index("d")
    df = df.join(breadth(), how="left").join(global_feats(df.index), how="left")
    df.to_parquet(DERIVED / "oracle_days.parquet")
    return df


def walk_forward(df: pd.DataFrame) -> pd.DataFrame:
    import lightgbm as lgb

    X = [c for c in df.columns if not c.startswith(("up", "dn"))]
    params = {"objective": "binary", "learning_rate": 0.03, "num_leaves": 7, "min_data_in_leaf": 40,
              "feature_fraction": 0.8, "bagging_fraction": 0.8, "bagging_freq": 1, "verbose": -1,
              "seed": 7}
    df = df.copy()
    df["p_up"], df["p_dn"] = np.nan, np.nan
    imp = pd.Series(0.0, index=X)
    for y in range(2018, 2027):
        tr, te = df[df.index.year < y], df[df.index.year == y]
        if te.empty:
            continue
        for side in ("up", "dn"):
            m = lgb.train(params, lgb.Dataset(tr[X], tr[side]), num_boost_round=250)
            df.loc[te.index, f"p_{side}"] = m.predict(te[X])
            imp += pd.Series(m.feature_importance("gain"), index=X)
    print("\nTop morning clues (LightGBM gain):", ", ".join(imp.sort_values(ascending=False).head(12).index))
    return df


def main() -> None:
    df = oracle_and_features()
    print(f"\n{len(df)} days. ORACLE (hindsight, buy at 09:45, +30% before -25%):")
    print(f"  CE wins {df.up.mean():.0%} | PE wins {df.dn.mean():.0%} | at least one side "
          f"{((df.up + df.dn) > 0).mean():.0%} | best side gain median "
          f"{df[['up_best', 'dn_best']].max(axis=1).median():.0%}")
    w = walk_forward(df).dropna(subset=["p_up"])
    w["half"] = np.where(w.index.year <= 2021, "18-21", "22-26")
    print(f"\nOut-of-sample 2018-2026 ({len(w)} days). Base: buy CE every day -> win {w.up.mean():.0%}, "
          f"avg {w.up_ret.mean():+.1%}; PE every day -> {w.dn.mean():.0%}, {w.dn_ret.mean():+.1%}")
    for thr in (0.40, 0.45, 0.50, 0.55, 0.60):
        pick_up = (w.p_up >= w.p_dn) & (w.p_up > thr)
        pick_dn = (w.p_dn > w.p_up) & (w.p_dn > thr)
        ret = pd.concat([w.loc[pick_up, "up_ret"], w.loc[pick_dn, "dn_ret"]])
        win = pd.concat([w.loc[pick_up, "up"], w.loc[pick_dn, "dn"]])
        prem = pd.concat([w.loc[pick_up, "up_prem"], w.loc[pick_dn, "dn_prem"]])
        rs = ret * prem * 65 - 92
        half = w.loc[ret.index, "half"]
        print(f"  THR {thr:.2f}: trade {len(ret) / len(w):>4.0%} of days | WIN (+30%) {win.mean():>4.0%} | "
              f"avg {ret.mean():+.1%}/trade | Rs/yr {rs.sum() / 8.9:>8,.0f} | 18-21 {rs[half == '18-21'].sum():>8,.0f} "
              f"22-26 {rs[half == '22-26'].sum():>8,.0f}")
    w.to_parquet(DERIVED / "oracle_days_oos.parquet")


if __name__ == "__main__":
    main()
