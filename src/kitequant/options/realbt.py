"""REAL-premium backtest of weekly NIFTY option selling from NSE F&O bhavcopies (`kq real-sell`).

No model prices: every premium is the actual NSE closing price of that strike on that day
(data/lake/nse/fo, 2015 onward; NIFTY weekly expiries from 2019). Exits use real closes on
later days, or the expiry settlement (intrinsic value at NIFTY's close on expiry day).

Structures (defined risk only):
  condor     sell OTM call + OTM put at +-`sd` x expected move, buy wings `wing` points further
  put_spread / call_spread   one side only (e.g. tilted by trend)
Entry at the close `dte` trading days before expiry. Optional VRP filter: trade only when India
VIX / realised 20-day vol > `vrp_min` (implied richer than realised = premium worth selling).
Optional stop: exit at the close of any day the structure's value reaches `stop_mult` x credit.
Costs: Zerodha charges per leg (today's schedule) + slippage `slip` points per leg per side.
P&L shown for 65 qty (today's lot) so years are comparable.
"""
# REUSE-CHECKED: condor|bhavcopy backtest across repo -> options/sim.py condor_backtest prices
# condors with Black-76 from VIX (model premiums); this replays REAL NSE closing premiums and
# settlements; reuses costs.CostModel and datalake files.

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from kitequant.core.types import Segment, Side
from kitequant.costs import CostModel

FO = Path("data") / "lake" / "nse" / "fo"
DERIVED = Path("data") / "lake" / "derived"
QTY = 65


def build_eod(force: bool = False) -> Any:
    """All NIFTY index options, every day: date, expiry, strike, type, close, settle, oi, vol."""
    import pandas as pd

    DERIVED.mkdir(parents=True, exist_ok=True)
    cache = DERIVED / "nifty_opt_eod.parquet"
    if cache.exists() and not force:
        return pd.read_parquet(cache)
    parts = []
    for f in sorted(FO.glob("*.csv.zip")):
        try:
            z = zipfile.ZipFile(f)
            df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), low_memory=False)
        except Exception:
            continue
        d = pd.Timestamp(f.name[:8])
        if "SYMBOL" in df.columns:
            o = df[
                (df["SYMBOL"].str.strip() == "NIFTY") & (df["INSTRUMENT"].str.strip() == "OPTIDX")
            ]
            part = pd.DataFrame(
                {
                    "expiry": pd.to_datetime(o["EXPIRY_DT"], format="%d-%b-%Y"),
                    "strike": o["STRIKE_PR"].astype(float),
                    "type": o["OPTION_TYP"].str.strip(),
                    "close": o["CLOSE"].astype(float),
                    "settle": o["SETTLE_PR"].astype(float),
                    "oi": o["OPEN_INT"].astype(float),
                    "vol": o["CONTRACTS"].astype(float),
                }
            )
        else:
            o = df[(df["TckrSymb"] == "NIFTY") & (df["FinInstrmTp"] == "IDO")]
            part = pd.DataFrame(
                {
                    "expiry": pd.to_datetime(o["XpryDt"]),
                    "strike": o["StrkPric"].astype(float),
                    "type": o["OptnTp"].str.strip(),
                    "close": o["ClsPric"].astype(float),
                    "settle": o["SttlmPric"].astype(float),
                    "oi": o["OpnIntrst"].astype(float),
                    "vol": o["TtlTradgVol"].astype(float),
                }
            )
        part["date"] = d
        parts.append(part)
    eod = pd.concat(parts, ignore_index=True)
    eod.to_parquet(cache)
    return eod


def nifty_daily() -> Any:
    """NIFTY close and India VIX close per day from the minute lake, plus realised 20d vol."""
    import numpy as np
    import pandas as pd

    m = Path("data") / "lake" / "kite" / "minute"
    nf = pd.read_parquet(m / "NIFTY_50.parquet", columns=["date", "close"])
    vx = pd.read_parquet(m / "INDIA_VIX.parquet", columns=["date", "close"])
    out = pd.DataFrame(
        {
            "nifty": nf.assign(d=pd.to_datetime(nf["date"]).dt.normalize())
            .groupby("d")["close"]
            .last(),
            "vix": vx.assign(d=pd.to_datetime(vx["date"]).dt.normalize())
            .groupby("d")["close"]
            .last(),
        }
    )
    out["rv20"] = np.log(out["nifty"]).diff().rolling(20).std() * np.sqrt(252) * 100
    return out


