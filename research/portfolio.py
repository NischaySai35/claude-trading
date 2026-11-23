# REUSE-CHECKED: combines the three validated edges; reuses positioning_options.simulate,
# realbt.backtest and scalp_with_bias/daily_rules helpers. No existing multi-strategy book.
"""One account, three edges (2019-02 .. 2026-11, the weekly-expiry era):

  SWING   Pro-positioning swing: signal + FII confirm, premium ~60, 10 DTE, hold 5 days,
          2 lots when |z| >= 1.65 else 1 (docs/19-20). Booked on the exit day.
  WEEKLY  1-DTE trend credit spread + VRP filter on REAL NSE premiums (docs/17). Booked at expiry.
  DAILY   intraday brain on Pro-bias days only: first opening-range break in the bias direction,
          ATM ~4-DTE option, -30% stop, hold to 15:15, 1 trade (docs/19). Model-priced.

Reports, for capital C: annual return %, max drawdown %, % days >= +5% of C, % days below -2.5%
of C (the user's cap), worst day, correlation between the edges, and each edge's share.
"""
from __future__ import annotations

import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, "research")
import positioning_options as po  # noqa: E402
from bigmove_study import b76  # noqa: E402
from daily_rules import bias_table  # noqa: E402

START = pd.Timestamp("2019-02-01")
MIN_PER_YEAR = 375 * 252


def swing_daily() -> pd.Series:
    df = po.simulate(0.84, 60.0, 10, True).sort_values("entry")
    keep, end = [], pd.Timestamp("1900-01-01")
    for _, r in df.iterrows():
        if r.entry > end:
            keep.append(r)
            end = r.entry + pd.tseries.offsets.BDay(5)
    k = pd.DataFrame(keep)
    lots = np.where(k["z"].abs() >= 1.65, 2, 1)
    k["pnl"] = k["hold_5d"] * lots
    k["exit"] = (k["entry"] + pd.tseries.offsets.BDay(4)).dt.normalize()
    return k.groupby("exit")["pnl"].sum()


def weekly_daily() -> pd.Series:
    from kitequant.costs import CostModel
    from kitequant.options.realbt import SellCfg, backtest

    tr = backtest(SellCfg("w", "trend_spread", 1, 0.75, 100.0, 1.2, 0.0),
                  CostModel(backfill_earliest=True), date(2019, 2, 1), date(2026, 11, 20))
    s = pd.Series({pd.Timestamp(t.expiry): t.net for t in tr})
    return s.groupby(level=0).sum()


def daily_brain() -> pd.Series:
    bt = bias_table()
    nf = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet").set_index("date")
    nf = nf[nf.index >= START]
    vxs = pd.read_parquet("data/lake/kite/minute/INDIA_VIX.parquet").set_index("date")["close"]
    out = {}
    for d, g in nf.groupby(nf.index.normalize()):
        if len(g) < 300 or d not in bt:
            continue
        call = bt[d][0] > 0
        c, hi, lo = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
        tm = (g.index.hour * 60 + g.index.minute).to_numpy()
        last = np.where(tm <= 915)[0][-1]
        oh, ol = hi[:15].max(), lo[:15].min()
        hit = np.where(((c > oh) if call else (c < ol)) & (tm >= 570) & (tm <= 840))[0]
        if not len(hit):
            continue
        j = hit[0]
        vx = vxs.reindex(g.index).ffill().bfill().to_numpy()
        t = ((930 - tm[j:last + 1]) + 375 * 4) / MIN_PER_YEAR
        k = round(c[j] / 50) * 50
        val = b76(c[j:last + 1], np.full(last + 1 - j, k), t, 0.85 * vx[j:last + 1] / 100, call)
        r = val / val[0] - 1
        stop = np.where(r <= -0.30)[0]
        ret = -0.30 if len(stop) else r[-1]
        out[d] = ret * val[0] * 65 - 92
    return pd.Series(out)


def main() -> None:
    days = pd.read_parquet("data/lake/kite/minute/NIFTY_50.parquet", columns=["date"])["date"]
    cal = pd.DatetimeIndex(days.dt.normalize().unique())
    cal = cal[cal >= START]
    legs = {"SWING": swing_daily(), "WEEKLY": weekly_daily(), "DAILY": daily_brain()}
    book = pd.DataFrame({k: v.reindex(cal).fillna(0.0) for k, v in legs.items()})
    book["TOTAL"] = book.sum(axis=1)
    yrs = len(cal) / 252
    print(f"{len(cal)} trading days ({yrs:.1f} yrs)\n")
    print("Per edge (1 lot each):")
    for k in ("SWING", "WEEKLY", "DAILY", "TOTAL"):
        x = book[k]
        eq = x.cumsum()
        by = x.groupby(x.index.year).sum()
        active = x[x != 0]
        print(f"  {k:<7} /yr {x.sum() / yrs:>8,.0f} | active days {len(active):>4} | maxDD "
              f"{(eq - eq.cummax()).min():>8,.0f} | worst day {x.min():>7,.0f} | +yrs {(by > 0).sum()}/{len(by)}")
    print("\nDaily-P&L correlation between edges (low = they diversify):")
    print(book[["SWING", "WEEKLY", "DAILY"]].replace(0, np.nan).corr().round(2).to_string())
    print("\nWhole book vs the user's rules, by capital (same 1-lot sizing):")
    x = book["TOTAL"]
    eq = x.cumsum()
    by = x.groupby(x.index.year).sum()
    for cap in (10_000, 25_000, 40_000, 60_000, 100_000):
        dd = (eq - eq.cummax()).min()
        print(f"  Rs {cap:>7,}: return {x.sum() / yrs / cap:>6.0%}/yr | maxDD {dd / cap:>6.0%} of capital | "
              f"days >= +5%: {(x >= 0.05 * cap).mean():>5.1%} | days < -2.5%: {(x < -0.025 * cap).mean():>5.1%}"
              f" | worst year {by.min() / cap:>6.0%}")
    print("\nBy year (Rs):")
    print(book.groupby(book.index.year).sum().round().astype(int).to_string())
    book.to_csv("runs/today/portfolio_book.csv")


if __name__ == "__main__":
    main()
