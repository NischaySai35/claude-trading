"""Kill switch (sticky file flag) shared by the engine, the watchdog and the CLI.

Any process can trip it (`kq kill`, the watchdog, or by creating the file by hand).
Only `kq unkill` with explicit confirmation re-arms trading.
"""
# REUSE-CHECKED: kill switch|KILL file across repo -> engine takes a callable; this is the source

from __future__ import annotations

import json
from pathlib import Path

from kitequant.core.timeutil import now_ist

DEFAULT_KILL_FILE = Path("runs") / "KILL"


def is_killed(path: Path = DEFAULT_KILL_FILE) -> bool:
    return path.exists()


def set_kill(reason: str, path: Path = DEFAULT_KILL_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": now_ist().isoformat(), "reason": reason}), "utf-8")


def clear_kill(path: Path = DEFAULT_KILL_FILE) -> bool:
    if path.exists():
        path.unlink()
        return True
    return False


def kill_reason(path: Path = DEFAULT_KILL_FILE) -> str | None:
    if not path.exists():
        return None
    try:
        return str(json.loads(path.read_text("utf-8")).get("reason"))
    except (json.JSONDecodeError, OSError):
        return "unknown (unreadable kill file)"
