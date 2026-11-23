"""Bulk historical data lake (`kq download kite|nse|global|all`). Resumable: re-running skips
what is already on disk. Polite rate limits. Read-only market data; places no orders.

Layout (data/lake/, git-ignored):
  kite/minute/<SYM>.parquet     1-minute OHLCV(+OI) as far back as Kite serves (~2015+):
                                key indices, all 50 NIFTY stocks, all other NSE indices
  kite/futcont/<NAME>.parquet   continuous NIFTY / BANKNIFTY futures, 1-minute with OI
  kite/options/<SYM>.parquet    every live NIFTY/BANKNIFTY option contract (+-12% strikes),
                                1-minute with OI, for its whole life so far
  kite/daily/<SYM>.parquet      daily candles, 10y+, for every NSE equity (~2,000)
  nse/fo/<YYYYMMDD>.csv.zip     F&O bhavcopy: every futures/options contract EOD with OI
  nse/cm/<YYYYMMDD>.csv.zip     equity bhavcopy: every stock EOD
  nse/participant_oi/<DDMMYYYY>.csv   FII / DII / Pro / Client open interest by segment
  nse/participant_vol/<DDMMYYYY>.csv  same, volumes
  global/daily/<TICKER>.parquet US/Asia/Europe indices + futures, crude, gold, USDINR, DXY,
  global/hourly/<TICKER>.parquet  US 10y, VIX, bitcoin (daily: max history; hourly: 730 days)
"""
# REUSE-CHECKED: download|historical|bhavcopy across repo -> brokers/kite.fetch_history fetches
# one instrument's bars for backtests (CSV); this is a resumable multi-source bulk lake (parquet,
# NSE archives, global markets) for research/ML. Reuses kite.client().

from __future__ import annotations

import json
import time as _t
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

LAKE = Path("data") / "lake"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "*/*"}

KEY_INDICES = [
    "NIFTY 50",
    "NIFTY BANK",
    "INDIA VIX",
    "NIFTY FIN SERVICE",
    "NIFTY MID SELECT",
    "NIFTY NEXT 50",
    "NIFTY IT",
    "NIFTY AUTO",
    "NIFTY PHARMA",
    "NIFTY FMCG",
    "NIFTY METAL",
    "NIFTY ENERGY",
    "NIFTY REALTY",
    "NIFTY PSU BANK",
    "NIFTY PVT BANK",
    "NIFTY MEDIA",
    "NIFTY MIDCAP 100",
    "NIFTY SMLCAP 100",
    "NIFTY 500",
]
GLOBAL = [
    "^GSPC",
    "^IXIC",
    "^DJI",
    "^RUT",
    "ES=F",
    "NQ=F",
    "YM=F",
    "^VIX",
    "^TNX",
    "^IRX",
    "CL=F",
    "BZ=F",
    "NG=F",
    "GC=F",
    "SI=F",
    "HG=F",
    "DX-Y.NYB",
    "USDINR=X",
    "EURUSD=X",
    "USDJPY=X",
    "USDCNY=X",
    "^N225",
    "^HSI",
    "000001.SS",
    "^KS11",
    "^TWII",
    "^STI",
    "^AXJO",
    "^FTSE",
    "^GDAXI",
    "^FCHI",
    "^STOXX50E",
    "^NSEI",
    "^NSEBANK",
    "^BSESN",
    "BTC-USD",
    "ETH-USD",
    "EEM",
    "INDA",
    "EPI",
    "TLT",
    "HYG",
]


def _log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def _safe(sym: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in sym)


def _to_parquet(rows: list[dict[str, Any]], path: Path) -> int:
    import pandas as pd

    if not rows:
        return 0
    df = pd.DataFrame(rows).drop_duplicates(subset=["date"]).sort_values("date")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(path)
    return len(df)


