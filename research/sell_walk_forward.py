# REUSE-CHECKED: scratch experiment; uses options/realbt.backtest for every config.
"""Walk-forward virtual paper trading of the weekly credit spread.

Stage 1: run every config over 2019-02..2026-11 once; save all trades.
Stage 2: for each year Y, pick the config with the best P&L on years < Y only, trade it in Y.
"""
import itertools
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date

import pandas as pd

OUT = "runs/today/wf_trades.parquet"
GRID = list(
    itertools.product(
        ["trend_spread"], [1, 2], [0.5, 0.75, 1.0], [50.0, 100.0], [0.0, 1.2], [10, 20, 40]
    )
)


def run(c):
    from kitequant.costs import CostModel
    from kitequant.options.realbt import SellCfg, backtest

    st, dte, sd, wing, vrp, tn = c
    cfg = SellCfg(f"d{dte}_sd{sd}_w{int(wing)}_v{vrp}_t{tn}", st, dte, sd, wing, vrp, 0.0, trend_n=tn)
    tr = backtest(cfg, CostModel(backfill_earliest=True), date(2019, 2, 1), date(2026, 11, 20))
    return pd.DataFrame(
        [{"cfg": cfg.name, "entry": t.entry, "net": t.net, "credit": t.credit} for t in tr]
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["run"]:
        with ProcessPoolExecutor(3) as ex:
            parts = []
            for i, df in enumerate(ex.map(run, GRID)):
                parts.append(df)
                print(f"{i + 1}/{len(GRID)}", flush=True)
        pd.concat(parts).to_parquet(OUT)
    t = pd.read_parquet(OUT)
    t["year"] = pd.to_datetime(t["entry"]).dt.year
    piv = t.pivot_table(index="cfg", columns="year", values="net", aggfunc="sum").fillna(0)
    rows = []
    for y in range(2021, 2027):
        past = piv[[c for c in piv.columns if c < y]].sum(axis=1)
        best = past.idxmax()
        top5 = past.nlargest(5).index
        rows.append(
            {
                "year": y,
                "picked": best,
                "past_net": round(past[best]),
                "oos_net": round(piv.loc[best, y]),
                "top5_avg_oos": round(piv.loc[top5, y].mean()),
                "default_oos": round(piv.loc["d1_sd0.75_w100_v1.2_t20", y]),
                "grid_median": round(piv[y].median()),
                "grid_pos%": round((piv[y] > 0).mean() * 100),
            }
        )
    r = pd.DataFrame(rows)
    print(r.to_string(index=False))
    print("TOTAL oos picked", r.oos_net.sum(), "| top5", r.top5_avg_oos.sum(),
          "| default", r.default_oos.sum(), "| grid median", r.grid_median.sum())
    r.to_csv("runs/today/wf_result.csv", index=False)
