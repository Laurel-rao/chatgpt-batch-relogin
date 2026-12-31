"""
account_store.py — account profiles plus sub2api-format JSON export.

Each account profile is stored as one JSON file under ``SAVED_ACCOUNTS_DIR``
(``data/saved_accounts/`` by default, file mode 0600) and keyed by the normalized
email address. It contains:

  * the original login credentials (email, password, TOTP secret),
  * the latest login result (OpenAI token info + sub2api account/group metadata),
  * the latest liveness probe result.

The exported payload matches sub2api's own ``GET /api/v1/admin/accounts/data``
structure, so it can be imported through sub2api's "Import Data" dialog:

    {
      "exported_at": "2026-12-30T12:52:15Z",
      "proxies": [],
      "accounts": [
        {
          "name": "user@example.com",
          "platform": "openai",
          "type": "oauth",
          "credentials": {"access_token": "...", "refresh_token": "...", ...},
          "concurrency": 10,
          "priority": 1,
          "rate_multiplier": 1,
          "load_factor": 10
        }
      ]
    }
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from oauth_core import (
    DEFAULT_ACCOUNT_CONCURRENCY,
    DEFAULT_ACCOUNT_LOAD_FACTOR,
    DEFAULT_ACCOUNT_PRIORITY,
    DEFAULT_ACCOUNT_RATE_MULTIPLIER,
    build_account_credentials,
    normalize_model_mapping,
)

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _utc_iso(ts: Optional[float] = None) -> str:
    return time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time())
    )


def _empty_probe() -> dict:
    return {
        "status": "unknown",
        "message": "",
        "http_status": None,
        "latency_ms": None,
        "checked_at": None,
        "checked_at_ts": None,
        "token_expired": None,
        "email": None,
    }


def parse_timestamp(value: Any) -> Optional[int]:
    """Accept unix seconds or an RFC3339 string and return unix seconds."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    return None


