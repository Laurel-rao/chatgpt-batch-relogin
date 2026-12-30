"""Persist login jobs so the Jobs tab survives refresh and restart."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Iterable


class JobStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            try:
                if not self.path.is_file():
                    return []
                data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                return []
        jobs = data.get("jobs") if isinstance(data, dict) else data
        if not isinstance(jobs, list):
            return []
        return [item for item in jobs if isinstance(item, dict) and item.get("job_id")]

    def save(self, jobs: Iterable[dict[str, Any]]) -> None:
        payload = {"jobs": list(jobs)}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            tmp = self.path.with_name(f".{self.path.name}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
