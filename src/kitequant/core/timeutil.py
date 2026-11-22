"""IST time helpers. IST has no DST, so a fixed offset avoids a tzdata dependency on Windows."""
# REUSE-CHECKED: IST|timezone|parse_hhmm across repo -> no existing code (new repo)

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_ist() -> datetime:
    return datetime.now(tz=IST)


def parse_hhmm(value: str) -> time:
    hh, mm = value.split(":")
    return time(int(hh), int(mm))


def at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=IST)


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def floor_to_bucket(ts: datetime, minutes: int, anchor: time) -> datetime:
    """Floor `ts` to a bucket of `minutes`, aligned to `anchor` (e.g. 09:15 session open)."""
    ts = to_ist(ts)
    base = at(ts.date(), anchor)
    elapsed = int((ts - base).total_seconds() // 60)
    bucket = (elapsed // minutes) * minutes
    return base + timedelta(minutes=bucket)