# ------------------------------------------------------------------ Kite
class _Kite:
    """Kite historical with a ~2.5 req/s throttle and back-off (limit is 3 req/s)."""

    def __init__(self) -> None:
        from kitequant.brokers.kite import client

        self.k = client()
        self.last = 0.0

    def hist(self, token: int, a: datetime, b: datetime, interval: str, **kw: Any) -> list[Any]:
        for attempt in range(8):
            wait = 0.4 - (_t.monotonic() - self.last)
            if wait > 0:
                _t.sleep(wait)
            self.last = _t.monotonic()
            try:
                return list(self.k.historical_data(token, a, b, interval, **kw))
            except Exception as exc:
                msg = str(exc)
                if "Too many" in msg or "timed out" in msg or "Max retries" in msg:
                    _t.sleep(2 * (attempt + 1))
                    continue
                raise
        return []


def _walk_back(
    kc: _Kite, token: int, interval: str, chunk_days: int, max_years: float, **kw: Any
) -> list[dict[str, Any]]:
    """Fetch backwards in chunks until Kite returns nothing twice in a row."""
    end = datetime.now()
    stop = end - timedelta(days=int(365 * max_years))
    rows: list[dict[str, Any]] = []
    empty = 0
    while end > stop and empty < 2:
        start = max(end - timedelta(days=chunk_days), stop)
        try:
            got = kc.hist(token, start, end, interval, **kw)
        except Exception as exc:
            if "invalid" in str(exc).lower() or "No data" in str(exc):
                break
            _log(f"  chunk {start:%Y-%m-%d} failed: {exc}")
            got = []
        empty = 0 if got else empty + 1
        for r in got:
            r["date"] = (
                r["date"].replace(tzinfo=None) if hasattr(r["date"], "tzinfo") else r["date"]
            )
        rows.extend(got)
        end = start - timedelta(seconds=1)
    return rows


def kite_minute(max_years: float = 12) -> None:
    import csv

    kc = _Kite()
    nse = kc.k.instruments("NSE")
    idx = {r["tradingsymbol"]: int(r["instrument_token"]) for r in nse if r["segment"] == "INDICES"}
    with (Path("config") / "nifty50.csv").open(encoding="utf-8") as fh:
        stocks = [r["Symbol"] for r in csv.DictReader(fh)]
    eq = {r["tradingsymbol"]: int(r["instrument_token"]) for r in nse if r["segment"] == "NSE"}
    plan: list[tuple[str, int]] = [(s, idx[s]) for s in KEY_INDICES if s in idx]
    plan += [(s, eq[s]) for s in stocks if s in eq]
    plan += [(s, t) for s, t in sorted(idx.items()) if s not in KEY_INDICES]
    _log(f"kite minute: {len(plan)} instruments, back to {max_years}y")
    for i, (sym, tok) in enumerate(plan, 1):
        out = LAKE / "kite" / "minute" / f"{_safe(sym)}.parquet"
        if out.exists():
            continue
        rows = _walk_back(kc, tok, "minute", 60, max_years)
        n = _to_parquet(rows, out)
        first = rows and min(r["date"] for r in rows)
        _log(f"[{i}/{len(plan)}] {sym}: {n:,} minute bars from {first}")


def kite_futures_continuous(max_years: float = 12) -> None:
    kc = _Kite()
    nfo = kc.k.instruments("NFO")
    for name in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"):
        futs = sorted(
            (r for r in nfo if r["name"] == name and r["instrument_type"] == "FUT"),
            key=lambda r: r["expiry"],
        )
        if not futs:
            continue
        for interval, chunk, tag in (("minute", 60, "minute"), ("day", 1900, "day")):
            out = LAKE / "kite" / "futcont" / f"{name}_{tag}.parquet"
            if out.exists():
                continue
            rows = _walk_back(
                kc,
                int(futs[0]["instrument_token"]),
                interval,
                chunk,
                max_years,
                continuous=True,
                oi=True,
            )
            _log(f"futcont {name} {tag}: {_to_parquet(rows, out):,} bars")


