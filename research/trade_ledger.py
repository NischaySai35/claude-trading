"""Build runs/trade_ledger.xlsx: every COUNTED paper trade, per-day and per-brain summaries.

REUSE-CHECKED: xlsx|openpyxl|ledger -> options/condor.py ledger_add/ledger_settle and
options/weekly.py LEDGER track only condor/credit-spread paper positions as jsonl; nothing
aggregates the brains' trade files into a spreadsheet, so this is new.

Counted = trades that went into the user's daily P&L (journal docs/14):
  23 Nov  kq fast (breakout trader) + kq smart (options brain)
  25 Nov  Pro-swing CALL (manual paper ticket)
  26 Nov+ minute brain (runs/lab/minute) + seconds brain v2 (runs/stream)
Persona-lab trades of 25 Nov were experiments and are NOT counted.

Run:  uv run --no-sync python research/trade_ledger.py
Safe while brains run (read-only on runs/, writes only the .xlsx).
"""

from __future__ import annotations

import glob
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs" / "trade_ledger.xlsx"

GREEN = PatternFill("solid", fgColor="E3F4E8")
RED = PatternFill("solid", fgColor="FBE6E6")
HEAD = PatternFill("solid", fgColor="1F3A5F")
HEAD_FONT = Font(bold=True, color="FFFFFF")


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.replace(" IST", "")
    try:
        return datetime.fromisoformat(s).replace(tzinfo=None)
    except ValueError:
        pass
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _jsonl(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_trades() -> list[dict]:
    rows: list[dict] = []

    def add(brain: str, r: dict, opened: str | None, closed: str | None) -> None:
        o, c = _ts(opened), _ts(closed)
        hold = (c - o).total_seconds() if o and c else r.get("hold_s")
        sym = str(r.get("symbol", ""))
        net, ch = r.get("net"), r.get("charges")
        rows.append({
            "day": (o or c).date().isoformat() if (o or c) else r.get("day", ""),
            "brain": brain,
            "symbol": sym,
            "side": r.get("side") or ("CE" if sym.endswith("CE") else "PE"),
            "qty": r.get("qty"),
            "entry_time": o.strftime("%H:%M:%S") if o else "",
            "exit_time": c.strftime("%H:%M:%S") if c else "",
            "hold_s": round(hold) if hold is not None else None,
            "entry": r.get("entry", r.get("entry_price")),
            "exit": r.get("exit", r.get("exit_price")),
            "gross": r.get("gross", round((net or 0) + (ch or 0), 2)),
            "charges": ch,
            "net": net,
            "reason": r.get("reason", r.get("exit_reason", "")),
            "idx_entry": r.get("idx_entry"),
            "idx_exit": r.get("idx_exit"),
        })

    for f in glob.glob(str(ROOT / "runs/fast/trades-*.jsonl")):
        for r in _jsonl(f):
            add("breakout (kq fast)", r, r.get("opened"), r.get("closed"))
    for f in glob.glob(str(ROOT / "runs/smart/trades-*.jsonl")):
        for r in _jsonl(f):
            add("options brain (kq smart)", r, r.get("opened"), r.get("closed"))

    swing = ROOT / "runs/today/pro_swing_2026-11-25.json"
    if swing.exists():
        r = json.loads(swing.read_text("utf-8"))
        if r.get("status") == "CLOSED":
            add("Pro-swing ticket", r, r.get("entry_time"), r.get("exit_time"))

    # minute brain: its trades file flushes only at exit -> also read the live status.json
    minute_seen: set[tuple] = set()
    for f in glob.glob(str(ROOT / "runs/lab/minute/trades-*.jsonl")):
        for r in _jsonl(f):
            minute_seen.add((r.get("symbol"), r.get("opened")))
            add("minute brain", r, r.get("opened"), r.get("closed"))
    st = ROOT / "runs/lab/minute/status.json"
    if st.exists():
        for r in json.loads(st.read_text("utf-8")).get("trade_log") or []:
            key = (r.get("symbol"), r.get("opened")) if isinstance(r, dict) else None
            if key and r.get("net") is not None and key not in minute_seen:
                add("minute brain", r, r.get("opened"), r.get("closed"))

    for f in glob.glob(str(ROOT / "runs/stream/trades-*.jsonl")):
        for r in _jsonl(f):
            add("seconds brain", r, r.get("entry_time"), r.get("exit_time"))

    rows.sort(key=lambda x: (x["day"], x["entry_time"]))
    return rows


def _header(ws, cols: list[str]) -> None:
    ws.append(cols)
    for c in ws[1]:
        c.fill, c.font = HEAD, HEAD_FONT
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"


def _widths(ws, widths: list[int]) -> None:
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def build(rows: list[dict]) -> Workbook:
    wb = Workbook()

    # --- Trades ---
    ws = wb.active
    ws.title = "Trades"
    _header(ws, ["#", "Day", "Brain", "Symbol", "Side", "Qty", "Entry time", "Exit time", "Hold (s)",
                 "Entry", "Exit", "Gross Rs", "Charges Rs", "Net Rs", "Cumulative Rs", "Result",
                 "Exit reason", "NIFTY in", "NIFTY out"])
    cum = 0.0
    for i, r in enumerate(rows, 1):
        cum += r["net"] or 0
        ws.append([i, r["day"], r["brain"], r["symbol"], r["side"], r["qty"], r["entry_time"],
                   r["exit_time"], r["hold_s"], r["entry"], r["exit"], r["gross"], r["charges"],
                   r["net"], round(cum, 2), "WIN" if (r["net"] or 0) > 0 else "LOSS",
                   r["reason"], r["idx_entry"], r["idx_exit"]])
        fill = GREEN if (r["net"] or 0) > 0 else RED
        for c in ws[ws.max_row]:
            c.fill = fill
    for row in ws.iter_rows(min_row=2, min_col=12, max_col=15):
        for c in row:
            c.number_format = "#,##0.00;[Red]-#,##0.00"
    _widths(ws, [4, 11, 24, 22, 5, 5, 10, 10, 8, 8, 8, 10, 10, 10, 13, 7, 32, 9, 9])

    # --- Daily ---
    wd = wb.create_sheet("Daily")
    brains = sorted({r["brain"] for r in rows})
    _header(wd, ["Day", "Trades", "Wins", "Win %", *[f"{b} Rs" for b in brains], "Day net Rs", "Cumulative Rs"])
    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["day"]].append(r)
    cum = 0.0
    for day in sorted(by_day):
        t = by_day[day]
        net = sum(x["net"] or 0 for x in t)
        cum += net
        wins = sum(1 for x in t if (x["net"] or 0) > 0)
        per = [round(sum(x["net"] or 0 for x in t if x["brain"] == b), 2) for b in brains]
        wd.append([day, len(t), wins, wins / len(t), *per, round(net, 2), round(cum, 2)])
        wd.cell(wd.max_row, 5 + len(brains)).fill = GREEN if net > 0 else RED
    for row in wd.iter_rows(min_row=2):
        row[3].number_format = "0%"
        for c in row[4:]:
            c.number_format = "#,##0;[Red]-#,##0"
    _widths(wd, [11, 7, 6, 6, *[16] * len(brains), 11, 13])
    n = wd.max_row
    if n > 1:
        bc = BarChart()
        bc.title, bc.y_axis.title, bc.legend = "Net P&L per day (Rs)", "Rs", None
        bc.add_data(Reference(wd, min_col=5 + len(brains), min_row=1, max_row=n), titles_from_data=True)
        bc.set_categories(Reference(wd, min_col=1, min_row=2, max_row=n))
        bc.height, bc.width = 7, 16
        wd.add_chart(bc, f"A{n + 3}")
        lc = LineChart()
        lc.title, lc.y_axis.title, lc.legend = "Cumulative P&L (Rs)", "Rs", None
        lc.add_data(Reference(wd, min_col=6 + len(brains), min_row=1, max_row=n), titles_from_data=True)
        lc.set_categories(Reference(wd, min_col=1, min_row=2, max_row=n))
        lc.height, lc.width = 7, 16
        wd.add_chart(lc, f"J{n + 3}")

    # --- By brain ---
    wsb = wb.create_sheet("By brain")
    _header(wsb, ["Brain", "Days", "Trades", "Wins", "Win %", "Net Rs", "Avg win Rs", "Avg loss Rs",
                  "Best Rs", "Worst Rs", "Charges Rs", "Avg hold (s)"])
    for b in brains:
        t = [r for r in rows if r["brain"] == b]
        w = [r["net"] for r in t if (r["net"] or 0) > 0]
        lo = [r["net"] for r in t if (r["net"] or 0) <= 0]
        holds = [r["hold_s"] for r in t if r["hold_s"] is not None]
        wsb.append([b, len({r["day"] for r in t}), len(t), len(w), len(w) / len(t),
                    round(sum(r["net"] or 0 for r in t), 2),
                    round(sum(w) / len(w), 2) if w else None, round(sum(lo) / len(lo), 2) if lo else None,
                    max(r["net"] for r in t), min(r["net"] for r in t),
                    round(sum(r["charges"] or 0 for r in t), 2),
                    round(sum(holds) / len(holds)) if holds else None])
    tw = [r for r in rows if (r["net"] or 0) > 0]
    wsb.append(["TOTAL", len({r["day"] for r in rows}), len(rows), len(tw), len(tw) / len(rows) if rows else 0,
                round(sum(r["net"] or 0 for r in rows), 2), None, None, None, None,
                round(sum(r["charges"] or 0 for r in rows), 2), None])
    for c in wsb[wsb.max_row]:
        c.font = Font(bold=True)
    for row in wsb.iter_rows(min_row=2):
        row[4].number_format = "0%"
        for c in row[5:11]:
            c.number_format = "#,##0;[Red]-#,##0"
    _widths(wsb, [24, 6, 7, 6, 6, 10, 10, 10, 9, 9, 10, 11])

    # --- Notes ---
    wn = wb.create_sheet("Notes")
    for line in [
        "All trades are PAPER (no real money).",
        f"Built {datetime.now():%Y-%m-%d %H:%M} by research/trade_ledger.py from runs/*.jsonl.",
        "Counted = trades in the user's daily P&L (see docs/14-trade-journal.md for every post-mortem).",
        "24 Nov was an NSE holiday. 26 Nov had 0 trades (both brains blocked), so it has no row.",
        "25 Nov persona-lab trades were experiments and are not counted.",
        "Since 26 Nov: minute brain and seconds brain each have their own Rs 20k and Rs 500/day loss cap.",
    ]:
        wn.append([line])
    wn.column_dimensions["A"].width = 110
    return wb


def main() -> None:
    rows = load_trades()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    build(rows).save(OUT)
    net = sum(r["net"] or 0 for r in rows)
    print(f"{len(rows)} trades, {len({r['day'] for r in rows})} days with trades, net Rs {net:,.2f} -> {OUT}")


if __name__ == "__main__":
    main()
