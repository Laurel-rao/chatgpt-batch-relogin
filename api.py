"""
api.py — FastAPI service for ChatGPT auth token retrieval + CliProxyAPI admin management.

JSON APIs live under /api. Admin login uses a session cookie or ADMIN_API_TOKEN.
GET /api/health, POST /api/auth/login and GET /api/auth/session are public;
every other /api/* route requires authentication.

Design:
  -- Auth --
  POST /api/auth/login    → Username/password login; sets c2t_session and returns csrf_token.
  GET  /api/auth/session  → Current cookie session (always 200).
  POST /api/auth/logout   → Clear the session cookie.

  -- Token Retrieval (sub2api OpenAI OAuth via Patchright) --
  POST /api/token         → Enqueues a login job, returns job_id immediately (non-blocking).
  POST /api/token/batch   → Enqueues one login job per account line/list item.
  GET  /api/job/{job_id}  → Poll for job status, token and metadata.
  DELETE /api/job/{job_id}→ Remove a completed job.
  GET  /api/health        → Liveness check + sub2api configuration flags (public).

  -- Admin: sub2api --
  GET    /api/admin/sub2api/config        → Non-sensitive sub2api configuration summary.
  POST   /api/admin/sub2api/probe         → Probe sub2api reachability and admin auth.
  GET    /api/admin/notify/config         → Non-sensitive notification configuration.
  PUT    /api/admin/notify/config         → Save webhook / WeCom / email notify settings.
  POST   /api/admin/notify/test           → Send a test notification through selected channels.

  -- Admin: Account Management --
  GET    /api/admin/accounts              → List all auth JSON files from auth-dir with metadata.
  DELETE /api/admin/accounts/{filename}   → Remove an auth file from auth-dir.
  PATCH  /api/admin/accounts/{filename}   → Toggle 'disabled' flag on an auth file.

  -- Admin: Config Management --
  GET   /api/admin/config                 → Read cliproxyapi config.yaml, return as JSON.
  PUT   /api/admin/config                 → Write full config.yaml from JSON body.
  PATCH /api/admin/config                 → Update specific top-level fields in config.yaml.
  POST  /api/admin/cliproxy/restart       → Reload cliproxyapi (systemctl --user restart).
  GET   /api/admin/cliproxy/status        → Check if cliproxyapi service is running.

  -- Admin UI --
  GET /admin            → Serve the built React admin dashboard (frontend/dist), or the legacy admin_ui fallback.
  GET /admin/assets/*   → Serve the built frontend assets.
  GET /admin/static/*   → Serve legacy admin UI static assets.

Concurrency:
  A semaphore (MAX_CONCURRENT_BROWSERS env var, default 3) caps simultaneous browser instances.

Usage:
  uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
"""

import asyncio
import random
import threading
import uuid
import os
import time
import json
import subprocess
import glob
import re
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path
from typing import Optional, Any

import yaml
from fastapi import FastAPI, HTTPException, Request, APIRouter, Response
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from account_probe import probe_access_token
from account_store import SavedAccountStore, stored_model_mapping
from auto_probe_runtime import (
    mark_loop_started,
    mark_loop_stopped,
    mark_tick,
    snapshot as auto_probe_snapshot,
)
from auto_relogin import (
    auto_relogin_block_reason,
    is_banned_login_error,
    probe_needs_relogin,
)
from auth import COOKIE_NAME, AdminAuth, install_auth_middleware, live_auth
from credential_parse import parse_credential_line as _parse_credential_line
from job_store import JobStore
from login_log import LoginLogStore
from notify import NotifyStore, default_config_path as _default_notify_config_path
from oauth_core import (
    DEFAULT_ACCOUNT_CONCURRENCY,
    DEFAULT_ACCOUNT_PRIORITY,
    DEFAULT_ACCOUNT_WRITE_MODE,
    DEFAULT_PROFILE_DIR,
    Sub2APIClient,
    get_chatgpt_token_oauth,
    normalize_account_write_mode,
    normalize_model_mapping,
    normalize_profile_dir_setting,
)


# ── Config ────────────────────────────────────────────────────────────────────

JOB_TTL = int(os.environ.get("JOB_TTL_SECONDS", str(7 * 24 * 60 * 60)))  # keep jobs 7 days

CLIPROXY_CONFIG_PATH = Path(
    os.environ.get("CLIPROXY_CONFIG_PATH", "/home/pet/cliproxyapi/config.yaml")
)
CLIPROXY_AUTH_DIR = Path(
    os.environ.get("CLIPROXY_AUTH_DIR", os.path.expanduser("~/.cli-proxy-api"))
)
ADMIN_UI_DIR = Path(__file__).parent / "admin_ui"
FRONTEND_DIST_DIR = Path(__file__).parent / "frontend" / "dist"
SAVED_ACCOUNTS_DIR = Path(
    os.environ.get(
        "SAVED_ACCOUNTS_DIR",
        str(Path(__file__).parent / "data" / "saved_accounts"),
    )
)
SAVED_ACCOUNTS_STORE = SavedAccountStore(SAVED_ACCOUNTS_DIR)
LOGIN_LOG_PATH = Path(
    os.environ.get(
        "LOGIN_LOG_PATH",
        str(Path(__file__).parent / "data" / "login_logs.jsonl"),
    )
)
LOGIN_LOG_STORE = LoginLogStore(LOGIN_LOG_PATH)
JOBS_PATH = Path(
    os.environ.get(
        "JOBS_PATH",
        str(Path(__file__).parent / "data" / "jobs.json"),
    )
)
JOB_STORE = JobStore(JOBS_PATH)
NOTIFY_CONFIG_PATH = _default_notify_config_path()
NOTIFY_STORE = NotifyStore(NOTIFY_CONFIG_PATH)
_notify_tasks: set = set()

# sub2api backend configuration — values saved from the Config tab override env defaults.
SUB2API_CONFIG_PATH = Path(
    os.environ.get(
        "SUB2API_CONFIG_PATH",
        str(Path(__file__).parent / "data" / "sub2api_config.json"),
    )
)


def _read_sub2api_config_file() -> dict:
    try:
        if SUB2API_CONFIG_PATH.is_file():
            data = json.loads(SUB2API_CONFIG_PATH.read_text())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


_SUB2API_SAVED_CONFIG = _read_sub2api_config_file()


def _sub2api_setting(key: str, env_value: Any) -> Any:
    """A value saved from the Config tab wins over the env default."""
    if key in _SUB2API_SAVED_CONFIG and _SUB2API_SAVED_CONFIG[key] is not None:
        return _SUB2API_SAVED_CONFIG[key]
    return env_value


