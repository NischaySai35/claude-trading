# REUSE-CHECKED: SENSEX run of the weekly spread; reuses realbt.backtest/bse_eod/bse_daily.
"""Does the NIFTY 1-DTE trend credit spread also work on SENSEX weeklies (BSE, 2024 on)?

The NIFTY rule is applied UNCHANGED (scaled: 300-pt wing ~ NIFTY's 100, 20 qty ~ 1 NIFTY lot,
1.5-pt slippage for BSE's wider quotes). A neighbourhood grid checks it is not a lucky point,
and NIFTY over the same dates is shown alongside, plus both combined (two trades a week).
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from kitequant.costs import CostModel
from kitequant.options.realbt import SellCfg, backtest, bse_daily, bse_eod

START, END, QTY_SX = date(2024, 2, 1), date(2026, 11, 20), 20


def frame(trades: list) -> pd.DataFrame:
    return pd.DataFrame([{"entry": t.entry, "net": t.net} for t in trades])


def line(name: str, df: pd.DataFrame) -> str:
    if df.empty:
        return f"{name:<30} no trades"
    y = pd.to_datetime(df["entry"]).dt.year
    eq = df["net"].cumsum()
    dd = (eq - eq.cummax()).min()
    yrs = " ".join(f"{df[y == k].net.sum():>7.0f}" for k in (2024, 2025, 2026))
    return (f"{name:<30}{len(df):>5}{(df.net > 0).mean():>6.0%}{df.net.sum():>9.0f}  {yrs}"
            f"{df.net.min():>8.0f}{dd:>9.0f}")


def main() -> None:
    c = CostModel(backfill_earliest=True)
    eod = bse_eod("SENSEX")
    daily = bse_daily(eod)
    print(f"SENSEX option rows {len(eod):,}, days {eod['date'].nunique()}, "
          f"expiries {eod['expiry'].nunique()}")
    print(f"{'variant':<30}{'n':>5}{'win':>6}{'net':>9}  {'2024':>7} {'2025':>7} {'2026':>7}"
          f"{'worst':>8}{'maxDD':>9}")

    def sx(name: str, st: str, sd: float, wing: float, vrp: float) -> pd.DataFrame:
        cfg = SellCfg(name, st, 1, sd, wing, vrp, 0.0, slip=1.5, min_price=1.5)
        return frame(backtest(cfg, c, START, END, eod=eod, daily=daily, qty=QTY_SX))

    main_sx = sx("main", "trend_spread", 0.75, 300.0, 1.2)
    print(line("SENSEX rule (0.75SD w300 VRP)", main_sx))
    for st in ("put_spread", "call_spread", "condor"):
        print(line(f"SENSEX {st}", sx(st, st, 0.75, 300.0, 1.2)))
    print("-- neighbourhood (trend, 1 DTE) --")
    pos = tot = 0
    for sd in (0.5, 0.75, 1.0):
        for wing in (200.0, 300.0, 400.0):
            for vrp in (0.0, 1.2):
                df = sx("g", "trend_spread", sd, wing, vrp)
                tot += 1
                pos += df.net.sum() > 0
                print(line(f"sd{sd} w{wing:.0f} vrp{vrp}", df))
    print(f"neighbourhood positive: {pos}/{tot}")
    nf = frame(backtest(SellCfg("n", "trend_spread", 1, 0.75, 100.0, 1.2, 0.0), c, START, END))
    print("-- same dates --")
    print(line("NIFTY rule", nf))
    both = pd.concat([nf, main_sx]).sort_values("entry")
    print(line("NIFTY + SENSEX combined", both))


if __name__ == "__main__":
    main()
