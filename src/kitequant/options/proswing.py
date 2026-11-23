"""Pro-positioning swing signal (`kq pro-signal`): docs/19.

NSE participant OI (published after each close): when Pro traders' net index futures are extreme
vs their 60-day history, NIFTY tends to move the OTHER way over the next 5-10 days (11 of 12
years positive, 2015-2026). FII net index options agreeing improves it.

Rule (paper): z = (Pro net fut - 60d mean) / 60d std.
  z <= -0.84 and FII options z > 0  -> next morning 09:20 buy a CALL
  z >= +0.84 and FII options z < 0  -> next morning 09:20 buy a PUT
  Option: ~10 trading days to expiry, premium ~Rs 60 (best risk balance, docs/19).
  Hold 5 trading days (stops and trails tested worse). One position at a time.
PAPER ONLY.
"""
# REUSE-CHECKED: participant OI|pro signal across repo -> context_daily.fii_factor is a
# hand-weighted intraday factor (FII futures ratio); this is the validated contrarian Pro z-score
# from research/fii_positioning.py + positioning_options.py.

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

PARTICIPANT_OI = Path("data") / "lake" / "nse" / "participant_oi"
Z_THR, LOOKBACK = 0.84, 60


@dataclass(frozen=True)
class ProSignal:
    day: date
    pro_z: float
    fii_opt_z: float
    action: str  # "BUY CALL" | "BUY PUT" | "NONE"
    reason: str


def _num(x: object) -> float:
    return float(str(x).replace(",", "").strip())


def load_positions(folder: Path = PARTICIPANT_OI) -> list[tuple[date, float, float]]:
    """(day, Pro net index futures, FII net index options) for every participant-OI file."""
    import csv

    out = []
    for f in sorted(folder.glob("*.csv")):
        try:
            rows = list(csv.reader(f.read_text(encoding="utf-8", errors="ignore").splitlines()))
        except OSError:
            continue
        hdr = next((i for i, r in enumerate(rows) if r and r[0].strip() == "Client Type"), None)
        if hdr is None:
            continue
        cols = [c.strip() for c in rows[hdr]]
        vals: dict[str, dict[str, float]] = {}
        for r in rows[hdr + 1:]:
            if not r or r[0].strip() not in ("Pro", "FII"):
                continue
            try:
                vals[r[0].strip()] = {c: _num(v) for c, v in zip(cols[1:], r[1:]) if c}
            except ValueError:
                continue
        if "Pro" not in vals or "FII" not in vals:
            continue
        pro, fii = vals["Pro"], vals["FII"]
        fut = pro["Future Index Long"] - pro["Future Index Short"]
        opt = (fii["Option Index Call Long"] - fii["Option Index Call Short"]
               - fii["Option Index Put Long"] + fii["Option Index Put Short"])
        out.append((date.fromisoformat(f"{f.name[:4]}-{f.name[4:6]}-{f.name[6:8]}"), fut, opt))
    return out


def _z(xs: list[float]) -> float:
    hist, now = xs[-LOOKBACK:], xs[-1]
    m = sum(hist) / len(hist)
    sd = (sum((x - m) ** 2 for x in hist) / (len(hist) - 1)) ** 0.5
    return (now - m) / sd if sd > 0 else 0.0


def signal(rows: list[tuple[date, float, float]]) -> ProSignal:
    if len(rows) < LOOKBACK:
        raise ValueError(f"need {LOOKBACK} days of participant OI, have {len(rows)}")
    d = rows[-1][0]
    pz, fz = _z([r[1] for r in rows]), _z([r[2] for r in rows])
    if pz <= -Z_THR and fz > 0:
        return ProSignal(d, pz, fz, "BUY CALL", "Pros very short (contrarian up), FII options bullish")
    if pz >= Z_THR and fz < 0:
        return ProSignal(d, pz, fz, "BUY PUT", "Pros very long (contrarian down), FII options bearish")
    why = "Pro positioning not extreme" if abs(pz) < Z_THR else "FII options do not confirm"
    return ProSignal(d, pz, fz, "NONE", why)


def active_bias(rows: list[tuple[date, float, float]], window: int = 5) -> tuple[int, ProSignal | None]:
    """Direction of the latest signal issued in the last `window` files (trading days): +1 UP,
    -1 DOWN, 0 none. Feeds the daily brain's Pro gate (SmartConfig.pro_gate)."""
    for back in range(window):
        cut = len(rows) - back
        if cut < LOOKBACK:
            break
        s = signal(rows[:cut])
        if s.action != "NONE":
            return (1 if s.action == "BUY CALL" else -1), s
    return 0, None