def _clamp_max_concurrent(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 3
    return max(1, min(parsed, 10))


MAX_CONCURRENT = _clamp_max_concurrent(
    _sub2api_setting(
        "max_concurrent",
        os.environ.get("MAX_CONCURRENT_BROWSERS", "3"),
    )
)


SUB2API_BASE = str(
    _sub2api_setting("base", os.environ.get("SUB2API_BASE", "http://127.0.0.1:8080"))
).rstrip("/")
SUB2API_ADMIN_TOKEN = str(
    _sub2api_setting("admin_token", os.environ.get("SUB2API_ADMIN_TOKEN", ""))
)
SUB2API_ADMIN_EMAIL = str(
    _sub2api_setting("admin_email", os.environ.get("SUB2API_ADMIN_EMAIL", ""))
)
SUB2API_ADMIN_PASSWORD = str(
    _sub2api_setting("admin_password", os.environ.get("SUB2API_ADMIN_PASSWORD", ""))
)
SUB2API_GROUP_NAME = str(
    _sub2api_setting("group_name", os.environ.get("SUB2API_GROUP_NAME", "codex"))
)
SUB2API_REDIRECT_URI = str(
    _sub2api_setting(
        "redirect_uri",
        os.environ.get(
            "SUB2API_REDIRECT_URI", "http://localhost:1455/auth/callback"
        ),
    )
)
SUB2API_SELECT_BUSINESS = bool(
    _sub2api_setting(
        "select_business",
        os.environ.get("SUB2API_SELECT_BUSINESS", "true").lower()
        in ("1", "true", "yes", "on"),
    )
)
SUB2API_PROFILE_DIR = normalize_profile_dir_setting(
    str(
        _sub2api_setting(
            "profile_dir",
            os.environ.get("SUB2API_PROFILE_DIR", DEFAULT_PROFILE_DIR),
        )
    )
)
SUB2API_HEADLESS = bool(
    _sub2api_setting(
        "headless",
        os.environ.get("SUB2API_HEADLESS", "false").lower()
        in ("1", "true", "yes", "on"),
    )
)


def _clamp_account_concurrency(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = DEFAULT_ACCOUNT_CONCURRENCY
    return max(1, min(parsed, 1000))


def _clamp_account_priority(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = DEFAULT_ACCOUNT_PRIORITY
    return max(0, min(parsed, 1000))


SUB2API_ACCOUNT_CONCURRENCY = _clamp_account_concurrency(
    _sub2api_setting(
        "account_concurrency",
        os.environ.get("SUB2API_ACCOUNT_CONCURRENCY", str(DEFAULT_ACCOUNT_CONCURRENCY)),
    )
)
SUB2API_ACCOUNT_PRIORITY = _clamp_account_priority(
    _sub2api_setting(
        "account_priority",
        os.environ.get("SUB2API_ACCOUNT_PRIORITY", str(DEFAULT_ACCOUNT_PRIORITY)),
    )
)
SUB2API_ACCOUNT_WRITE_MODE = normalize_account_write_mode(
    _sub2api_setting(
        "account_write_mode",
        os.environ.get("SUB2API_ACCOUNT_WRITE_MODE", DEFAULT_ACCOUNT_WRITE_MODE),
    )
)


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _clamp_probe_seconds(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(30, min(parsed, 86400))


def _clamp_relogin_retries(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 3
    return max(0, min(parsed, 20))


AUTO_PROBE_ENABLED = _as_bool(
    _sub2api_setting("auto_probe_enabled", _env_flag("AUTO_PROBE_ENABLED", True)),
    True,
)
AUTO_PROBE_MIN_SECONDS = _clamp_probe_seconds(
    _sub2api_setting(
        "auto_probe_min_seconds",
        os.environ.get("AUTO_PROBE_MIN_SECONDS", "180"),
    ),
    180,
)
AUTO_PROBE_MAX_SECONDS = _clamp_probe_seconds(
    _sub2api_setting(
        "auto_probe_max_seconds",
        os.environ.get("AUTO_PROBE_MAX_SECONDS", "600"),
    ),
    600,
)
if AUTO_PROBE_MAX_SECONDS < AUTO_PROBE_MIN_SECONDS:
    AUTO_PROBE_MAX_SECONDS = AUTO_PROBE_MIN_SECONDS
AUTO_RELOGIN_MAX_RETRIES = _clamp_relogin_retries(
    _sub2api_setting(
        "auto_relogin_max_retries",
        os.environ.get("AUTO_RELOGIN_MAX_RETRIES", "3"),
    )
)


def _current_sub2api_settings() -> dict:
    return {
        "base": SUB2API_BASE,
        "admin_token": SUB2API_ADMIN_TOKEN,
        "admin_email": SUB2API_ADMIN_EMAIL,
        "admin_password": SUB2API_ADMIN_PASSWORD,
        "group_name": SUB2API_GROUP_NAME,
        "redirect_uri": SUB2API_REDIRECT_URI,
        "select_business": SUB2API_SELECT_BUSINESS,
        "profile_dir": SUB2API_PROFILE_DIR,
        "headless": SUB2API_HEADLESS,
        "max_concurrent": MAX_CONCURRENT,
        "account_concurrency": SUB2API_ACCOUNT_CONCURRENCY,
        "account_priority": SUB2API_ACCOUNT_PRIORITY,
        "account_write_mode": SUB2API_ACCOUNT_WRITE_MODE,
        "auto_probe_enabled": AUTO_PROBE_ENABLED,
        "auto_probe_min_seconds": AUTO_PROBE_MIN_SECONDS,
        "auto_probe_max_seconds": AUTO_PROBE_MAX_SECONDS,
        "auto_relogin_max_retries": AUTO_RELOGIN_MAX_RETRIES,
    }


def _persist_sub2api_config() -> None:
    path = SUB2API_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(_current_sub2api_settings(), ensure_ascii=False, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _sub2api_public_config() -> dict:
    return {
        "base": SUB2API_BASE,
        "group_name": SUB2API_GROUP_NAME,
        "redirect_uri": SUB2API_REDIRECT_URI,
        "select_business": SUB2API_SELECT_BUSINESS,
        "profile_dir": SUB2API_PROFILE_DIR,
        "headless": SUB2API_HEADLESS,
        "max_concurrent": MAX_CONCURRENT,
        "account_concurrency": SUB2API_ACCOUNT_CONCURRENCY,
        "account_priority": SUB2API_ACCOUNT_PRIORITY,
        "account_write_mode": SUB2API_ACCOUNT_WRITE_MODE,
        "auto_probe_enabled": AUTO_PROBE_ENABLED,
        "auto_probe_min_seconds": AUTO_PROBE_MIN_SECONDS,
        "auto_probe_max_seconds": AUTO_PROBE_MAX_SECONDS,
        "auto_relogin_max_retries": AUTO_RELOGIN_MAX_RETRIES,
        "admin_email": SUB2API_ADMIN_EMAIL,
        "has_admin_token": bool(SUB2API_ADMIN_TOKEN),
        "has_admin_password": bool(SUB2API_ADMIN_PASSWORD),
        "has_admin_credentials": bool(SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD),
        "config_path": str(SUB2API_CONFIG_PATH),
    }


# ── In-memory job store ────────────────────────────────────────────────────────

class JobStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    DONE     = "done"
    FAILED   = "failed"


class Job:
    __slots__ = (
        "id", "status", "token", "error", "created_at", "finished_at",
        "email", "metadata", "saved_id", "source",
    )

    def __init__(self, job_id: str, email: str = "", source: str = "manual"):
        self.id:          str            = job_id
        self.email:       str            = email
        self.source:      str            = source or "manual"
        self.status:      JobStatus      = JobStatus.PENDING
        self.token:       Optional[str]  = None
        self.error:       Optional[str]  = None
        self.metadata:    Optional[dict] = None
        self.saved_id:    Optional[str]  = None
        self.created_at:  float          = time.time()
        self.finished_at: Optional[float] = None

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        job = cls(
            str(data.get("job_id") or ""),
            email=str(data.get("email") or ""),
            source=str(data.get("source") or "manual"),
        )
        status = str(data.get("status") or JobStatus.PENDING)
        try:
            job.status = JobStatus(status)
        except ValueError:
            job.status = JobStatus.FAILED
        job.token = data.get("token")
        job.error = data.get("error")
        metadata = data.get("metadata")
        job.metadata = metadata if isinstance(metadata, dict) else None
        saved_id = data.get("saved_id")
        job.saved_id = str(saved_id) if saved_id else None
        try:
            job.created_at = float(data.get("created_at") or time.time())
        except (TypeError, ValueError):
            job.created_at = time.time()
        finished = data.get("finished_at")
        try:
            job.finished_at = float(finished) if finished is not None else None
        except (TypeError, ValueError):
            job.finished_at = None
        return job

    def to_dict(self) -> dict:
        return {
            "job_id":      self.id,
            "email":       self.email,
            "source":      self.source,
            "status":      self.status,
            "token":       self.token,
            "error":       self.error,
            "metadata":    self.metadata,
            "saved_id":    self.saved_id,
            "created_at":  self.created_at,
            "finished_at": self.finished_at,
        }


_jobs: dict[str, Job] = {}
_job_tasks: set[asyncio.Task] = set()


def _persist_jobs() -> None:
    try:
        JOB_STORE.save(job.to_dict() for job in _jobs.values())
    except OSError as exc:
        print(f"[!] Failed to persist jobs: {exc}")


def _restore_jobs() -> None:
    restored: dict[str, Job] = {}
    now = time.time()
    cutoff = now - JOB_TTL
    for item in JOB_STORE.load():
        job = Job.from_dict(item)
        if not job.id or job.created_at < cutoff:
            continue
        if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
            job.status = JobStatus.FAILED
            job.error = job.error or "Login interrupted by server restart"
            job.finished_at = job.finished_at or now
        restored[job.id] = job
    _jobs.clear()
    _jobs.update(restored)
    _persist_jobs()


class AdjustableLimiter:
    """Async limiter whose capacity can change while jobs are running."""

    def __init__(self, limit: int):
        self.limit = _clamp_max_concurrent(limit)
        self._in_use = 0
        self._cond: asyncio.Condition | None = None

    def _condition(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def __aenter__(self):
        cond = self._condition()
        async with cond:
            while self._in_use >= self.limit:
                await cond.wait()
            self._in_use += 1
        return self

    async def __aexit__(self, exc_type, exc, tb):
        cond = self._condition()
        async with cond:
            self._in_use = max(0, self._in_use - 1)
            cond.notify_all()

    async def set_limit(self, limit: int) -> None:
        cond = self._condition()
        async with cond:
            self.limit = _clamp_max_concurrent(limit)
            cond.notify_all()


_limiter = AdjustableLimiter(MAX_CONCURRENT)


def _spawn_login_job(*args) -> None:
    task = asyncio.create_task(_run_login_job(*args))
    _job_tasks.add(task)
    task.add_done_callback(_job_tasks.discard)


def _schedule_notify(event: str, *, email: str = "", message: str = "") -> None:
    """Fire a notification in the background. Failures never raise to the caller."""

    def _send() -> None:
        try:
            NOTIFY_STORE.emit(event, email=email, message=message)
        except Exception as exc:
            print(f"[!] Notify failed for {event}: {exc}")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        threading.Thread(target=_send, daemon=True).start()
        return

    async def _run() -> None:
        try:
            await asyncio.to_thread(_send)
        except Exception as exc:
            print(f"[!] Notify failed for {event}: {exc}")

    try:
        task = loop.create_task(_run())
        _notify_tasks.add(task)
        task.add_done_callback(_notify_tasks.discard)
    except Exception as exc:
        print(f"[!] Notify schedule failed for {event}: {exc}")


def _notify_login_result(email: str, *, ok: bool, error: str = "") -> None:
    if ok:
        _schedule_notify("login_success", email=email, message="Login succeeded")
        return
    _schedule_notify("login_failed", email=email, message=error or "Login failed")
    if is_banned_login_error(error):
        _schedule_notify(
            "account_banned",
            email=email,
            message=error or "Account banned or deactivated",
        )


def _email_has_active_job(email: str) -> bool:
    needle = (email or "").strip().lower()
    return any(
        (job.email or "").strip().lower() == needle
        and job.status in (JobStatus.PENDING, JobStatus.RUNNING)
        for job in _jobs.values()
    )


def _random_probe_delay() -> float:
    low = float(AUTO_PROBE_MIN_SECONDS)
    high = float(max(AUTO_PROBE_MAX_SECONDS, AUTO_PROBE_MIN_SECONDS))
    return random.uniform(low, high)


def _schedule_next_probe(saved_id: str, *, delay: Optional[float] = None) -> None:
    wait = _random_probe_delay() if delay is None else max(1.0, float(delay))
    SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() + wait)


def _account_auto_relogin_blocked(summary: dict) -> str:
    return auto_relogin_block_reason(
        login_error=summary.get("login_error"),
        attempts=int(summary.get("auto_relogin_attempts") or 0),
        max_retries=AUTO_RELOGIN_MAX_RETRIES,
        has_password=bool(summary.get("has_password")),
    )


def _enrich_saved_account(summary: dict) -> dict:
    item = dict(summary)
    item["auto_relogin_blocked"] = _account_auto_relogin_blocked(item)
    item["login_banned"] = is_banned_login_error(item.get("login_error"))
    return item


def _enqueue_saved_relogin(record: dict) -> Optional[str]:
    """Queue a re-login from stored credentials. Returns the job id, or None."""
    saved_id = str(record.get("id") or "")
    creds = SAVED_ACCOUNTS_STORE.credentials(saved_id)
    if not creds:
        return None
    email = str(creds.get("email") or "").strip()
    password = str(creds.get("password") or "")
    totp_secret = str(creds.get("totp_secret") or "")
    if not email or not password:
        return None
    if _email_has_active_job(email):
        return None

    job_id = str(uuid.uuid4())
    _jobs[job_id] = Job(job_id, email=email, source="auto_relogin")
    _persist_jobs()
    try:
        SAVED_ACCOUNTS_STORE.upsert_credentials(email, password, totp_secret, job_id)
    except Exception as exc:
        print(f"[!] Failed to save credentials for auto re-login: {exc}")
    SAVED_ACCOUNTS_STORE.bump_auto_relogin(saved_id)
    LOGIN_LOG_STORE.append(
        email=email,
        account_id=saved_id,
        job_id=job_id,
        step="queued",
        message="Auto re-login queued after failed liveness probe",
    )
    _spawn_login_job(job_id, email, password, totp_secret, False, None, None)
    _schedule_notify(
        "auto_relogin",
        email=email,
        message="Auto re-login queued after failed liveness probe",
    )
    return job_id


async def _auto_probe_one(summary: dict) -> None:
    saved_id = str(summary.get("id") or "")
    record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if record is None:
        return

    email = str(record.get("email") or "")
    login_status = str(record.get("login_status") or "")
    if login_status == "pending" or _email_has_active_job(email):
        await asyncio.to_thread(_schedule_next_probe, saved_id)
        return
    # A banned or deactivated account is already terminal. Keep probing it
    # only repeats the same 401 and the same notification.
    if is_banned_login_error(record.get("login_error")):
        await asyncio.to_thread(_schedule_next_probe, saved_id)
        return

    result = await _probe_saved_account(record)
    await asyncio.to_thread(_schedule_next_probe, saved_id)

    if not probe_needs_relogin(result):
        return

    fresh = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if fresh is None:
        return
    summary = SAVED_ACCOUNTS_STORE._summary(fresh)
    probe_message = ""
    probe = fresh.get("probe") if isinstance(fresh.get("probe"), dict) else {}
    probe_message = str(probe.get("message") or "")
    if is_banned_login_error(summary.get("login_error")) or is_banned_login_error(
        probe_message
    ):
        return
    if _account_auto_relogin_blocked(summary):
        return
    _enqueue_saved_relogin(fresh)


async def _auto_probe_due_accounts() -> dict:
    now = time.time()
    accounts = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.list)
    due: list[dict] = []
    for summary in accounts:
        saved_id = str(summary.get("id") or "")
        if not saved_id:
            continue
        next_at = summary.get("next_probe_at_ts")
        try:
            next_ts = float(next_at) if next_at is not None else None
        except (TypeError, ValueError):
            next_ts = None
        if next_ts is None:
            await asyncio.to_thread(_schedule_next_probe, saved_id)
            continue
        if next_ts <= now:
            due.append(summary)

    due.sort(key=lambda item: float(item.get("next_probe_at_ts") or 0))
    probed = 0
    before_jobs = len(_jobs)
    for summary in due[: max(1, MAX_CONCURRENT)]:
        await _auto_probe_one(summary)
        probed += 1
    return {
        "due_count": len(due),
        "probed_count": probed,
        "relogin_count": max(0, len(_jobs) - before_jobs),
    }


def _auto_probe_public_status() -> dict:
    accounts = SAVED_ACCOUNTS_STORE.list()
    stamps = []
    for item in accounts:
        try:
            if item.get("next_probe_at_ts") is not None:
                stamps.append(float(item["next_probe_at_ts"]))
        except (TypeError, ValueError):
            continue
    state = auto_probe_snapshot()
    return {
        "enabled": AUTO_PROBE_ENABLED,
        "running": bool(state.get("running")) and AUTO_PROBE_ENABLED,
        "min_seconds": AUTO_PROBE_MIN_SECONDS,
        "max_seconds": AUTO_PROBE_MAX_SECONDS,
        "max_retries": AUTO_RELOGIN_MAX_RETRIES,
        "account_count": len(accounts),
        "next_probe_at_ts": min(stamps) if stamps else None,
        "last_tick_at": state.get("last_tick_at"),
        "last_error": state.get("last_error") or "",
        "due_count": state.get("due_count") or 0,
        "probed_count": state.get("probed_count") or 0,
        "relogin_count": state.get("relogin_count") or 0,
    }


async def _auto_probe_loop() -> None:
    mark_loop_started()
    try:
        while True:
            try:
                if AUTO_PROBE_ENABLED:
                    result = await _auto_probe_due_accounts()
                    mark_tick(**result)
                else:
                    mark_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[!] Auto probe loop error: {exc}")
                mark_tick(error=str(exc))
            await asyncio.sleep(random.uniform(15, 30))
    finally:
        mark_loop_stopped()


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    _restore_jobs()
    task = asyncio.create_task(_auto_probe_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# ── FastAPI app ───────────────────────────────────────────────────────────────

# Tests replace this object; middleware reads api.AUTH on every request.
# Lazy-init so importing api (pytest collection) does not generate or persist secrets.
AUTH: AdminAuth | None = None

app = FastAPI(
    title="ChatGPT Auth Retrieval & CliProxyAPI Admin",
    description=(
        "Submit credentials to retrieve a ChatGPT access token. "
        "JSON APIs are under /api and require admin login or ADMIN_API_TOKEN, "
        "except GET /api/health and the auth session endpoints. "
        "Also provides admin endpoints to manage CliProxyAPI config and accounts."
    ),
    version="2.0.0",
    lifespan=_app_lifespan,
)

install_auth_middleware(app)
api_router = APIRouter(prefix="/api")

# Mount static assets for admin UI. Prefer the built shadcn frontend when present.
if (FRONTEND_DIST_DIR / "assets").exists():
    app.mount(
        "/admin/assets",
        StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")),
        name="admin-frontend-assets",
    )
if ADMIN_UI_DIR.exists():
    app.mount("/admin/static", StaticFiles(directory=str(ADMIN_UI_DIR / "static")), name="admin-static")


# ── Background worker ─────────────────────────────────────────────────────────

async def _run_login_job(
    job_id: str,
    email: str,
    password: str,
    totp_secret: Optional[str],
    save_to_auth_dir: bool = False,
    sub2api_group: Optional[str] = None,
    select_business: Optional[bool] = None,
) -> None:
    """Acquire the browser semaphore, run the sub2api OAuth flow, update job state.

    The OAuth browser automation is async (Patchright/Playwright), so it runs
    directly on the event loop inside the semaphore instead of a thread pool.

    If save_to_auth_dir is True, the returned access token is persisted as a new
    auth_N.json file in CLIPROXY_AUTH_DIR for use by cliproxyapi.
    """
    job = _jobs[job_id]
    job.status = JobStatus.RUNNING
    _persist_jobs()
    account_id = SAVED_ACCOUNTS_STORE.account_id(email)

    def _log(step: str, message: str, level: str = "info", extra: Optional[dict] = None) -> None:
        try:
            details = extra or {}
            LOGIN_LOG_STORE.append(
                email=email,
                account_id=account_id,
                job_id=job_id,
                step=step,
                message=message,
                level=level,
                page_url=str(details.get("page_url") or ""),
                page_title=str(details.get("page_title") or ""),
                page_text=str(details.get("page_text") or ""),
                screenshot_png=details.get("screenshot_png"),
            )
        except Exception:
            pass

    def _mark_failed(error: str) -> None:
        try:
            SAVED_ACCOUNTS_STORE.mark_login_failed(email, job_id, error)
        except Exception:
            pass
        _log("result", error, "error")

    _log("start", "Login job started")

    if not SUB2API_ADMIN_TOKEN and not (SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD):
        job.error = (
            "sub2api backend is not configured. Set SUB2API_ADMIN_TOKEN "
            "or both SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD."
        )
        job.status = JobStatus.FAILED
        job.finished_at = time.time()
        _mark_failed(job.error)
        _notify_login_result(email, ok=False, error=job.error)
        _evict_old_jobs()
        _persist_jobs()
        return

    async with _limiter:
        try:
            saved_record = SAVED_ACCOUNTS_STORE.get_by_email(email) or {}
            saved_metadata = (
                saved_record.get("metadata")
                if isinstance(saved_record.get("metadata"), dict)
                else {}
            )
            preferred_account_id = (
                saved_metadata.get("sub2api_account_id")
                or saved_record.get("sub2api_account_id")
            )
            try:
                preferred_account_id = (
                    int(preferred_account_id)
                    if preferred_account_id is not None
                    else None
                )
            except (TypeError, ValueError):
                preferred_account_id = None
            access_token, metadata = await get_chatgpt_token_oauth(
                email=email,
                password=password,
                totp_secret=totp_secret or None,
                sub2api_base=SUB2API_BASE,
                sub2api_admin_token=SUB2API_ADMIN_TOKEN,
                sub2api_admin_email=SUB2API_ADMIN_EMAIL,
                sub2api_admin_password=SUB2API_ADMIN_PASSWORD,
                sub2api_group_name=sub2api_group or SUB2API_GROUP_NAME,
                sub2api_redirect_uri=SUB2API_REDIRECT_URI,
                select_business=(
                    select_business
                    if select_business is not None
                    else SUB2API_SELECT_BUSINESS
                ),
                profile_dir=SUB2API_PROFILE_DIR,
                headless=SUB2API_HEADLESS,
                log=_log,
                account_concurrency=SUB2API_ACCOUNT_CONCURRENCY,
                account_priority=SUB2API_ACCOUNT_PRIORITY,
                account_write_mode=SUB2API_ACCOUNT_WRITE_MODE,
                preferred_account_id=preferred_account_id,
            )

            job.token = access_token
            job.metadata = metadata
            try:
                saved = SAVED_ACCOUNTS_STORE.mark_login_success(
                    email, job_id, metadata or {}
                )
                job.saved_id = saved.get("id")
                job.metadata = {**(metadata or {}), "saved_id": job.saved_id}
            except Exception as exc:
                # The login itself succeeded; keep the job done and surface the
                # persistence problem on the result.
                job.metadata = {**(metadata or {}), "save_error": str(exc)}
            job.status = JobStatus.DONE
            _log("result", "Login succeeded")
            _notify_login_result(email, ok=True)

            if save_to_auth_dir:
                try:
                    _persist_token_to_auth_dir(email, access_token, metadata)
                except Exception as exc:
                    # Token retrieval + sub2api account creation already succeeded;
                    # a CliProxyAPI write failure must not fail the whole job.
                    job.metadata = {
                        **(metadata or {}),
                        "cli_proxy_save_error": str(exc),
                    }

        except Exception as exc:
            job.error = str(exc)
            job.status = JobStatus.FAILED
            _mark_failed(job.error)
            _notify_login_result(email, ok=False, error=job.error)
        finally:
            job.finished_at = time.time()

    _evict_old_jobs()
    _persist_jobs()


def _iso_from_unix(value: Any) -> str:
    """Convert a unix timestamp (seconds) to the ISO format CliProxyAPI uses."""
    if isinstance(value, (int, float)) and value > 0:
        return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(value))
    if isinstance(value, str) and value.strip():
        return value.strip()
    return ""


def _persist_token_to_auth_dir(
    email: str, access_token: str, metadata: Optional[dict] = None
) -> None:
    """Save the retrieved token as auth_N.json in CLIPROXY_AUTH_DIR."""
    metadata = metadata or {}
    CLIPROXY_AUTH_DIR.mkdir(parents=True, exist_ok=True)

    # Find the next available auth_N index
    existing = sorted(CLIPROXY_AUTH_DIR.glob("auth_*.json"))
    indices = []
    for f in existing:
        m = re.match(r"auth_(\d+)\.json", f.name)
        if m:
            indices.append(int(m.group(1)))
    next_idx = (max(indices) + 1) if indices else 1
    out_path = CLIPROXY_AUTH_DIR / f"auth_{next_idx}.json"

    auth_data = {
        "access_token": access_token,
        "account_id": metadata.get("chatgpt_account_id") or "",
        "disabled": False,
        "email": metadata.get("email") or email,
        "expired": _iso_from_unix(metadata.get("expires_at")),
        "id_token": metadata.get("id_token") or access_token,
        "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "refresh_token": metadata.get("refresh_token") or "",
        "type": "codex",
    }
    out_path.write_text(json.dumps(auth_data))


def _evict_old_jobs() -> None:
    cutoff = time.time() - JOB_TTL
    stale = [jid for jid, j in _jobs.items() if j.created_at < cutoff]
    for jid in stale:
        del _jobs[jid]
    if stale:
        _persist_jobs()


# ── Request / Response models ─────────────────────────────────────────────────

class TokenRequest(BaseModel):
    """Submit an email|password|totp or email----password----totp to retrieve a ChatGPT access token."""
    credentials: Optional[str] = None  # email----pass----2fa or email|pass|2fa
    email:        Optional[str] = None
    password:     Optional[str] = None
    totp_secret:  Optional[str] = None
    # If True, save the resulting token to CLIPROXY_AUTH_DIR automatically
    save_to_proxy: bool = False
    # Optional per-request sub2api overrides (defaults come from env vars)
    sub2api_group: Optional[str] = None
    select_business: Optional[bool] = None

    model_config = {"json_schema_extra": {
        "example": {
            "credentials": "user@example.com----MyPassword123----JBSWY3DPEHPK3PXP",
            "save_to_proxy": True,
        }
    }}

    def parse(self):
        """Return (email, password, totp_secret) tuple."""
        if self.credentials:
            return _parse_credential_line(self.credentials)
        return (
            (self.email or "").strip(),
            self.password or "",
            (self.totp_secret or "").strip(),
        )


class JobSubmittedResponse(BaseModel):
    job_id:  str
    status:  JobStatus
    poll_url: str


class BatchTokenRequest(BaseModel):
    """Submit multiple accounts (newline-separated) to retrieve ChatGPT access tokens."""
    credentials: Optional[str] = None  # multi-line: email----pass----2fa or email|pass|2fa
    accounts: Optional[list[TokenRequest]] = None
    save_to_proxy: bool = False
    # Optional per-request sub2api overrides (defaults come from env vars)
    sub2api_group: Optional[str] = None
    select_business: Optional[bool] = None

    model_config = {"json_schema_extra": {
        "example": {
            "credentials": (
                "user1@example.com----MyPassword123----JBSWY3DPEHPK3PXP\n"
                "user2@example.com|MyPassword456|JBSWY3DPEHPK3PXQ"
            ),
            "save_to_proxy": True,
        }
    }}


class BatchJobSubmittedResponse(BaseModel):
    count: int
    jobs: list[JobSubmittedResponse]


class ConfigPatchRequest(BaseModel):
    """Patch specific top-level fields in cliproxyapi config.yaml."""
    host: Optional[str] = None
    port: Optional[int] = None
    api_keys: Optional[list[str]] = None
    auth_dir: Optional[str] = None
    codex_instructions_enabled: Optional[bool] = None
    request_retry: Optional[int] = None
    debug: Optional[bool] = None
    streaming_keepalive_seconds: Optional[int] = None
    streaming_bootstrap_retries: Optional[int] = None
    routing_strategy: Optional[str] = None
    routing_session_affinity: Optional[bool] = None
    remote_management_allow_remote: Optional[bool] = None
    remote_management_secret_key: Optional[str] = None
    usage_statistics_enabled: Optional[bool] = None
    commercial_mode: Optional[bool] = None
    logging_to_file: Optional[bool] = None


# ── Helper: YAML config r/w ───────────────────────────────────────────────────

def _read_config() -> dict:
    if not CLIPROXY_CONFIG_PATH.exists():
        return {}
    return yaml.safe_load(CLIPROXY_CONFIG_PATH.read_text()) or {}


def _write_config(cfg: dict) -> None:
    CLIPROXY_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CLIPROXY_CONFIG_PATH.write_text(yaml.dump(cfg, default_flow_style=False, allow_unicode=True, sort_keys=False))


# ── Helper: auth dir ──────────────────────────────────────────────────────────

def _list_auth_files() -> list[dict]:
    results = []
    for path in sorted(CLIPROXY_AUTH_DIR.glob("auth_*.json")):
        try:
            data = json.loads(path.read_text())
            results.append({
                "filename": path.name,
                "email": data.get("email", ""),
                "account_id": data.get("account_id", ""),
                "type": data.get("type", ""),
                "disabled": data.get("disabled", False),
                "expired": data.get("expired", ""),
                "last_refresh": data.get("last_refresh", ""),
            })
        except Exception as e:
            results.append({"filename": path.name, "error": str(e)})
    return results


# ── Auth endpoints ────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


@api_router.post("/auth/login", tags=["Auth"], summary="Admin login")
async def auth_login(payload: LoginRequest, response: Response):
    auth = live_auth()
    if auth.setup_required:
        raise HTTPException(status_code=409, detail="Setup required")
    if not auth.verify_login(payload.username, payload.password):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    session_token, csrf_token = auth.create_session()
    auth.set_session_cookie(response, session_token)
    return {
        "authenticated": True,
        "username": auth.username,
        "csrf_token": csrf_token,
        "setup_required": False,
    }


class SetupRequest(BaseModel):
    username: str = "admin"
    password: str
    confirm_password: str


@api_router.post("/auth/setup", tags=["Auth"], summary="First-run admin setup")
async def auth_setup(payload: SetupRequest, response: Response):
    auth = live_auth()
    if not auth.setup_required:
        raise HTTPException(status_code=409, detail="Already initialized")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=422, detail="Passwords do not match")
    try:
        auth.complete_setup(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session_token, csrf_token = auth.create_session()
    auth.set_session_cookie(response, session_token)
    return {
        "authenticated": True,
        "username": auth.username,
        "csrf_token": csrf_token,
        "setup_required": False,
    }


@api_router.get("/auth/session", tags=["Auth"], summary="Current admin session")
async def auth_session(request: Request):
    return live_auth().session_payload(request)


@api_router.post("/auth/logout", tags=["Auth"], summary="Admin logout")
async def auth_logout(request: Request, response: Response):
    auth = live_auth()
    auth.destroy_session(request.cookies.get(COOKIE_NAME))
    auth.clear_session_cookie(response)
    return {"authenticated": False}


# ── System endpoints ──────────────────────────────────────────────────────────

@api_router.get("/health", tags=["System"])
async def health():
    """Liveness check."""
    return {
        "status": "ok",
        "active_jobs":  sum(1 for j in _jobs.values() if j.status == JobStatus.RUNNING),
        "pending_jobs": sum(1 for j in _jobs.values() if j.status == JobStatus.PENDING),
        "total_jobs":   len(_jobs),
        "max_concurrent_browsers": MAX_CONCURRENT,
        "sub2api_configured": _sub2api_configured(),
        "setup_required": live_auth().setup_required,
        "sub2api_base": SUB2API_BASE,
    }


# ── Token endpoints ───────────────────────────────────────────────────────────

@api_router.post(
    "/token",
    response_model=JobSubmittedResponse,
    status_code=202,
    tags=["Token"],
    summary="Submit a login job",
    description=(
        "Enqueue a ChatGPT login via sub2api OAuth. Accepts JSON with 'credentials' "
        "(auto-detects 'email----pass----2fa' or 'email|pass|2fa', 2fa optional) "
        "or individual 'email', 'password', 'totp_secret' fields. "
        "Set 'save_to_proxy: true' to automatically persist the token to the cliproxyapi auth-dir. "
        "Optional 'sub2api_group' and 'select_business' override the env defaults. "
        "Returns a job_id immediately. Poll GET /api/job/{job_id} until status is `done` or `failed`."
    ),
)
async def submit_token_job(request: TokenRequest):
    email, password, totp_secret = request.parse()
    if not email or not password:
        raise HTTPException(
            status_code=422,
            detail="email and password are required (use 'email----password----2fa' or 'email|password|2fa')",
        )

    job_id = str(uuid.uuid4())
    _jobs[job_id] = Job(job_id, email=email)
    _persist_jobs()
    try:
        SAVED_ACCOUNTS_STORE.upsert_credentials(
            email, password, totp_secret or "", job_id
        )
    except Exception as exc:
        print(f"[!] Failed to save credentials for {email}: {exc}")

    LOGIN_LOG_STORE.append(
        email=email,
        account_id=SAVED_ACCOUNTS_STORE.account_id(email),
        job_id=job_id,
        step="queued",
        message="Login job queued",
    )
    _spawn_login_job(
        job_id,
        email,
        password,
        totp_secret,
        request.save_to_proxy,
        request.sub2api_group,
        request.select_business,
    )

    return JobSubmittedResponse(
        job_id=job_id,
        status=JobStatus.PENDING,
        poll_url=f"/api/job/{job_id}",
    )


@api_router.post(
    "/token/batch",
    response_model=BatchJobSubmittedResponse,
    status_code=202,
    tags=["Token"],
    summary="Submit multiple login jobs",
    description=(
        "Enqueue multiple ChatGPT logins via sub2api OAuth from newline-separated 'credentials' "
        "(auto-detects 'email----pass----2fa' or 'email|pass|2fa' per line; "
        "non-credential lines are skipped) "
        "or an 'accounts' list. Per-account 'sub2api_group' and 'select_business' overrides are supported."
    ),
)
async def submit_batch_token_jobs(request: BatchTokenRequest):
    parsed_accounts: list[tuple[str, str, str, bool, Optional[str], Optional[bool]]] = []

    if request.credentials:
        for raw_line in request.credentials.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            email, password, totp_secret = _parse_credential_line(line)
            if not email or not password:
                # Skip notes, headers, and other non-credential lines.
                continue
            parsed_accounts.append(
                (email, password, totp_secret, request.save_to_proxy,
                 request.sub2api_group, request.select_business)
            )

    if request.accounts:
        for idx, item in enumerate(request.accounts, start=1):
            email, password, totp_secret = item.parse()
            if not email or not password:
                raise HTTPException(
                    status_code=422,
                    detail=f"Account #{idx}: email and password are required",
                )
            save_flag = item.save_to_proxy or request.save_to_proxy
            parsed_accounts.append(
                (email, password, totp_secret, save_flag,
                 item.sub2api_group or request.sub2api_group,
                 item.select_business if item.select_business is not None else request.select_business)
            )

    if not parsed_accounts:
        raise HTTPException(status_code=422, detail="At least one valid account is required")

    submitted: list[JobSubmittedResponse] = []
    for email, password, totp_secret, save_flag, group, business in parsed_accounts:
        job_id = str(uuid.uuid4())
        _jobs[job_id] = Job(job_id, email=email)
        _persist_jobs()
        try:
            SAVED_ACCOUNTS_STORE.upsert_credentials(
                email, password, totp_secret or "", job_id
            )
        except Exception as exc:
            print(f"[!] Failed to save credentials for {email}: {exc}")
        LOGIN_LOG_STORE.append(
            email=email,
            account_id=SAVED_ACCOUNTS_STORE.account_id(email),
            job_id=job_id,
            step="queued",
            message="Login job queued",
        )
        _spawn_login_job(
            job_id,
            email,
            password,
            totp_secret,
            save_flag,
            group,
            business,
        )
        submitted.append(
            JobSubmittedResponse(
                job_id=job_id,
                status=JobStatus.PENDING,
                poll_url=f"/api/job/{job_id}",
            )
        )

    return BatchJobSubmittedResponse(count=len(submitted), jobs=submitted)


@api_router.get(
    "/job/{job_id}",
    tags=["Token"],
    summary="Poll job status",
    description="Returns the current status. When `status` is `done`, `token` contains the access token.",
)
async def get_job(job_id: str):
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found or expired.")
    return JSONResponse(job.to_dict())


@api_router.delete(
    "/job/{job_id}",
    tags=["Token"],
    summary="Delete a completed job",
    description="Remove a job from the store (e.g., after you've read the token).",
)
async def delete_job(job_id: str):
    job = _jobs.pop(job_id, None)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found or already deleted.")
    _persist_jobs()
    return {"deleted": job_id}


@api_router.get("/jobs", tags=["Token"], summary="List all jobs")
async def list_jobs():
    """Return a summary list of all in-memory jobs."""
    return [j.to_dict() for j in _jobs.values()]


@api_router.get(
    "/admin/auto-probe",
    tags=["Admin - Auto Probe"],
    summary="Get background auto-probe task status",
)
async def get_auto_probe_status():
    return await asyncio.to_thread(_auto_probe_public_status)


@api_router.post(
    "/admin/auto-probe/run",
    tags=["Admin - Auto Probe"],
    summary="Run one auto-probe cycle now",
)
async def run_auto_probe_now():
    if not AUTO_PROBE_ENABLED:
        raise HTTPException(status_code=409, detail="Auto probe is paused")
    result = await _auto_probe_due_accounts()
    mark_tick(**result)
    status = await asyncio.to_thread(_auto_probe_public_status)
    status.update(result)
    return status


# ── Admin: Account management ─────────────────────────────────────────────────

@api_router.get("/admin/accounts", tags=["Admin - Accounts"], summary="List auth accounts")
async def list_accounts():
    """List all auth JSON files in the cliproxyapi auth-dir."""
    return _list_auth_files()


@api_router.delete("/admin/accounts/{filename}", tags=["Admin - Accounts"], summary="Delete an auth account")
async def delete_account(filename: str):
    """Remove an auth JSON file from the auth-dir."""
    if not re.match(r"^auth_\d+\.json$", filename):
        raise HTTPException(status_code=400, detail="Invalid filename format.")
    path = CLIPROXY_AUTH_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"File '{filename}' not found.")
    path.unlink()
    return {"deleted": filename}


@api_router.patch("/admin/accounts/{filename}", tags=["Admin - Accounts"], summary="Toggle account disabled state")
async def toggle_account(filename: str, request: Request):
    """Set the 'disabled' field in an auth JSON file."""
    if not re.match(r"^auth_\d+\.json$", filename):
        raise HTTPException(status_code=400, detail="Invalid filename format.")
    path = CLIPROXY_AUTH_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"File '{filename}' not found.")
    body = await request.json()
    disabled = body.get("disabled", None)
    if disabled is None:
        raise HTTPException(status_code=422, detail="'disabled' field required in body.")
    data = json.loads(path.read_text())
    data["disabled"] = bool(disabled)
    path.write_text(json.dumps(data))
    return {"filename": filename, "disabled": data["disabled"]}


# ── Admin: Config management ──────────────────────────────────────────────────

@api_router.get("/admin/config", tags=["Admin - Config"], summary="Get full cliproxyapi config")
async def get_config():
    """Read the full cliproxyapi config.yaml and return it as JSON."""
    return _read_config()


@api_router.put("/admin/config", tags=["Admin - Config"], summary="Write full cliproxyapi config")
async def put_config(request: Request):
    """Replace the entire cliproxyapi config.yaml with the provided JSON body."""
    body = await request.json()
    _write_config(body)
    return {"status": "written", "path": str(CLIPROXY_CONFIG_PATH)}


@api_router.patch("/admin/config", tags=["Admin - Config"], summary="Patch specific config fields")
async def patch_config(patch: ConfigPatchRequest):
    """Update specific top-level fields in cliproxyapi config.yaml."""
    cfg = _read_config()

    if patch.host is not None:
        cfg["host"] = patch.host
    if patch.port is not None:
        cfg["port"] = patch.port
    if patch.api_keys is not None:
        cfg["api-keys"] = patch.api_keys
    if patch.auth_dir is not None:
        cfg["auth-dir"] = patch.auth_dir
    if patch.codex_instructions_enabled is not None:
        cfg["codex-instructions-enabled"] = patch.codex_instructions_enabled
    if patch.request_retry is not None:
        cfg["request-retry"] = patch.request_retry
    if patch.debug is not None:
        cfg["debug"] = patch.debug
    if patch.usage_statistics_enabled is not None:
        cfg["usage-statistics-enabled"] = patch.usage_statistics_enabled
    if patch.commercial_mode is not None:
        cfg["commercial-mode"] = patch.commercial_mode
    if patch.logging_to_file is not None:
        cfg["logging-to-file"] = patch.logging_to_file

    # Nested: streaming
    if patch.streaming_keepalive_seconds is not None or patch.streaming_bootstrap_retries is not None:
        streaming = cfg.setdefault("streaming", {})
        if patch.streaming_keepalive_seconds is not None:
            streaming["keepalive-seconds"] = patch.streaming_keepalive_seconds
        if patch.streaming_bootstrap_retries is not None:
            streaming["bootstrap-retries"] = patch.streaming_bootstrap_retries

    # Nested: routing
    if patch.routing_strategy is not None or patch.routing_session_affinity is not None:
        routing = cfg.setdefault("routing", {})
        if patch.routing_strategy is not None:
            routing["strategy"] = patch.routing_strategy
        if patch.routing_session_affinity is not None:
            routing["session-affinity"] = patch.routing_session_affinity

    # Nested: remote-management
    if patch.remote_management_allow_remote is not None or patch.remote_management_secret_key is not None:
        rm = cfg.setdefault("remote-management", {})
        if patch.remote_management_allow_remote is not None:
            rm["allow-remote"] = patch.remote_management_allow_remote
        if patch.remote_management_secret_key is not None:
            rm["secret-key"] = patch.remote_management_secret_key

    _write_config(cfg)
    return {"status": "patched", "path": str(CLIPROXY_CONFIG_PATH)}


# ── Admin: CliProxyAPI service control ────────────────────────────────────────

@api_router.get("/admin/cliproxy/status", tags=["Admin - Service"], summary="Get cliproxyapi service status")
async def cliproxy_status():
    """Check whether the cliproxyapi systemd user service is running."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", "cliproxyapi"],
            capture_output=True, text=True, timeout=5
        )
        active = result.stdout.strip()
        # Also get more detail
        detail = subprocess.run(
            ["systemctl", "--user", "show", "cliproxyapi",
             "--property=ActiveState,SubState,LoadState,MainPID"],
            capture_output=True, text=True, timeout=5
        )
        props = {}
        for line in detail.stdout.strip().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k] = v
        return {"active": active, "running": active == "active", **props}
    except Exception as e:
        return {"active": "unknown", "running": False, "error": str(e)}


@api_router.post("/admin/cliproxy/restart", tags=["Admin - Service"], summary="Restart cliproxyapi service")
async def cliproxy_restart():
    """Restart the cliproxyapi systemd user service to reload config."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "restart", "cliproxyapi"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0:
            return {"status": "error", "stderr": result.stderr.strip()}
        return {"status": "restarted"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@api_router.post("/admin/cliproxy/start", tags=["Admin - Service"], summary="Start cliproxyapi service")
async def cliproxy_start():
    """Start the cliproxyapi systemd user service."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "start", "cliproxyapi"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0:
            return {"status": "error", "stderr": result.stderr.strip()}
        return {"status": "started"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@api_router.post("/admin/cliproxy/stop", tags=["Admin - Service"], summary="Stop cliproxyapi service")
async def cliproxy_stop():
    """Stop the cliproxyapi systemd user service."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "stop", "cliproxyapi"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0:
            return {"status": "error", "stderr": result.stderr.strip()}
        return {"status": "stopped"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@api_router.post("/admin/cliproxy/enable", tags=["Admin - Service"], summary="Enable cliproxyapi service on boot")
async def cliproxy_enable():
    """Enable the cliproxyapi systemd user service to start on boot."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "enable", "cliproxyapi"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0:
            return {"status": "error", "stderr": result.stderr.strip()}
        return {"status": "enabled"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


# ── Admin: sub2api backend config ─────────────────────────────────────────────

class Sub2APIConfigUpdate(BaseModel):
    """Fields the Config tab can change; empty secrets keep the saved value."""

    base: Optional[str] = None
    group_name: Optional[str] = None
    redirect_uri: Optional[str] = None
    select_business: Optional[bool] = None
    profile_dir: Optional[str] = None
    headless: Optional[bool] = None
    max_concurrent: Optional[int] = None
    account_concurrency: Optional[int] = None
    account_priority: Optional[int] = None
    account_write_mode: Optional[str] = None
    auto_probe_enabled: Optional[bool] = None
    auto_probe_min_seconds: Optional[int] = None
    auto_probe_max_seconds: Optional[int] = None
    auto_relogin_max_retries: Optional[int] = None
    admin_token: Optional[str] = None
    admin_email: Optional[str] = None
    admin_password: Optional[str] = None
    clear_admin_token: bool = False
    clear_admin_password: bool = False


@api_router.get("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Get sub2api backend config")
async def get_sub2api_config():
    """Return non-sensitive sub2api backend configuration."""
    return _sub2api_public_config()


@api_router.put("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Update sub2api backend config")
@api_router.patch("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Update sub2api backend config")
async def update_sub2api_config(patch: Sub2APIConfigUpdate):
    """Update sub2api settings at runtime and persist them under data/."""
    global SUB2API_BASE, SUB2API_ADMIN_TOKEN, SUB2API_ADMIN_EMAIL, SUB2API_ADMIN_PASSWORD
    global SUB2API_GROUP_NAME, SUB2API_REDIRECT_URI, SUB2API_SELECT_BUSINESS
    global SUB2API_PROFILE_DIR, SUB2API_HEADLESS, MAX_CONCURRENT
    global SUB2API_ACCOUNT_CONCURRENCY, SUB2API_ACCOUNT_PRIORITY
    global SUB2API_ACCOUNT_WRITE_MODE
    global AUTO_PROBE_ENABLED, AUTO_PROBE_MIN_SECONDS, AUTO_PROBE_MAX_SECONDS
    global AUTO_RELOGIN_MAX_RETRIES

    base = SUB2API_BASE
    if patch.base is not None:
        base = patch.base.strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="base must start with http:// or https://")

    group_name = SUB2API_GROUP_NAME
    if patch.group_name is not None:
        group_name = patch.group_name.strip()
        if not group_name:
            raise HTTPException(status_code=422, detail="group_name is required")

    redirect_uri = SUB2API_REDIRECT_URI
    if patch.redirect_uri is not None:
        redirect_uri = patch.redirect_uri.strip()
        if not redirect_uri.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=422,
                detail="redirect_uri must start with http:// or https://",
            )

    select_business = (
        SUB2API_SELECT_BUSINESS
        if patch.select_business is None
        else bool(patch.select_business)
    )
    headless = (
        SUB2API_HEADLESS if patch.headless is None else bool(patch.headless)
    )
    max_concurrent = (
        MAX_CONCURRENT
        if patch.max_concurrent is None
        else _clamp_max_concurrent(patch.max_concurrent)
    )
    account_concurrency = (
        SUB2API_ACCOUNT_CONCURRENCY
        if patch.account_concurrency is None
        else _clamp_account_concurrency(patch.account_concurrency)
    )
    account_priority = (
        SUB2API_ACCOUNT_PRIORITY
        if patch.account_priority is None
        else _clamp_account_priority(patch.account_priority)
    )
    if patch.account_write_mode is None:
        account_write_mode = SUB2API_ACCOUNT_WRITE_MODE
    else:
        raw_mode = str(patch.account_write_mode).strip().lower()
        if raw_mode not in ("create", "update", "replace"):
            raise HTTPException(
                status_code=422,
                detail="account_write_mode must be create, update, or replace",
            )
        account_write_mode = raw_mode
    auto_probe_enabled = (
        AUTO_PROBE_ENABLED
        if patch.auto_probe_enabled is None
        else bool(patch.auto_probe_enabled)
    )
    auto_probe_min_seconds = (
        AUTO_PROBE_MIN_SECONDS
        if patch.auto_probe_min_seconds is None
        else _clamp_probe_seconds(patch.auto_probe_min_seconds, AUTO_PROBE_MIN_SECONDS)
    )
    auto_probe_max_seconds = (
        AUTO_PROBE_MAX_SECONDS
        if patch.auto_probe_max_seconds is None
        else _clamp_probe_seconds(patch.auto_probe_max_seconds, AUTO_PROBE_MAX_SECONDS)
    )
    if auto_probe_max_seconds < auto_probe_min_seconds:
        auto_probe_max_seconds = auto_probe_min_seconds
    auto_relogin_max_retries = (
        AUTO_RELOGIN_MAX_RETRIES
        if patch.auto_relogin_max_retries is None
        else _clamp_relogin_retries(patch.auto_relogin_max_retries)
    )
    profile_dir = (
        SUB2API_PROFILE_DIR
        if patch.profile_dir is None
        else normalize_profile_dir_setting(patch.profile_dir)
    )

    admin_token = SUB2API_ADMIN_TOKEN
    if patch.clear_admin_token:
        admin_token = ""
    elif patch.admin_token is not None and patch.admin_token.strip():
        admin_token = patch.admin_token.strip()

    admin_email = (
        SUB2API_ADMIN_EMAIL
        if patch.admin_email is None
        else patch.admin_email.strip()
    )
    admin_password = SUB2API_ADMIN_PASSWORD
    if patch.clear_admin_password:
        admin_password = ""
    elif patch.admin_password is not None and patch.admin_password.strip():
        admin_password = patch.admin_password

    SUB2API_BASE = base
    SUB2API_GROUP_NAME = group_name
    SUB2API_REDIRECT_URI = redirect_uri
    SUB2API_SELECT_BUSINESS = select_business
    SUB2API_HEADLESS = headless
    SUB2API_PROFILE_DIR = profile_dir
    MAX_CONCURRENT = max_concurrent
    SUB2API_ACCOUNT_CONCURRENCY = account_concurrency
    SUB2API_ACCOUNT_PRIORITY = account_priority
    SUB2API_ACCOUNT_WRITE_MODE = account_write_mode
    AUTO_PROBE_ENABLED = auto_probe_enabled
    AUTO_PROBE_MIN_SECONDS = auto_probe_min_seconds
    AUTO_PROBE_MAX_SECONDS = auto_probe_max_seconds
    AUTO_RELOGIN_MAX_RETRIES = auto_relogin_max_retries
    await _limiter.set_limit(max_concurrent)
    SUB2API_ADMIN_TOKEN = admin_token
    SUB2API_ADMIN_EMAIL = admin_email
    SUB2API_ADMIN_PASSWORD = admin_password

    try:
        await asyncio.to_thread(_persist_sub2api_config)
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Failed to save sub2api config: {exc}"
        )
    return _sub2api_public_config()


# ── Admin: notifications ──────────────────────────────────────────────────────

class NotifyTestRequest(BaseModel):
    channel: Optional[str] = "all"
    enabled: Optional[bool] = None
    webhook: Optional[dict] = None
    wecom: Optional[dict] = None
    email: Optional[dict] = None
    events: Optional[dict] = None


@api_router.get("/admin/notify/config", tags=["Admin - Notify"], summary="Get notify config")
async def get_notify_config():
    """Return non-sensitive notification settings."""
    return NOTIFY_STORE.public_config()


@api_router.put("/admin/notify/config", tags=["Admin - Notify"], summary="Update notify config")
@api_router.patch("/admin/notify/config", tags=["Admin - Notify"], summary="Update notify config")
async def update_notify_config(payload: dict):
    """Save notification channels and event filters. Blank secrets keep the saved value."""
    try:
        NOTIFY_STORE.apply_patch(payload or {})
        await asyncio.to_thread(NOTIFY_STORE.persist)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to save notify config: {exc}")
    return NOTIFY_STORE.public_config()


@api_router.post("/admin/notify/test", tags=["Admin - Notify"], summary="Send a test notification")
async def test_notify(payload: Optional[NotifyTestRequest] = None):
    """Send a test message through the selected configured channel(s)."""
    channel = "all"
    draft = None
    if payload is not None:
        if payload.channel:
            channel = payload.channel
        draft = payload.model_dump(exclude_none=True)
        draft.pop("channel", None)
        if not draft:
            draft = None
    try:
        result = await asyncio.to_thread(NOTIFY_STORE.send_test, channel, draft)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return result


def _sub2api_configured() -> bool:
    return bool(SUB2API_ADMIN_TOKEN or (SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD))


def _sub2api_client() -> Sub2APIClient:
    """Build an authenticated sub2api admin client from the current runtime config."""
    client = Sub2APIClient(SUB2API_BASE, SUB2API_ADMIN_TOKEN)
    if not SUB2API_ADMIN_TOKEN:
        client.login(SUB2API_ADMIN_EMAIL, SUB2API_ADMIN_PASSWORD)
    return client


def _export_model_mapping(record: dict) -> dict:
    """Use the saved mapping, or rebuild it from the live sub2api account."""
    mapping = stored_model_mapping(record)
    if mapping or not _sub2api_configured():
        return mapping
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    email = str(record.get("email") or metadata.get("email") or "").strip()
    account_id = metadata.get("sub2api_account_id")
    group_id = metadata.get("sub2api_group_id")
    try:
        account_id = int(account_id) if account_id is not None else None
    except (TypeError, ValueError):
        account_id = None
    try:
        group_id = int(group_id) if group_id is not None else None
    except (TypeError, ValueError):
        group_id = None
    try:
        mapping = _sub2api_client().resolve_model_mapping(
            account_id=account_id,
            email=email,
            group_id=None,
        )
    except Exception:
        return {}
    mapping = normalize_model_mapping(mapping)
    saved_id = record.get("id")
    if mapping and isinstance(saved_id, str):
        SAVED_ACCOUNTS_STORE.merge_metadata(saved_id, {"model_mapping": mapping})
    return mapping


def _saved_account_token_info(record: dict, mapping: Optional[dict] = None) -> dict:
    """Build the token payload used to write a saved login back into sub2api."""
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    token_info = dict(metadata)
    email = str(record.get("email") or metadata.get("email") or "").strip()
    if email:
        token_info["email"] = email
    resolved = normalize_model_mapping(mapping) or stored_model_mapping(record)
    if resolved:
        token_info["model_mapping"] = resolved
    return token_info


def _write_saved_account_to_sub2api(record: dict) -> dict:
    """Push a saved login result into sub2api using the current write mode."""
    if not _sub2api_configured():
        raise RuntimeError("sub2api backend is not configured")
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    email = str(record.get("email") or metadata.get("email") or "").strip()
    if not email:
        raise ValueError("saved account has no email")
    mapping = _export_model_mapping(record)
    token_info = _saved_account_token_info(record, mapping)
    if not (token_info.get("access_token") or token_info.get("accessToken")):
        raise ValueError("saved account has no access_token")

    client = _sub2api_client()
    group_name = str(metadata.get("sub2api_group_name") or SUB2API_GROUP_NAME).strip()
    group_id = client.get_group_id(group_name or SUB2API_GROUP_NAME)
    preferred_account_id = metadata.get("sub2api_account_id")
    try:
        preferred_account_id = (
            int(preferred_account_id) if preferred_account_id is not None else None
        )
    except (TypeError, ValueError):
        preferred_account_id = None

    account = client.apply_login_result(
        token_info,
        email=email,
        group_id=group_id,
        mode=SUB2API_ACCOUNT_WRITE_MODE,
        preferred_account_id=preferred_account_id,
        concurrency=SUB2API_ACCOUNT_CONCURRENCY,
        priority=SUB2API_ACCOUNT_PRIORITY,
    )
    returned = account.get("credentials") if isinstance(account.get("credentials"), dict) else {}
    written_mapping = normalize_model_mapping(returned.get("model_mapping")) or mapping
    if not written_mapping:
        written_mapping = client.resolve_model_mapping(
            account_id=account.get("id"),
            email=email,
            group_id=group_id,
        )
    saved_id = record.get("id")
    if isinstance(saved_id, str):
        SAVED_ACCOUNTS_STORE.merge_metadata(
            saved_id,
            {
                "sub2api_account_id": account.get("id"),
                "sub2api_account_name": account.get("name"),
                "sub2api_group_id": group_id,
                "sub2api_group_name": group_name or SUB2API_GROUP_NAME,
                "sub2api_account_concurrency": account.get("concurrency"),
                "sub2api_account_priority": account.get("priority"),
                "sub2api_account_rate_multiplier": account.get("rate_multiplier"),
                "sub2api_account_load_factor": account.get("load_factor"),
                "model_mapping": written_mapping or None,
            },
        )
    return {
        "id": saved_id,
        "email": email,
        "write_mode": account.get("_write_mode") or SUB2API_ACCOUNT_WRITE_MODE,
        "sub2api_account_id": account.get("id"),
        "sub2api_account_name": account.get("name"),
        "sub2api_group_id": group_id,
        "model_count": len(written_mapping),
        "replaced_account_ids": account.get("_replaced_account_ids") or [],
    }


def _probe_sub2api_backend() -> dict:
    """Check that the configured sub2api backend is reachable and admin auth works."""
    started = time.time()
    result = {
        "ok": False,
        "configured": _sub2api_configured(),
        "reachable": False,
        "authenticated": False,
        "latency_ms": None,
        "base": SUB2API_BASE,
        "group_count": 0,
        "default_group": SUB2API_GROUP_NAME,
        "default_available": False,
        "error": None,
    }
    if not result["configured"]:
        result["error"] = "sub2api backend is not configured"
        result["latency_ms"] = int((time.time() - started) * 1000)
        return result

    try:
        client = Sub2APIClient(SUB2API_BASE, SUB2API_ADMIN_TOKEN)
        if not SUB2API_ADMIN_TOKEN:
            client.login(SUB2API_ADMIN_EMAIL, SUB2API_ADMIN_PASSWORD)
        groups = client.list_groups()
    except Exception as exc:
        message = str(exc).strip() or type(exc).__name__
        result["error"] = message[:300]
        lowered = message.lower()
        network = any(
            marker in lowered
            for marker in (
                "request failed",
                "timed out",
                "timeout",
                "connection",
                "name or service not known",
                "nodename nor servname",
                "failed to establish",
            )
        )
        result["reachable"] = not network
        result["latency_ms"] = int((time.time() - started) * 1000)
        return result

    configured_name = SUB2API_GROUP_NAME.strip().lower()
    result.update(
        {
            "ok": True,
            "reachable": True,
            "authenticated": True,
            "group_count": len(groups),
            "default_available": any(
                str(group.get("name") or "").strip().lower() == configured_name
                for group in groups
            ),
            "latency_ms": int((time.time() - started) * 1000),
        }
    )
    return result


@api_router.post("/admin/sub2api/probe", tags=["Admin - sub2api"], summary="Probe sub2api backend")
async def probe_sub2api_backend():
    """Check sub2api reachability and admin authentication. Never returns secrets."""
    return await asyncio.to_thread(_probe_sub2api_backend)


@api_router.get("/admin/sub2api/groups", tags=["Admin - sub2api"], summary="List sub2api groups")
async def get_sub2api_groups():
    """List sub2api groups so the admin UI can bind new accounts to a valid one."""
    if not SUB2API_ADMIN_TOKEN and not (SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD):
        raise HTTPException(status_code=503, detail="sub2api backend is not configured")

    try:
        client = Sub2APIClient(SUB2API_BASE, SUB2API_ADMIN_TOKEN)
        if not SUB2API_ADMIN_TOKEN:
            await asyncio.to_thread(
                client.login, SUB2API_ADMIN_EMAIL, SUB2API_ADMIN_PASSWORD
            )
        groups = await asyncio.to_thread(client.list_groups)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to list sub2api groups: {exc}")

    configured = SUB2API_GROUP_NAME.strip().lower()
    return {
        "default_group": SUB2API_GROUP_NAME,
        "default_available": any(
            str(g.get("name") or "").strip().lower() == configured for g in groups
        ),
        "groups": [
            {
                "id": g.get("id"),
                "name": g.get("name"),
                "platform": g.get("platform"),
                "status": g.get("status"),
            }
            for g in groups
            if isinstance(g, dict)
        ],
    }


# ── Admin: saved accounts (sub2api export) ────────────────────────────────────

@api_router.get(
    "/admin/saved-accounts",
    tags=["Admin - Saved Accounts"],
    summary="List saved login results",
)
async def list_saved_accounts():
    """Return summaries (without tokens) of every saved login result."""
    return {
        "accounts": [
            _enrich_saved_account(item) for item in SAVED_ACCOUNTS_STORE.list()
        ]
    }


def _ensure_login_logs_seeded() -> None:
    if LOGIN_LOG_STORE.is_empty():
        LOGIN_LOG_STORE.seed_from_accounts(SAVED_ACCOUNTS_STORE.list())


@api_router.get(
    "/admin/logs",
    tags=["Admin - Logs"],
    summary="List login logs",
)
async def list_login_logs(
    account_id: str = "",
    email: str = "",
    job_id: str = "",
    limit: int = 200,
):
    """Return newest login logs. Optional filters: account_id, email, job_id."""
    await asyncio.to_thread(_ensure_login_logs_seeded)
    entries = await asyncio.to_thread(
        LOGIN_LOG_STORE.list,
        account_id=account_id,
        email=email,
        job_id=job_id,
        limit=limit,
    )
    return {"logs": entries, "count": len(entries)}


@api_router.get(
    "/admin/saved-accounts/{saved_id}/logs",
    tags=["Admin - Logs"],
    summary="List login logs for one saved account",
)
async def list_saved_account_logs(saved_id: str, limit: int = 200):
    record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    await asyncio.to_thread(_ensure_login_logs_seeded)
    entries = await asyncio.to_thread(
        LOGIN_LOG_STORE.list, account_id=saved_id, limit=limit
    )
    return {"id": saved_id, "email": record.get("email"), "logs": entries, "count": len(entries)}


@api_router.get(
    "/admin/logs/{log_id}/screenshot",
    tags=["Admin - Logs"],
    summary="Download a login failure screenshot",
)
async def get_login_log_screenshot(log_id: str):
    """Return the PNG captured when a login failed on the OpenAI page."""
    entry = await asyncio.to_thread(LOGIN_LOG_STORE.get, log_id)
    if entry is None or not entry.get("screenshot"):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    path = await asyncio.to_thread(LOGIN_LOG_STORE.screenshot_path, entry["screenshot"])
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(path, media_type="image/png")


@api_router.get(
    "/admin/saved-accounts/{saved_id}/export",
    tags=["Admin - Saved Accounts"],
    summary="Export a saved account as sub2api-format JSON",
)
async def export_saved_account(saved_id: str):
    """Return a sub2api account-backup payload importable via sub2api's Import Data."""
    record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    mapping = await asyncio.to_thread(_export_model_mapping, record)
    try:
        payload = await asyncio.to_thread(
            SAVED_ACCOUNTS_STORE.export_payload,
            saved_id,
            model_mapping=mapping,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if payload is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    return JSONResponse(payload)


@api_router.post(
    "/admin/saved-accounts/{saved_id}/write",
    tags=["Admin - Saved Accounts"],
    summary="Write a saved login result into sub2api",
)
async def write_saved_account(saved_id: str):
    """Write the saved tokens and model mapping into sub2api without a new browser login."""
    record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    try:
        return await asyncio.to_thread(_write_saved_account_to_sub2api, record)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to write sub2api account: {exc}")


@api_router.post(
    "/admin/saved-accounts/write-all",
    tags=["Admin - Saved Accounts"],
    summary="Write all saved login results into sub2api",
)
async def write_all_saved_accounts():
    """Write every saved account that already has a login result into sub2api."""
    if not _sub2api_configured():
        raise HTTPException(status_code=503, detail="sub2api backend is not configured")
    accounts = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.list)
    results = []
    for summary in accounts:
        saved_id = summary.get("id")
        if not saved_id or not summary.get("has_login"):
            continue
        record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
        if record is None:
            continue
        try:
            results.append(await asyncio.to_thread(_write_saved_account_to_sub2api, record))
        except Exception as exc:
            results.append(
                {
                    "id": saved_id,
                    "email": summary.get("email"),
                    "error": str(exc)[:300],
                }
            )
    written = sum(1 for item in results if not item.get("error"))
    return {"count": len(results), "written": written, "results": results}


@api_router.delete(
    "/admin/saved-accounts/{saved_id}",
    tags=["Admin - Saved Accounts"],
    summary="Delete a saved login result",
)
async def delete_saved_account(saved_id: str):
    """Delete a saved copy only; the sub2api account is not touched."""
    deleted = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.delete, saved_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Saved account not found")
    return {"status": "deleted", "id": saved_id}


@api_router.get(
    "/admin/saved-accounts/{saved_id}/credentials",
    tags=["Admin - Saved Accounts"],
    summary="Get the original saved credentials of an account",
)
async def get_saved_account_credentials(saved_id: str):
    """Return the stored email/password/TOTP secret for copying or re-login."""
    creds = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.credentials, saved_id)
    if creds is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    return creds


def _probe_result_unchanged(previous: dict, result: dict) -> bool:
    return (
        str(previous.get("status") or "") == str(result.get("status") or "")
        and str(previous.get("message") or "") == str(result.get("message") or "")
        and previous.get("http_status") == result.get("http_status")
    )


async def _probe_saved_account(record: dict) -> dict:
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    previous = record.get("probe") if isinstance(record.get("probe"), dict) else {}
    result = await asyncio.to_thread(
        probe_access_token,
        metadata.get("access_token") or "",
        metadata.get("expires_at"),
    )
    await asyncio.to_thread(SAVED_ACCOUNTS_STORE.update_probe, record["id"], result)
    already_dead = _probe_result_unchanged(previous, result)
    if (
        str(result.get("status") or "") == "dead"
        and not already_dead
        and not is_banned_login_error(record.get("login_error"))
    ):
        _schedule_notify(
            "probe_dead",
            email=str(record.get("email") or ""),
            message=str(result.get("message") or "Token is dead"),
        )
    return result


@api_router.post(
    "/admin/saved-accounts/{saved_id}/probe",
    tags=["Admin - Saved Accounts"],
    summary="Probe whether a saved account's token is still alive",
)
async def probe_saved_account(saved_id: str):
    record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, saved_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    result = await _probe_saved_account(record)
    return {"id": saved_id, "probe": result}


@api_router.post(
    "/admin/saved-accounts/probe-all",
    tags=["Admin - Saved Accounts"],
    summary="Probe all saved accounts",
)
async def probe_all_saved_accounts():
    accounts = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.list)
    semaphore = asyncio.Semaphore(3)

    async def _one(account_id: str):
        async with semaphore:
            record = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.get, account_id)
            if record is None:
                return None
            result = await _probe_saved_account(record)
            return {"id": account_id, "probe": result}

    results = await asyncio.gather(*(_one(a["id"]) for a in accounts if a.get("id")))
    return {"results": [r for r in results if r]}


# ── Admin UI ──────────────────────────────────────────────────────────────────

def _admin_favicon_response():
    for name, media_type in (
        ("favicon.svg", "image/svg+xml"),
        ("vite.svg", "image/svg+xml"),
    ):
        icon = FRONTEND_DIST_DIR / name
        if icon.exists():
            return FileResponse(icon, media_type=media_type)
    raise HTTPException(status_code=404, detail="Not found")


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/favicon.svg", include_in_schema=False)
@app.get("/admin/favicon.ico", include_in_schema=False)
@app.get("/admin/favicon.svg", include_in_schema=False)
@app.get("/admin/vite.svg", include_in_schema=False)
async def admin_favicon():
    return _admin_favicon_response()


@app.get("/admin", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
@app.get("/admin/", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
async def admin_ui():
    """Serve the admin dashboard."""
    dist_index = FRONTEND_DIST_DIR / "index.html"
    if dist_index.exists():
        return HTMLResponse(dist_index.read_text())
    index = ADMIN_UI_DIR / "index.html"
    if not index.exists():
        return HTMLResponse("<h1>Admin UI not found</h1><p>admin_ui/index.html is missing.</p>", status_code=404)
    return HTMLResponse(index.read_text())


app.include_router(api_router)
