"""Append-only JSONL event log. Every decision-relevant event is written here so any
session can be audited and replayed. (ADR-0001: JSONL for the MVP; Arrow/Parquet later.)"""
# REUSE-CHECKED: EventLog|jsonl|json.dumps across repo -> no existing code (new repo)

from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, TextIO


def _default(obj: Any) -> Any:
    if isinstance(obj, datetime | date):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(f"not serialisable: {type(obj)!r}")


class EventLog:
    def __init__(self, path: Path | None) -> None:
        self._seq = 0
        self._fh: TextIO | None = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = path.open("a", encoding="utf-8")

    def write(self, event_type: str, ts: datetime, payload: Any) -> None:
        self._seq += 1
        if self._fh is None:
            return
        record = {"seq": self._seq, "type": event_type, "ts": ts, "data": payload}
        self._fh.write(json.dumps(record, default=_default) + "\n")
        self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def read_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
