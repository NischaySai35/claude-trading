"""Feature set v2 for the ML direction model: what the model could not see in v1.

- breadth: across the 50 NIFTY stocks (minute data lake), share above the day open, mean and
  dispersion of 5/30-min returns, top-10 heavyweight push, breadth-vs-index divergence
- sectors: IT, financials, auto, pharma, metal, energy, FMCG 5/30-min returns and their
  strength relative to NIFTY
- daily, known before 09:15 (no look-ahead): previous NSE day's NIFTY option PCR and OI tilt
  (F&O bhavcopy), FII index-futures long share and its change (participant OI), and the latest
  global closes strictly before the day (S&P 500, US VIX, crude, USD/INR, Nikkei, Hang Seng)
"""
# REUSE-CHECKED: breadth|sector|pcr daily across repo -> smartopt computes live breadth/global
# for the rule brain; context_daily has a per-day FII/global factor. This builds the same ideas
# as vectorised research features for ml/alpha.py, reusing context_daily._fii_ratio.

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from kitequant.ml.alpha import MIN, _load, build_features

SECTORS = (
    "NIFTY_IT",
    "NIFTY_FIN_SERVICE",
    "NIFTY_AUTO",
    "NIFTY_PHARMA",
    "NIFTY_METAL",
    "NIFTY_ENERGY",
    "NIFTY_FMCG",
)
HEAVY10 = (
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
DERIVED = Path("data") / "lake" / "derived"


def breadth_features(index: Any) -> Any:
    import numpy as np
    import pandas as pd

    with (Path("config") / "nifty50.csv").open(encoding="utf-8") as fh:
        syms = [r["Symbol"] for r in csv.DictReader(fh)]
    n = len(index)
    above, cnt = np.zeros(n), np.zeros(n)
    r5s, r5q, r30s, hv5, hvc = (np.zeros(n) for _ in range(5))
    day = index.normalize()
    for s in syms:
        f = MIN / f"{s.replace('&', '_')}.parquet"
        if not f.exists():
            continue
        st = pd.read_parquet(f, columns=["date", "close"])
        st["date"] = pd.to_datetime(st["date"])
        c = st.set_index("date")["close"].sort_index()
        c = c[~c.index.duplicated()].reindex(index)
        dopen = c.groupby(day).transform("first")
        a = (c > dopen).to_numpy(dtype=float)
        r5 = (c / c.shift(5) - 1).to_numpy()
        r30 = (c / c.shift(30) - 1).to_numpy()
        m = c.notna().to_numpy() & np.isfinite(r5) & np.isfinite(r30)
        above[m] += a[m]
        cnt[m] += 1
        r5s[m] += r5[m]
        r5q[m] += r5[m] ** 2
        r30s[m] += r30[m]
        if s in HEAVY10:
            hv5[m] += r5[m]
            hvc[m] += 1
    cnt[cnt == 0] = np.nan
    hvc[hvc == 0] = np.nan
    out = pd.DataFrame(index=index)
    out["BR_ABOVE_OPEN"] = above / cnt
    out["BR_R5"] = r5s / cnt
    out["BR_DISP5"] = np.sqrt(np.maximum(r5q / cnt - (r5s / cnt) ** 2, 0))
    out["BR_R30"] = r30s / cnt
    out["HEAVY_R5"] = hv5 / hvc
    return out


def pcr_daily() -> Any:
    """NIFTY option put/call OI ratio and OI tilt per day, from NSE F&O bhavcopies (cached)."""
    import io
    import zipfile

    import pandas as pd

    DERIVED.mkdir(parents=True, exist_ok=True)
    cache = DERIVED / "nifty_pcr_daily.parquet"
    if cache.exists():
        return pd.read_parquet(cache)
    rows = []
    for f in sorted((Path("data") / "lake" / "nse" / "fo").glob("*.csv.zip")):
        try:
            z = zipfile.ZipFile(f)
            df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), low_memory=False)
        except Exception:
            continue
        if "SYMBOL" in df.columns:  # old format (to Jul 2024)
            o = df[(df["SYMBOL"].str.strip() == "NIFTY") & (df["INSTRUMENT"] == "OPTIDX")]
            typ, oi, chg = o["OPTION_TYP"], o["OPEN_INT"], o["CHG_IN_OI"]
        else:  # new UDiFF format
            o = df[(df["TckrSymb"] == "NIFTY") & (df["FinInstrmTp"] == "IDO")]
            typ, oi, chg = o["OptnTp"], o["OpnIntrst"], o["ChngInOpnIntrst"]
        ce, pe = oi[typ == "CE"].sum(), oi[typ == "PE"].sum()
        if ce > 0:
            tilt = (chg[typ == "PE"].sum() - chg[typ == "CE"].sum()) / (ce + pe)
            rows.append({"date": pd.Timestamp(f.name[:8]), "PCR": pe / ce, "OI_TILT": tilt})
    out = pd.DataFrame(rows).set_index("date").sort_index()
    out.to_parquet(cache)
    return out


