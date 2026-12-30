"""
api.py — FastAPI service for ChatGPT auth token retrieval + CliProxyAPI admin management.

Design:
  -- Token Retrieval (sub2api OpenAI OAuth via Patchright) --
  POST /token         → Enqueues a login job, returns job_id immediately (non-blocking).
  POST /token/batch   → Enqueues one login job per account line/list item.
  GET  /job/{job_id}  → Poll for job status, token and metadata.
  DELETE /job/{job_id}→ Remove a completed job.
  GET  /health        → Liveness check + sub2api configuration flags.

  -- Admin: sub2api --
  GET    /admin/sub2api/config        → Non-sensitive sub2api configuration summary.

  -- Admin: Account Management --
  GET    /admin/accounts              → List all auth JSON files from auth-dir with metadata.
  DELETE /admin/accounts/{filename}   → Remove an auth file from auth-dir.
  PATCH  /admin/accounts/{filename}   → Toggle 'disabled' flag on an auth file.

  -- Admin: Config Management --
  GET   /admin/config                 → Read cliproxyapi config.yaml, return as JSON.
  PUT   /admin/config                 → Write full config.yaml from JSON body.
  PATCH /admin/config                 → Update specific top-level fields in config.yaml.
  POST  /admin/cliproxy/restart       → Reload cliproxyapi (systemctl --user restart).
  GET   /admin/cliproxy/status        → Check if cliproxyapi service is running.

  -- Admin UI --
  GET /admin          → Serve the web admin dashboard (index.html).
  GET /admin/static/* → Serve admin UI static assets.

Concurrency:
  A semaphore (MAX_CONCURRENT_BROWSERS env var, default 3) caps simultaneous browser instances.

Usage:
  uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
"""

import asyncio
import uuid
import os
import time
import json
import subprocess
import glob
import re
from enum import Enum
from pathlib import Path
from typing import Optional, Any

import yaml
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from account_probe import probe_access_token
from account_store import SavedAccountStore
from oauth_core import Sub2APIClient, get_chatgpt_token_oauth


# ── Config ────────────────────────────────────────────────────────────────────

MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT_BROWSERS", "3"))
JOB_TTL = int(os.environ.get("JOB_TTL_SECONDS", str(60 * 30)))  # keep jobs 30 min

CLIPROXY_CONFIG_PATH = Path(
    os.environ.get("CLIPROXY_CONFIG_PATH", "/home/pet/cliproxyapi/config.yaml")
)
CLIPROXY_AUTH_DIR = Path(
    os.environ.get("CLIPROXY_AUTH_DIR", os.path.expanduser("~/.cli-proxy-api"))
)
ADMIN_UI_DIR = Path(__file__).parent / "admin_ui"
SAVED_ACCOUNTS_DIR = Path(
    os.environ.get(
        "SAVED_ACCOUNTS_DIR",
        str(Path(__file__).parent / "data" / "saved_accounts"),
    )
)
SAVED_ACCOUNTS_STORE = SavedAccountStore(SAVED_ACCOUNTS_DIR)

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
SUB2API_PROFILE_DIR = str(
    _sub2api_setting(
        "profile_dir",
        os.environ.get(
            "SUB2API_PROFILE_DIR", str(Path.home() / ".sub2api_profiles")
        ),
    )
)
SUB2API_HEADLESS = bool(
    _sub2api_setting(
        "headless",
        os.environ.get("SUB2API_HEADLESS", "false").lower()
        in ("1", "true", "yes", "on"),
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
        "email", "metadata", "saved_id",
    )

    def __init__(self, job_id: str, email: str = ""):
        self.id:          str            = job_id
        self.email:       str            = email
        self.status:      JobStatus      = JobStatus.PENDING
        self.token:       Optional[str]  = None
        self.error:       Optional[str]  = None
        self.metadata:    Optional[dict] = None
        self.saved_id:    Optional[str]  = None
        self.created_at:  float          = time.time()
        self.finished_at: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "job_id":      self.id,
            "email":       self.email,
            "status":      self.status,
            "token":       self.token,
            "error":       self.error,
            "metadata":    self.metadata,
            "saved_id":    self.saved_id,
            "created_at":  self.created_at,
            "finished_at": self.finished_at,
        }


_jobs: dict[str, Job] = {}
_semaphore = asyncio.Semaphore(MAX_CONCURRENT)


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(
    title="ChatGPT Auth Retrieval & CliProxyAPI Admin",
    description=(
        "Submit credentials to retrieve a ChatGPT access token. "
        "Also provides admin endpoints to manage CliProxyAPI config and accounts."
    ),
    version="2.0.0",
)

