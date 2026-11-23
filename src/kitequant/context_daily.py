"""Pre-open daily context for the brain: FII index-futures positioning and overnight global cues.

Only information available BEFORE 09:15 on `day` is used (no look-ahead):
- FII: NSE participant-wise OI of the previous trading day (FII index futures long share and
  its 1-day change). FIIs net short index futures = bearish positioning.
- global: last US session (S&P 500 return), US VIX change, crude change, USD/INR change.
  US markets close ~02:30 IST, so the latest daily bar dated before `day` is fully known.
Values are -1 (bearish for NIFTY) .. +1 (bullish).
"""
# REUSE-CHECKED: context|fii|global cue across repo -> brain/context.py builds an LLM text
# context (parked, paid); this computes two numeric pre-open factors for the free smart brain.

from __future__ import annotations

import csv
import io
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

LAKE = Path("data") / "lake"


def _fii_ratio(text: str) -> float | None:
    rows = list(csv.reader(io.StringIO(text)))
    head = next((r for r in rows if r and r[0].strip().lower() == "client type"), None)
    fii = next((r for r in rows if r and r[0].strip().upper() == "FII"), None)
    if not head or not fii:
        return None
    col = {h.strip(): i for i, h in enumerate(head)}
    try:  # some NSE files write "80,776.00"
        lo = float(fii[col["Future Index Long"]].replace(",", "").strip())
        sh = float(fii[col["Future Index Short"]].replace(",", "").strip())
    except (KeyError, ValueError, IndexError):
        return None
    return lo / (lo + sh) if lo + sh else None


def fii_factor(day: date, folder: Path = LAKE / "nse" / "participant_oi") -> dict[str, float]:
    oldest = f"{day - timedelta(days=7):%Y%m%d}"  # stale positioning is worse than none
    files = sorted(f for f in folder.glob("*.csv") if oldest <= f.stem < f"{day:%Y%m%d}")[-2:]
    ratios = [_fii_ratio(f.read_text("utf-8", errors="ignore")) for f in files]
    ratios = [r for r in ratios if r is not None]
    if not ratios:
        return {}
    level = max(-1.0, min(1.0, (ratios[-1] - 0.5) / 0.15))
    chg = math.tanh((ratios[-1] - ratios[0]) / 0.03) if len(ratios) == 2 else 0.0
    return {"fii": round(0.6 * level + 0.4 * chg, 3), "fii_long_share": round(ratios[-1], 3)}


def _last_ret(df: Any, day: date) -> float | None:
    d = df[df["Date"].dt.date < day].tail(2)
    if len(d) < 2 or (day - d["Date"].iloc[-1].date()).days > 5:  # stale cue: ignore
        return None
    a, b = float(d["Close"].iloc[0]), float(d["Close"].iloc[1])
    return b / a - 1 if a else None


def global_factor(
    day: date, folder: Path = LAKE / "global" / "daily", frames: dict[str, Any] | None = None
) -> dict[str, float]:
    import pandas as pd

    def load(name: str) -> Any:
        if frames and name in frames:
            return frames[name]
        f = folder / f"{name}.parquet"
        if not f.exists():
            return None
        df = pd.read_parquet(f)
        df["Date"] = pd.to_datetime(df["Date"]).dt.tz_localize(None)
        return df

    parts = {
        "spx": ("_GSPC", 0.01, 1.0, 0.5),
        "vix": ("_VIX", 0.10, -1.0, 0.15),
        "crude": ("CL_F", 0.03, -1.0, 0.15),
        "inr": ("USDINR_X", 0.004, -1.0, 0.2),
    }
    out: dict[str, float] = {}
    score, wsum = 0.0, 0.0
    for key, (name, scale, sign, w) in parts.items():
        df = load(name)
        r = _last_ret(df, day) if df is not None else None
        if r is None:
            continue
        out[f"{key}_ret"] = round(r, 4)
        score += w * sign * math.tanh(r / scale)
        wsum += w
    if wsum:
        out["global"] = round(score / wsum, 3)
    return out


def daily_context(day: date) -> dict[str, float]:
    ctx = {}
    ctx.update(fii_factor(day))
    ctx.update(global_factor(day))
    return ctx


def refresh_live(day: date) -> dict[str, float]:
    """Live morning: fetch yesterday's participant OI from NSE and the last week of global
    markets from Yahoo, then compute the context (falls back to whatever is on disk)."""
    import requests

    from kitequant.datalake import UA

    folder = LAKE / "nse" / "participant_oi"
    folder.mkdir(parents=True, exist_ok=True)
    d = day - timedelta(days=1)
    for _ in range(6):
        if d.weekday() < 5:
            out = folder / f"{d:%Y%m%d}.csv"
            if not out.exists():
                for host in ("nsearchives", "archives"):
                    url = f"https://{host}.nseindia.com/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"
                    try:
                        r = requests.get(url, headers=UA, timeout=20)
                        if r.status_code == 200 and len(r.content) > 200:
                            out.write_bytes(r.content)
                            break
                    except Exception:
                        continue
        d -= timedelta(days=1)
    frames: dict[str, Any] = {}
    try:
        import pandas as pd
        import yfinance as yf

        for tk, name in (
            ("^GSPC", "_GSPC"),
            ("^VIX", "_VIX"),
            ("CL=F", "CL_F"),
            ("USDINR=X", "USDINR_X"),
        ):
            df = yf.download(
                tk, period="10d", interval="1d", progress=False, auto_adjust=False, threads=False
            )
            if df is not None and not df.empty:
                if hasattr(df.columns, "levels"):
                    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
                df = df.reset_index()
                df["Date"] = pd.to_datetime(df["Date"]).dt.tz_localize(None)
                frames[name] = df
    except Exception as exc:
        print(f"[context] global refresh failed: {exc}")
    ctx = fii_factor(day)
    ctx.update(global_factor(day, frames=frames or None))
    return ctx