def fii_daily() -> Any:
    import pandas as pd

    from kitequant.context_daily import _fii_ratio

    rows = []
    for f in sorted((Path("data") / "lake" / "nse" / "participant_oi").glob("*.csv")):
        r = _fii_ratio(f.read_text("utf-8", errors="ignore"))
        if r is not None:
            rows.append({"date": pd.Timestamp(f.stem), "FII_LONG": r})
    out = pd.DataFrame(rows).set_index("date").sort_index()
    out["FII_CHG"] = out["FII_LONG"].diff()
    return out


def global_daily() -> Any:
    import pandas as pd

    g = Path("data") / "lake" / "global" / "daily"
    cols = {}
    for name in ("_GSPC", "_VIX", "CL_F", "USDINR_X", "_N225", "_HSI"):
        f = g / f"{name}.parquet"
        if f.exists():
            df = pd.read_parquet(f)
            df["Date"] = pd.to_datetime(df["Date"]).dt.tz_localize(None).dt.normalize()
            s = df.drop_duplicates("Date").set_index("Date")["Close"].astype(float)
            cols[f"G{name}"] = s.pct_change()
    return pd.DataFrame(cols).sort_index()


def daily_features(days: Any) -> Any:
    """Per trading day, only what is known before 09:15 that day."""
    import pandas as pd

    days = pd.DatetimeIndex(sorted(set(days)))
    out = pd.DataFrame(index=days)
    nse = pcr_daily().join(fii_daily(), how="outer").sort_index()
    nse.index = nse.index + pd.Timedelta(days=1)  # day D's EOD file is known from D+1
    out = out.join(nse.reindex(days, method="ffill", tolerance=pd.Timedelta(days=7)))
    glob = global_daily()
    glob.index = glob.index + pd.Timedelta(days=1)  # close of D-1 is known at India open D
    return out.join(glob.reindex(days, method="ffill", tolerance=pd.Timedelta(days=5)))


def build_features_v2(step: int = 5) -> Any:
    f, nf = build_features(step)
    br = breadth_features(nf.index)
    for c in br.columns:
        f[c] = br[c].reindex(f.index)
    f["BR_DIV5"] = f["BR_R5"] - f["ROC5"]
    for s in SECTORS:
        if not (MIN / f"{s}.parquet").exists():
            continue
        sx = _load(s)["close"]
        sx = sx[~sx.index.duplicated()].reindex(nf.index).ffill()
        for w in (5, 30):
            r = (sx / sx.shift(w) - 1).reindex(f.index)
            f[f"{s}_ROC{w}"] = r
            f[f"{s}_REL{w}"] = r - f[f"ROC{w}"]
    d = daily_features(f.index.normalize())
    dj = d.reindex(f.index.normalize())
    dj.index = f.index
    for c in d.columns:
        f[c] = dj[c]
    return f, nf