# Mount static assets for admin UI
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

    def _mark_failed(error: str) -> None:
        try:
            SAVED_ACCOUNTS_STORE.mark_login_failed(email, job_id, error)
        except Exception:
            pass

    if not SUB2API_ADMIN_TOKEN and not (SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD):
        job.error = (
            "sub2api backend is not configured. Set SUB2API_ADMIN_TOKEN "
            "or both SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD."
        )
        job.status = JobStatus.FAILED
        job.finished_at = time.time()
        _mark_failed(job.error)
        _evict_old_jobs()
        return

    async with _semaphore:
        try:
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
        finally:
            job.finished_at = time.time()

    _evict_old_jobs()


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


# ── Request / Response models ─────────────────────────────────────────────────

def _parse_credential_line(raw: str) -> tuple[str, str, str]:
    """Parse a single credential line supporting '----' or '|' delimiters."""
    line = raw.strip()
    if not line:
        return "", "", ""
    if "----" in line:
        parts = line.split("----", 2)
    elif "|" in line:
        parts = line.split("|", 2)
    else:
        return "", "", ""
    email = parts[0].strip() if len(parts) > 0 else ""
    password = parts[1].strip() if len(parts) > 1 else ""
    totp = parts[2].strip() if len(parts) > 2 else ""
    return email, password, totp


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


# ── System endpoints ──────────────────────────────────────────────────────────

@app.get("/health", tags=["System"])
async def health():
    """Liveness check."""
    return {
        "status": "ok",
        "active_jobs":  sum(1 for j in _jobs.values() if j.status == JobStatus.RUNNING),
        "pending_jobs": sum(1 for j in _jobs.values() if j.status == JobStatus.PENDING),
        "total_jobs":   len(_jobs),
        "max_concurrent_browsers": MAX_CONCURRENT,
        "sub2api_configured": bool(
            SUB2API_ADMIN_TOKEN or (SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD)
        ),
        "sub2api_base": SUB2API_BASE,
    }


# ── Token endpoints ───────────────────────────────────────────────────────────

@app.post(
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
        "Returns a job_id immediately. Poll GET /job/{job_id} until status is `done` or `failed`."
    ),
)
async def submit_token_job(request: TokenRequest, background_tasks: BackgroundTasks):
    email, password, totp_secret = request.parse()
    if not email or not password:
        raise HTTPException(
            status_code=422,
            detail="email and password are required (use 'email----password----2fa' or 'email|password|2fa')",
        )

    job_id = str(uuid.uuid4())
    _jobs[job_id] = Job(job_id, email=email)
    try:
        SAVED_ACCOUNTS_STORE.upsert_credentials(
            email, password, totp_secret or "", job_id
        )
    except Exception as exc:
        print(f"[!] Failed to save credentials for {email}: {exc}")

    background_tasks.add_task(
        _run_login_job,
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
        poll_url=f"/job/{job_id}",
    )


@app.post(
    "/token/batch",
    response_model=BatchJobSubmittedResponse,
    status_code=202,
    tags=["Token"],
    summary="Submit multiple login jobs",
    description=(
        "Enqueue multiple ChatGPT logins via sub2api OAuth from newline-separated 'credentials' "
        "(auto-detects 'email----pass----2fa' or 'email|pass|2fa' per line) "
        "or an 'accounts' list. Per-account 'sub2api_group' and 'select_business' overrides are supported."
    ),
)
async def submit_batch_token_jobs(request: BatchTokenRequest, background_tasks: BackgroundTasks):
    parsed_accounts: list[tuple[str, str, str, bool, Optional[str], Optional[bool]]] = []

    if request.credentials:
        for idx, raw_line in enumerate(request.credentials.splitlines(), start=1):
            line = raw_line.strip()
            if not line:
                continue
            email, password, totp_secret = _parse_credential_line(line)
            if not email or not password:
                raise HTTPException(
                    status_code=422,
                    detail=f"Line {idx}: invalid format (expected email----password----2fa or email|password|2fa)",
                )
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
        try:
            SAVED_ACCOUNTS_STORE.upsert_credentials(
                email, password, totp_secret or "", job_id
            )
        except Exception as exc:
            print(f"[!] Failed to save credentials for {email}: {exc}")
        background_tasks.add_task(
            _run_login_job,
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
                poll_url=f"/job/{job_id}",
            )
        )

    return BatchJobSubmittedResponse(count=len(submitted), jobs=submitted)


@app.get(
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


@app.delete(
    "/job/{job_id}",
    tags=["Token"],
    summary="Delete a completed job",
    description="Remove a job from the store (e.g., after you've read the token).",
)
async def delete_job(job_id: str):
    job = _jobs.pop(job_id, None)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found or already deleted.")
    return {"deleted": job_id}


@app.get("/jobs", tags=["Token"], summary="List all jobs")
async def list_jobs():
    """Return a summary list of all in-memory jobs."""
    return [j.to_dict() for j in _jobs.values()]


# ── Admin: Account management ─────────────────────────────────────────────────

@app.get("/admin/accounts", tags=["Admin - Accounts"], summary="List auth accounts")
async def list_accounts():
    """List all auth JSON files in the cliproxyapi auth-dir."""
    return _list_auth_files()


@app.delete("/admin/accounts/{filename}", tags=["Admin - Accounts"], summary="Delete an auth account")
async def delete_account(filename: str):
    """Remove an auth JSON file from the auth-dir."""
    if not re.match(r"^auth_\d+\.json$", filename):
        raise HTTPException(status_code=400, detail="Invalid filename format.")
    path = CLIPROXY_AUTH_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"File '{filename}' not found.")
    path.unlink()
    return {"deleted": filename}