BSE_FO = Path("data") / "lake" / "bse" / "fo"


def bse_eod(symbol: str = "SENSEX", force: bool = False) -> Any:
    """BSE index options (UDiFF bhavcopies, Jan 2024 on) in build_eod's layout, plus `spot`
    (the underlying's close as BSE reports it on each row)."""
    import pandas as pd

    DERIVED.mkdir(parents=True, exist_ok=True)
    cache = DERIVED / f"{symbol.lower()}_opt_eod.parquet"
    if cache.exists() and not force:
        return pd.read_parquet(cache)
    parts = []
    for f in sorted(BSE_FO.glob("*.csv")):
        try:
            df = pd.read_csv(f, low_memory=False)
        except Exception:
            continue
        o = df[(df["TckrSymb"] == symbol) & (df["FinInstrmTp"] == "IDO")]
        if o.empty:
            continue
        parts.append(
            pd.DataFrame(
                {
                    "date": pd.Timestamp(f.name[:8]),
                    "expiry": pd.to_datetime(o["XpryDt"]),
                    "strike": o["StrkPric"].astype(float),
                    "type": o["OptnTp"].str.strip(),
                    "close": o["ClsPric"].astype(float),
                    "settle": o["SttlmPric"].astype(float),
                    "oi": o["OpnIntrst"].astype(float),
                    "vol": o["TtlTradgVol"].astype(float),
                    "spot": o["UndrlygPric"].astype(float),
                }
            )
        )
    eod = pd.concat(parts, ignore_index=True)
    eod.to_parquet(cache)
    return eod


def bse_daily(eod: Any) -> Any:
    """Underlying close per day from the bhavcopy (in column "nifty" for backtest()), India
    VIX from the minute lake, realised 20-day vol."""
    import numpy as np

    vix = nifty_daily()["vix"]
    spot = eod[eod["spot"] > 0].groupby("date")["spot"].median()
    out = spot.to_frame("nifty").join(vix, how="left")
    out["rv20"] = np.log(out["nifty"]).diff().rolling(20).std() * np.sqrt(252) * 100
    return out


@dataclass(frozen=True)
class SellCfg:
    name: str = "condor"
    structure: str = "condor"  # condor | put_spread | call_spread | trend_spread
    dte: int = 2  # enter at the close this many trading days before expiry
    sd: float = 1.0  # short strikes at +-sd x expected move to expiry
    wing: float = 100.0  # protective wing distance (points)
    vrp_min: float = 0.0  # 0 = off; e.g. 1.2 = only when VIX > 1.2 x realised vol
    stop_mult: float = 0.0  # 0 = hold to expiry; e.g. 2.0 = exit if value >= 2x credit
    slip: float = 0.5  # points per leg per side
    min_price: float = 0.5  # skip legs whose close is below this (illiquid)
    trend_n: int = 20  # trend_spread: compare with the close this many trading days ago


@dataclass
class SellTrade:
    entry: date
    expiry: date
    legs: str
    credit: float
    exit_value: float
    reason: str
    charges: float
    net: float


def _pick(chain: Any, typ: str, target: float) -> Any:
    c = chain[(chain["type"] == typ) & (chain["vol"] > 0) & (chain["close"] > 0)]
    if c.empty:
        return None
    return c.iloc[(c["strike"] - target).abs().argsort().iloc[0]]