def kite_options(band: float = 0.12) -> None:
    kc = _Kite()
    nfo = kc.k.instruments("NFO")
    spot = {
        "NIFTY": float(kc.k.ltp(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"]),
        "BANKNIFTY": float(kc.k.ltp(["NSE:NIFTY BANK"])["NSE:NIFTY BANK"]["last_price"]),
    }
    opts = [
        r
        for r in nfo
        if r["name"] in spot
        and r["instrument_type"] in ("CE", "PE")
        and abs(float(r["strike"]) / spot[r["name"]] - 1) <= band
    ]
    opts.sort(key=lambda r: (r["expiry"], r["name"], r["strike"]))
    _log(f"kite options: {len(opts)} live contracts within +-{band:.0%} of spot")
    for i, r in enumerate(opts, 1):
        out = LAKE / "kite" / "options" / f"{r['tradingsymbol']}.parquet"
        if out.exists():
            continue
        rows = _walk_back(kc, int(r["instrument_token"]), "minute", 60, 1.0, oi=True)
        _to_parquet(rows, out)
        if i % 50 == 0:
            _log(f"  options {i}/{len(opts)}")


def kite_daily_all(max_years: float = 15) -> None:
    kc = _Kite()
    eq = [
        r for r in kc.k.instruments("NSE") if r["segment"] == "NSE" and r["instrument_type"] == "EQ"
    ]
    _log(f"kite daily: {len(eq)} NSE equities")
    for i, r in enumerate(eq, 1):
        out = LAKE / "kite" / "daily" / f"{_safe(r['tradingsymbol'])}.parquet"
        if out.exists():
            continue
        rows = _walk_back(kc, int(r["instrument_token"]), "day", 1900, max_years)
        _to_parquet(rows, out)
        if i % 100 == 0:
            _log(f"  daily {i}/{len(eq)}")


# ------------------------------------------------------------------- NSE
def _weekdays(start: date, end: date) -> Iterable[date]:
    d = start
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def _get(session: Any, url: str, out: Path, missing: set[str]) -> str:
    if out.exists():
        return "have"
    if url in missing:
        return "missing"
    alt = url.replace("://archives.nseindia.com", "://nsearchives.nseindia.com")
    if alt != url:  # archives.* refuses some years (403); the nsearchives mirror serves them
        res = _get(session, alt, out, missing)
        if res == "ok":
            return res
    for attempt in range(4):
        try:
            r = session.get(url, headers=UA, timeout=30)
            if r.status_code == 200 and len(r.content) > 200:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(r.content)
                return "ok"
            if r.status_code in (403, 404):
                missing.add(url)
                return "missing"
        except Exception:
            _t.sleep(3 * (attempt + 1))
    return "error"


def nse_archives(start: date = date(2015, 1, 1), end: date | None = None) -> None:
    import requests

    end = end or date.today() - timedelta(days=1)
    s = requests.Session()
    mfile = LAKE / "nse" / "missing.json"
    missing: set[str] = set(json.loads(mfile.read_text("utf-8"))) if mfile.exists() else set()
    root = "https://archives.nseindia.com/content"
    counts: dict[str, int] = {}
    for n, d in enumerate(_weekdays(start, end), 1):
        mon, ymd, dmy = d.strftime("%b").upper(), d.strftime("%Y%m%d"), d.strftime("%d%m%Y")
        if d >= date(2024, 7, 8):
            fo = f"{root}/fo/BhavCopy_NSE_FO_0_0_0_{ymd}_F_0000.csv.zip"
            cm = f"{root}/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
        else:
            fo = f"{root}/historical/DERIVATIVES/{d.year}/{mon}/fo{d:%d}{mon}{d.year}bhav.csv.zip"
            cm = f"{root}/historical/EQUITIES/{d.year}/{mon}/cm{d:%d}{mon}{d.year}bhav.csv.zip"
        jobs = [
            (fo, LAKE / "nse" / "fo" / f"{ymd}.csv.zip"),
            (cm, LAKE / "nse" / "cm" / f"{ymd}.csv.zip"),
            (
                f"{root}/nsccl/fao_participant_oi_{dmy}.csv",
                LAKE / "nse" / "participant_oi" / f"{ymd}.csv",
            ),
            (
                f"{root}/nsccl/fao_participant_vol_{dmy}.csv",
                LAKE / "nse" / "participant_vol" / f"{ymd}.csv",
            ),
        ]
        for url, out in jobs:
            res = _get(s, url, out, missing)
            counts[res] = counts.get(res, 0) + 1
            if res in ("ok", "error"):
                _t.sleep(0.35)
        if n % 50 == 0:
            mfile.parent.mkdir(parents=True, exist_ok=True)
            mfile.write_text(json.dumps(sorted(missing)), "utf-8")
            _log(f"nse {d}: {counts}")
    mfile.write_text(json.dumps(sorted(missing)), "utf-8")
    _log(f"nse done: {counts}")


def bse_archives(start: date = date(2024, 1, 1), end: date | None = None) -> None:
    """BSE F&O UDiFF bhavcopies (SENSEX/BANKEX weekly options; available from Jan 2024).
    BSE answers missing days with an HTML page and status 200, so files are checked by header."""
    import requests

    end = end or date.today() - timedelta(days=1)
    s = requests.Session()
    h = {**UA, "Referer": "https://www.bseindia.com/"}
    mfile = LAKE / "bse" / "missing.json"
    missing: set[str] = set(json.loads(mfile.read_text("utf-8"))) if mfile.exists() else set()
    counts: dict[str, int] = {}
    for n, d in enumerate(_weekdays(start, end), 1):
        ymd = d.strftime("%Y%m%d")
        out = LAKE / "bse" / "fo" / f"{ymd}.csv"
        url = (
            "https://www.bseindia.com/download/Bhavcopy/Derivative/"
            f"BhavCopy_BSE_FO_0_0_0_{ymd}_F_0000.CSV"
        )
        if out.exists():
            res = "have"
        elif ymd in missing:
            res = "missing"
        else:
            res = "error"
            for attempt in range(3):
                try:
                    r = s.get(url, headers=h, timeout=30)
                    if r.status_code == 200 and r.content[:6] == b"TradDt":
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_bytes(r.content)
                        res = "ok"
                    elif r.status_code in (200, 403, 404):
                        missing.add(ymd)
                        res = "missing"
                    break
                except Exception:
                    _t.sleep(3 * (attempt + 1))
            _t.sleep(0.4)
        counts[res] = counts.get(res, 0) + 1
        if n % 50 == 0:
            mfile.parent.mkdir(parents=True, exist_ok=True)
            mfile.write_text(json.dumps(sorted(missing)), "utf-8")
            _log(f"bse {d}: {counts}")
    mfile.parent.mkdir(parents=True, exist_ok=True)
    mfile.write_text(json.dumps(sorted(missing)), "utf-8")
    _log(f"bse done: {counts}")


# ---------------------------------------------------------------- global
def global_markets() -> None:
    import yfinance as yf

    for tk in GLOBAL:
        for period, interval, sub in (("max", "1d", "daily"), ("730d", "1h", "hourly")):
            out = LAKE / "global" / sub / f"{_safe(tk)}.parquet"
            if out.exists():
                continue
            try:
                df = yf.download(
                    tk,
                    period=period,
                    interval=interval,
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                )
                if df is None or df.empty:
                    _log(f"global {tk} {sub}: empty")
                    continue
                if hasattr(df.columns, "levels"):
                    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
                out.parent.mkdir(parents=True, exist_ok=True)
                df.reset_index().to_parquet(out, index=False)
                _log(f"global {tk} {sub}: {len(df):,} rows from {df.index[0]}")
            except Exception as exc:
                _log(f"global {tk} {sub} failed: {exc}")
            _t.sleep(0.5)


def lake_report() -> str:
    lines = []
    total = 0
    for d in sorted(p for p in LAKE.rglob("*") if p.is_dir()):
        files = [f for f in d.iterdir() if f.is_file()]
        if not files:
            continue
        size = sum(f.stat().st_size for f in files)
        total += size
        lines.append(f"{str(d.relative_to(LAKE)):<28}{len(files):>7} files {size / 1e6:>10,.0f} MB")
    lines.append(f"{'TOTAL':<28}{'':>13} {total / 1e9:>10,.2f} GB")
    return "\n".join(lines)