@app.patch("/admin/accounts/{filename}", tags=["Admin - Accounts"], summary="Toggle account disabled state")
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

@app.get("/admin/config", tags=["Admin - Config"], summary="Get full cliproxyapi config")
async def get_config():
    """Read the full cliproxyapi config.yaml and return it as JSON."""
    return _read_config()


@app.put("/admin/config", tags=["Admin - Config"], summary="Write full cliproxyapi config")
async def put_config(request: Request):
    """Replace the entire cliproxyapi config.yaml with the provided JSON body."""
    body = await request.json()
    _write_config(body)
    return {"status": "written", "path": str(CLIPROXY_CONFIG_PATH)}


@app.patch("/admin/config", tags=["Admin - Config"], summary="Patch specific config fields")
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

@app.get("/admin/cliproxy/status", tags=["Admin - Service"], summary="Get cliproxyapi service status")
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


@app.post("/admin/cliproxy/restart", tags=["Admin - Service"], summary="Restart cliproxyapi service")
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


@app.post("/admin/cliproxy/start", tags=["Admin - Service"], summary="Start cliproxyapi service")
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


@app.post("/admin/cliproxy/stop", tags=["Admin - Service"], summary="Stop cliproxyapi service")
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


@app.post("/admin/cliproxy/enable", tags=["Admin - Service"], summary="Enable cliproxyapi service on boot")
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
    admin_token: Optional[str] = None
    admin_email: Optional[str] = None
    admin_password: Optional[str] = None
    clear_admin_token: bool = False
    clear_admin_password: bool = False


@app.get("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Get sub2api backend config")
async def get_sub2api_config():
    """Return non-sensitive sub2api backend configuration."""
    return _sub2api_public_config()


@app.put("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Update sub2api backend config")
@app.patch("/admin/sub2api/config", tags=["Admin - sub2api"], summary="Update sub2api backend config")
async def update_sub2api_config(patch: Sub2APIConfigUpdate):
    """Update sub2api settings at runtime and persist them under data/."""
    global SUB2API_BASE, SUB2API_ADMIN_TOKEN, SUB2API_ADMIN_EMAIL, SUB2API_ADMIN_PASSWORD
    global SUB2API_GROUP_NAME, SUB2API_REDIRECT_URI, SUB2API_SELECT_BUSINESS
    global SUB2API_PROFILE_DIR, SUB2API_HEADLESS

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
    profile_dir = (
        SUB2API_PROFILE_DIR
        if patch.profile_dir is None
        else patch.profile_dir.strip()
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


@app.get("/admin/sub2api/groups", tags=["Admin - sub2api"], summary="List sub2api groups")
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

@app.get(
    "/admin/saved-accounts",
    tags=["Admin - Saved Accounts"],
    summary="List saved login results",
)
async def list_saved_accounts():
    """Return summaries (without tokens) of every saved login result."""
    return {"accounts": SAVED_ACCOUNTS_STORE.list()}


@app.get(
    "/admin/saved-accounts/{saved_id}/export",
    tags=["Admin - Saved Accounts"],
    summary="Export a saved account as sub2api-format JSON",
)
async def export_saved_account(saved_id: str):
    """Return a sub2api account-backup payload importable via sub2api's Import Data."""
    try:
        payload = await asyncio.to_thread(SAVED_ACCOUNTS_STORE.export_payload, saved_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if payload is None:
        raise HTTPException(status_code=404, detail="Saved account not found")
    return JSONResponse(payload)


@app.delete(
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


@app.get(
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


async def _probe_saved_account(record: dict) -> dict:
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    result = await asyncio.to_thread(
        probe_access_token,
        metadata.get("access_token") or "",
        metadata.get("expires_at"),
    )
    await asyncio.to_thread(SAVED_ACCOUNTS_STORE.update_probe, record["id"], result)
    return result


@app.post(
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


@app.post(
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

@app.get("/admin", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
@app.get("/admin/", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
async def admin_ui():
    """Serve the admin dashboard."""
    index = ADMIN_UI_DIR / "index.html"
    if not index.exists():
        return HTMLResponse("<h1>Admin UI not found</h1><p>admin_ui/index.html is missing.</p>", status_code=404)
    return HTMLResponse(index.read_text())