def backtest(
    cfg: SellCfg,
    costs: CostModel,
    start: date,
    end: date,
    eod: Any = None,
    daily: Any = None,
    qty: int = QTY,
) -> list[SellTrade]:
    """eod/daily default to NIFTY; pass bse_eod()/bse_daily() for SENSEX (column "nifty" then
    holds the underlying's close)."""
    import math

    import pandas as pd

    eod = build_eod() if eod is None else eod
    daily = nifty_daily() if daily is None else daily
    eod = eod[(eod["date"] >= pd.Timestamp(start)) & (eod["date"] <= pd.Timestamp(end))]
    days = sorted(eod["date"].unique())
    by_day = {d: g for d, g in eod.groupby("date")}
    trades: list[SellTrade] = []
    expiries = sorted(e for e in eod["expiry"].unique() if e <= pd.Timestamp(end))
    for exp in expiries:
        pre = [d for d in days if d < exp]
        if len(pre) < cfg.dte or (exp not in by_day and exp > days[-1]):
            continue
        ed = pre[-cfg.dte] if cfg.dte > 0 else exp
        if ed not in daily.index or exp not in daily.index:
            continue
        spot, vix, rv = daily.loc[ed, ["nifty", "vix", "rv20"]]
        if not (spot > 0 and vix > 0):
            continue
        if cfg.vrp_min and (not rv or vix / rv < cfg.vrp_min):
            continue
        chain = by_day[ed][by_day[ed]["expiry"] == exp]
        if chain.empty:
            continue
        cal_days = max((exp - ed).days, 1)
        em = spot * vix / 100 * math.sqrt(cal_days / 365)
        sides = []
        st = cfg.structure
        if st == "trend_spread":
            hist = daily.loc[:ed, "nifty"].tail(cfg.trend_n + 1)
            st = "put_spread" if hist.iloc[-1] > hist.iloc[0] else "call_spread"
        if st in ("condor", "put_spread"):
            sides.append(("PE", -1))
        if st in ("condor", "call_spread"):
            sides.append(("CE", 1))
        legs, credit, ok = [], 0.0, True
        for typ, sgn in sides:
            short = _pick(chain, typ, spot + sgn * cfg.sd * em)
            if short is None:
                ok = False
                break
            longk = short["strike"] + sgn * cfg.wing
            lng = chain[(chain["type"] == typ) & (chain["strike"] == longk)]
            if lng.empty or short["close"] < cfg.min_price:
                ok = False
                break
            lng = lng.iloc[0]
            credit += short["close"] - lng["close"]
            legs.append((typ, float(short["strike"]), float(longk)))
        if not ok or credit <= 2 * len(legs) * cfg.slip:
            continue
        credit -= 2 * len(legs) * cfg.slip / 2  # entry slippage: half a spread per leg pair
        # walk forward day by day for the optional stop, else settle at expiry
        exit_value, reason = None, "EXPIRY"
        for d in [x for x in days if ed < x < exp]:
            if not cfg.stop_mult:
                break
            ch = by_day[d][by_day[d]["expiry"] == exp]
            val = 0.0
            for typ, ks, kl in legs:
                a = ch[(ch["type"] == typ) & (ch["strike"] == ks)]["close"]
                b = ch[(ch["type"] == typ) & (ch["strike"] == kl)]["close"]
                if a.empty or b.empty:
                    val = float("nan")
                    break
                val += float(a.iloc[0]) - float(b.iloc[0])
            if val == val and val >= cfg.stop_mult * credit:
                exit_value, reason = val + len(legs) * cfg.slip, "STOP"
                break
        if exit_value is None:
            if exp not in daily.index:
                continue
            s_exp = float(daily.loc[exp, "nifty"])
            exit_value = 0.0
            for typ, ks, kl in legs:
                iv_s = max(0.0, s_exp - ks) if typ == "CE" else max(0.0, ks - s_exp)
                iv_l = max(0.0, s_exp - kl) if typ == "CE" else max(0.0, kl - s_exp)
                exit_value += iv_s - iv_l
        n_orders = 2 * len(legs)
        dd = ed.date()
        charges = n_orders * (
            costs.leg(Segment.OPT, Side.SELL, qty, max(credit / len(legs), 0.05), dd).total
        )
        if reason == "STOP":
            charges += n_orders * costs.leg(Segment.OPT, Side.BUY, qty, 1.0, dd).total
        net = round((credit - exit_value) * qty - charges, 2)
        trades.append(
            SellTrade(
                dd,
                exp.date(),
                str(legs),
                round(credit, 2),
                round(exit_value, 2),
                reason,
                round(charges, 2),
                net,
            )
        )
    return trades


def summary(name: str, trades: list[SellTrade]) -> str:
    if not trades:
        return f"{name:<24} no trades"
    net = [t.net for t in trades]
    eq = peak = dd = 0.0
    for x in net:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    wins = sum(1 for x in net if x > 0)
    return (
        f"{name:<24}{len(net):>6}{wins / len(net):>7.0%}{sum(net):>11,.0f}"
        f"{sum(net) / len(net):>9,.0f}{min(net):>10,.0f}{dd:>10,.0f}"
    )


HEADER = (
    f"{'variant':<24}{'trades':>6}{'win%':>7}{'net Rs':>11}{'Rs/trd':>9}{'worst':>10}{'maxDD':>10}"
)