def _positive_number(value: Any, default: int | float, *, as_int: bool = True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return int(default) if as_int else default
    return int(value) if as_int else float(value)


def stored_model_mapping(record: dict) -> dict[str, str]:
    """Return the saved model mapping, if the last login stored one."""
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    return normalize_model_mapping(metadata.get("model_mapping"))


def build_sub2api_export(
    record: dict,
    *,
    now: Optional[float] = None,
    model_mapping: Optional[dict] = None,
) -> dict:
    """Build a one-account payload in sub2api's admin export format."""
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    email = str(record.get("email") or metadata.get("email") or "").strip()

    credentials = build_account_credentials(metadata)
    mapping = normalize_model_mapping(model_mapping) or stored_model_mapping(record)
    if mapping:
        credentials["model_mapping"] = mapping
    if not credentials.get("access_token"):
        raise ValueError("saved account has no access_token")

    account: dict[str, Any] = {
        "name": str(
            record.get("sub2api_account_name")
            or metadata.get("sub2api_account_name")
            or email
            or "OpenAI OAuth Account"
        ),
        "platform": "openai",
        "type": "oauth",
        "credentials": credentials,
    }

    account["concurrency"] = _positive_number(
        metadata.get("sub2api_account_concurrency"), DEFAULT_ACCOUNT_CONCURRENCY
    )
    account["priority"] = _positive_number(
        metadata.get("sub2api_account_priority"), DEFAULT_ACCOUNT_PRIORITY
    )
    account["rate_multiplier"] = _positive_number(
        metadata.get("sub2api_account_rate_multiplier"),
        DEFAULT_ACCOUNT_RATE_MULTIPLIER,
        as_int=False,
    )
    account["load_factor"] = _positive_number(
        metadata.get("sub2api_account_load_factor"), DEFAULT_ACCOUNT_LOAD_FACTOR
    )

    stored_extra = metadata.get("sub2api_account_extra")
    if isinstance(stored_extra, dict) and stored_extra:
        account["extra"] = stored_extra
    else:
        extra: dict[str, str] = {}
        for key in ("email", "name", "privacy_mode"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                extra[key] = value.strip()
        if extra:
            account["extra"] = extra

    account_expires = metadata.get("sub2api_account_expires_at")
    if isinstance(account_expires, (int, float)):
        account["expires_at"] = int(account_expires)
    auto_pause = metadata.get("sub2api_account_auto_pause_on_expired")
    if isinstance(auto_pause, bool):
        account["auto_pause_on_expired"] = auto_pause

    return {
        "exported_at": _utc_iso(now),
        "proxies": [],
        "accounts": [account],
    }


class SavedAccountStore:
    """Account profiles persisted as one JSON file per normalized email."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self._lock = threading.RLock()

    # ── ids / files ────────────────────────────────────────────────────────

    @staticmethod
    def account_id(email: str) -> str:
        normalized = (email or "").strip().lower()
        digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]
        return f"acct-{digest}"

    @staticmethod
    def _valid_id(saved_id: str) -> bool:
        return isinstance(saved_id, str) and bool(_SAFE_ID.fullmatch(saved_id))

    def _record_path(self, saved_id: str) -> Path:
        return self.directory / f"{saved_id}.json"

    def _ensure_dir(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass

    def _write(self, record: dict) -> None:
        self._ensure_dir()
        saved_id = record["id"]
        if not self._valid_id(saved_id):
            raise ValueError("invalid saved account id")
        path = self._record_path(saved_id)
        tmp = self.directory / f".{saved_id}.json.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def _read_file(self, path: Path) -> Optional[dict]:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    @staticmethod
    def _summary(record: dict) -> dict:
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        probe = record.get("probe") if isinstance(record.get("probe"), dict) else {}
        return {
            "id": record.get("id"),
            "email": record.get("email") or metadata.get("email"),
            "has_password": bool(record.get("password")),
            "has_totp": bool(record.get("totp_secret")),
            "created_at": record.get("created_at"),
            "updated_at": record.get("updated_at"),
            "updated_at_ts": record.get("updated_at_ts"),
            "job_id": record.get("job_id"),
            "login_status": record.get("login_status") or "unknown",
            "login_error": record.get("login_error"),
            "auto_relogin_attempts": int(record.get("auto_relogin_attempts") or 0),
            "next_probe_at_ts": record.get("next_probe_at_ts"),
            "last_login_at": record.get("last_login_at"),
            "last_login_at_ts": record.get("last_login_at_ts"),
            "has_login": bool(metadata.get("access_token")),
            "sub2api_account_id": metadata.get("sub2api_account_id"),
            "sub2api_account_name": metadata.get("sub2api_account_name"),
            "sub2api_group_id": metadata.get("sub2api_group_id"),
            "sub2api_group_name": metadata.get("sub2api_group_name"),
            "chatgpt_account_id": metadata.get("chatgpt_account_id"),
            "plan_type": metadata.get("plan_type"),
            "expires_at": parse_timestamp(metadata.get("expires_at")),
            "probe": {
                "status": probe.get("status") or "unknown",
                "message": probe.get("message") or "",
                "http_status": probe.get("http_status"),
                "latency_ms": probe.get("latency_ms"),
                "checked_at": probe.get("checked_at"),
                "checked_at_ts": probe.get("checked_at_ts"),
                "token_expired": probe.get("token_expired"),
                "email": probe.get("email"),
            },
        }

    # ── reads ──────────────────────────────────────────────────────────────

    def get(self, saved_id: str) -> Optional[dict]:
        if not self._valid_id(saved_id):
            return None
        with self._lock:
            path = self._record_path(saved_id)
            if not path.is_file():
                return None
            return self._read_file(path)

    def get_by_email(self, email: str) -> Optional[dict]:
        if not (email or "").strip():
            return None
        return self.get(self.account_id(email))

    def list(self) -> list[dict]:
        """Summaries (never including passwords, TOTP secrets or tokens), newest first."""
        with self._lock:
            if not self.directory.is_dir():
                return []
            records = []
            for path in self.directory.glob("*.json"):
                if path.name.startswith("."):
                    continue
                record = self._read_file(path)
                if record and isinstance(record.get("id"), str) and self._valid_id(record["id"]):
                    records.append(record)
            records.sort(
                key=lambda r: float(r.get("updated_at_ts") or r.get("created_at_ts") or 0),
                reverse=True,
            )
            return [self._summary(r) for r in records]

    # ── credential + login state ───────────────────────────────────────────

    def upsert_credentials(
        self,
        email: str,
        password: str,
        totp_secret: str = "",
        job_id: Optional[str] = None,
    ) -> dict:
        """Record the original credentials when a login job is submitted."""
        email = (email or "").strip()
        if not email:
            raise ValueError("email is required")
        saved_id = self.account_id(email)
        now = time.time()
        with self._lock:
            record = self.get(saved_id)
            if record is None:
                record = {
                    "id": saved_id,
                    "email": email,
                    "created_at": _utc_iso(now),
                    "created_at_ts": now,
                    "metadata": None,
                    "probe": _empty_probe(),
                }
            record["email"] = email
            record["password"] = password or ""
            record["totp_secret"] = (totp_secret or "").strip()
            record["job_id"] = job_id
            record["login_status"] = "pending"
            record["login_error"] = None
            record["updated_at"] = _utc_iso(now)
            record["updated_at_ts"] = now
            self._write(record)
            return self._summary(record)

    def _record_for_login(self, email: str, job_id: Optional[str]) -> dict:
        record = self.get_by_email(email)
        now = time.time()
        if record is None:
            normalized = (email or "").strip()
            record = {
                "id": self.account_id(normalized),
                "email": normalized,
                "password": "",
                "totp_secret": "",
                "created_at": _utc_iso(now),
                "created_at_ts": now,
                "metadata": None,
                "probe": _empty_probe(),
            }
        record["job_id"] = job_id
        record["updated_at"] = _utc_iso(now)
        record["updated_at_ts"] = now
        return record

    def mark_login_success(self, email: str, job_id: str, metadata: dict) -> dict:
        with self._lock:
            record = self._record_for_login(email, job_id)
            now = time.time()
            record["login_status"] = "success"
            record["login_error"] = None
            record["auto_relogin_attempts"] = 0
            record["last_login_at"] = _utc_iso(now)
            record["last_login_at_ts"] = now
            record["metadata"] = metadata or {}
            record["probe"] = _empty_probe()
            self._write(record)
            return self._summary(record)

    def mark_login_failed(self, email: str, job_id: str, error: str) -> Optional[dict]:
        with self._lock:
            record = self.get_by_email(email)
            if record is None:
                # No credentials were stored (e.g. a job created outside the API);
                # still record the failure against this email.
                record = self._record_for_login(email, job_id)
            record["job_id"] = job_id
            record["login_status"] = "failed"
            record["login_error"] = str(error or "")[:2000]
            now = time.time()
            record["updated_at"] = _utc_iso(now)
            record["updated_at_ts"] = now
            self._write(record)
            return self._summary(record)

    def set_next_probe_at(self, saved_id: str, next_probe_at_ts: float) -> Optional[dict]:
        with self._lock:
            record = self.get(saved_id)
            if record is None:
                return None
            record["next_probe_at_ts"] = float(next_probe_at_ts)
            self._write(record)
            return self._summary(record)

    def bump_auto_relogin(self, saved_id: str) -> int:
        with self._lock:
            record = self.get(saved_id)
            if record is None:
                return 0
            attempts = int(record.get("auto_relogin_attempts") or 0) + 1
            record["auto_relogin_attempts"] = attempts
            self._write(record)
            return attempts

    def update_probe(self, saved_id: str, probe: dict) -> Optional[dict]:
        with self._lock:
            record = self.get(saved_id)
            if record is None:
                return None
            record["probe"] = dict(probe or {})
            self._write(record)
            return self._summary(record)

    def credentials(self, saved_id: str) -> Optional[dict]:
        """Raw original credentials for copying / re-login (never listed in summaries)."""
        record = self.get(saved_id)
        if record is None:
            return None
        email = record.get("email") or ""
        password = record.get("password") or ""
        totp_secret = record.get("totp_secret") or ""
        line = f"{email}----{password}"
        if totp_secret:
            line += f"----{totp_secret}"
        return {
            "id": saved_id,
            "email": email,
            "password": password,
            "totp_secret": totp_secret,
            "credentials_line": line,
        }

    # ── export / delete ────────────────────────────────────────────────────

    def export_payload(
        self,
        saved_id: str,
        *,
        model_mapping: Optional[dict] = None,
    ) -> Optional[dict]:
        record = self.get(saved_id)
        if record is None:
            return None
        return build_sub2api_export(record, model_mapping=model_mapping)

    def merge_metadata(self, saved_id: str, patch: dict) -> Optional[dict]:
        """Merge non-empty metadata fields into a saved account profile."""
        if not isinstance(patch, dict) or not patch:
            return self.get(saved_id)
        with self._lock:
            record = self.get(saved_id)
            if record is None:
                return None
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            metadata = dict(metadata)
            metadata.update(patch)
            record["metadata"] = metadata
            now = time.time()
            record["updated_at"] = _utc_iso(now)
            record["updated_at_ts"] = now
            self._write(record)
            return record

    def delete(self, saved_id: str) -> bool:
        if not self._valid_id(saved_id):
            return False
        with self._lock:
            path = self._record_path(saved_id)
            if not path.is_file():
                return False
            path.unlink()
            return True
