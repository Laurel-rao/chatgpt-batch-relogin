"""Persistent login-job logs for the admin UI.

Entries are stored as JSON Lines under ``data/login_logs.jsonl`` (0600).
Passwords, TOTP secrets, tokens, and OAuth query strings are stripped before
write. List endpoints never return those values.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]+")
_URL_QUERY_RE = re.compile(r"(https?://[^\s?]+)\?[^\s]*", re.IGNORECASE)
_CODE_RE = re.compile(r"\b(code|state|token|password|totp|secret)=([^&\s]+)", re.IGNORECASE)
_LOG_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def sanitize_log_message(message: Any) -> str:
    text = str(message or "").strip()
    text = _URL_QUERY_RE.sub(r"\1?…", text)
    text = _CODE_RE.sub(r"\1=…", text)
    text = _JWT_RE.sub("[token]", text)
    return text[:2000]


def _utc_iso(ts: Optional[float] = None) -> str:
    return time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time())
    )


class LoginLogStore:
    """Append-only login log with newest-first reads."""

    def __init__(self, path, max_entries: int = 5000, screenshot_dir=None):
        self.path = Path(path)
        self.max_entries = max(100, int(max_entries))
        self.screenshot_dir = Path(
            screenshot_dir
            if screenshot_dir is not None
            else self.path.parent / "login_screenshots"
        )
        self._lock = threading.Lock()

    def append(
        self,
        *,
        email: str = "",
        account_id: str = "",
        job_id: str = "",
        step: str = "",
        message: str = "",
        level: str = "info",
        ts: Optional[float] = None,
        page_url: str = "",
        page_title: str = "",
        page_text: str = "",
        screenshot_png: Optional[bytes] = None,
    ) -> dict:
        now = time.time() if ts is None else float(ts)
        entry_id = uuid.uuid4().hex
        screenshot = ""
        if screenshot_png:
            screenshot = self.save_screenshot(entry_id, screenshot_png) or ""
        entry = {
            "id": entry_id,
            "ts": now,
            "ts_iso": _utc_iso(now),
            "email": (email or "").strip(),
            "account_id": (account_id or "").strip(),
            "job_id": (job_id or "").strip(),
            "step": (step or "").strip() or "info",
            "level": level if level in {"info", "warn", "error"} else "info",
            "message": sanitize_log_message(message),
        }
        if page_url:
            entry["page_url"] = sanitize_log_message(page_url)[:500]
        if page_title:
            entry["page_title"] = sanitize_log_message(page_title)[:200]
        if page_text:
            entry["page_text"] = sanitize_log_message(page_text)[:800]
        if screenshot:
            entry["screenshot"] = screenshot
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._trim_locked()
        return entry

    def list(
        self,
        *,
        account_id: str = "",
        email: str = "",
        job_id: str = "",
        limit: int = 200,
    ) -> list[dict]:
        limit = max(1, min(int(limit or 200), 1000))
        account_id = (account_id or "").strip()
        email = (email or "").strip().lower()
        job_id = (job_id or "").strip()
        with self._lock:
            rows = self._read_locked()
        matched: list[dict] = []
        for row in reversed(rows):
            if account_id and row.get("account_id") != account_id:
                continue
            if email and str(row.get("email") or "").strip().lower() != email:
                continue
            if job_id and row.get("job_id") != job_id:
                continue
            matched.append(row)
            if len(matched) >= limit:
                break
        return matched

    def get(self, log_id: str) -> Optional[dict]:
        log_id = (log_id or "").strip()
        if not _LOG_ID_RE.fullmatch(log_id):
            return None
        with self._lock:
            for row in self._read_locked():
                if row.get("id") == log_id:
                    return row
        return None

    def save_screenshot(self, log_id: str, png: bytes) -> Optional[str]:
        log_id = (log_id or "").strip()
        if not png or not _LOG_ID_RE.fullmatch(log_id):
            return None
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.screenshot_dir, 0o700)
        except OSError:
            pass
        path = self.screenshot_path(log_id)
        if path is None:
            return None
        path.write_bytes(png)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return log_id

    def screenshot_path(self, log_id: str) -> Optional[Path]:
        log_id = (log_id or "").strip()
        if not _LOG_ID_RE.fullmatch(log_id):
            return None
        path = (self.screenshot_dir / f"{log_id}.png").resolve()
        try:
            path.relative_to(self.screenshot_dir.resolve())
        except ValueError:
            return None
        return path

    def is_empty(self) -> bool:
        with self._lock:
            return not self._read_locked()

    def seed_from_accounts(self, accounts: list[dict]) -> int:
        """If the log is empty, record each account's latest login result."""
        if not self.is_empty():
            return 0
        written = 0
        for account in accounts:
            status = str(account.get("login_status") or "")
            if status not in {"success", "failed"}:
                continue
            error = account.get("login_error") or ""
            self.append(
                email=str(account.get("email") or ""),
                account_id=str(account.get("id") or ""),
                job_id=str(account.get("job_id") or ""),
                step="result",
                message=(
                    "Login succeeded"
                    if status == "success"
                    else (error or "Login failed")
                ),
                level="info" if status == "success" else "error",
                ts=account.get("last_login_at_ts") or account.get("updated_at_ts"),
            )
            written += 1
        return written

    def _read_locked(self) -> list[dict]:
        if not self.path.is_file():
            return []
        rows: list[dict] = []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def _trim_locked(self) -> None:
        rows = self._read_locked()
        if len(rows) <= self.max_entries:
            return
        keep = rows[-self.max_entries :]
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in keep),
            encoding="utf-8",
        )
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        keep_ids = {
            str(row.get("screenshot") or row.get("id") or "")
            for row in keep
            if row.get("screenshot")
        }
        if self.screenshot_dir.is_dir():
            for path in self.screenshot_dir.glob("*.png"):
                if path.stem not in keep_ids:
                    try:
                        path.unlink()
                    except OSError:
                        pass
