"""In-memory status for the background auto-probe loop."""

from __future__ import annotations

import time
from typing import Any, Optional

_STATE: dict[str, Any] = {
    "running": False,
    "last_tick_at": None,
    "last_error": "",
    "due_count": 0,
    "probed_count": 0,
    "relogin_count": 0,
}


def snapshot() -> dict[str, Any]:
    return dict(_STATE)


def mark_loop_started() -> None:
    _STATE["running"] = True
    _STATE["last_error"] = ""


def mark_loop_stopped() -> None:
    _STATE["running"] = False


def mark_tick(
    *,
    due_count: int = 0,
    probed_count: int = 0,
    relogin_count: int = 0,
    error: Optional[str] = None,
) -> None:
    _STATE["last_tick_at"] = time.time()
    _STATE["due_count"] = int(due_count)
    _STATE["probed_count"] = int(probed_count)
    _STATE["relogin_count"] = int(relogin_count)
    _STATE["last_error"] = str(error or "")
