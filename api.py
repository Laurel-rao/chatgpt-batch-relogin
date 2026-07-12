"""
api.py — FastAPI service for ChatGPT auth token retrieval + CliProxyAPI admin management.

Design:
  -- Token Retrieval (original) --
  POST /token         → Enqueues a login job, returns job_id immediately (non-blocking).
  GET  /job/{job_id}  → Poll for job status and result.
  DELETE /job/{job_id}→ Remove a completed job.
  GET  /health        → Liveness check.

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

from browser_core import get_chatgpt_token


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


# ── In-memory job store ────────────────────────────────────────────────────────

class JobStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    DONE     = "done"
    FAILED   = "failed"


class Job:
    __slots__ = ("id", "status", "token", "error", "created_at", "finished_at", "email")

    def __init__(self, job_id: str, email: str = ""):
        self.id:          str            = job_id
        self.email:       str            = email
        self.status:      JobStatus      = JobStatus.PENDING
        self.token:       Optional[str]  = None
        self.error:       Optional[str]  = None
        self.created_at:  float          = time.time()
        self.finished_at: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "job_id":      self.id,
            "email":       self.email,
            "status":      self.status,
            "token":       self.token,
            "error":       self.error,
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
    totp_secret: str,
    save_to_auth_dir: bool = False,
) -> None:
    """Acquire the browser semaphore, run the login, update job state.

    get_chatgpt_token is synchronous (SeleniumBase SB is a sync context manager),
    so we run it in a thread-pool executor to avoid blocking the async event loop.

    If save_to_auth_dir is True, the returned token data is persisted as a new
    auth_N.json file in CLIPROXY_AUTH_DIR for use by cliproxyapi.
    """
    job = _jobs[job_id]
    job.status = JobStatus.RUNNING

    async with _semaphore:
        loop = asyncio.get_event_loop()
        try:
            token = await loop.run_in_executor(
                None,
                get_chatgpt_token,
                email,
                password,
                totp_secret,
            )
            job.token  = token
            job.status = JobStatus.DONE

            if save_to_auth_dir:
                _persist_token_to_auth_dir(email, token)

        except Exception as exc:
            job.error  = str(exc)
            job.status = JobStatus.FAILED
        finally:
            job.finished_at = time.time()

    _evict_old_jobs()


def _persist_token_to_auth_dir(email: str, access_token: str) -> None:
    """Save the retrieved token as auth_N.json in CLIPROXY_AUTH_DIR."""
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
        "account_id": "",
        "disabled": False,
        "email": email,
        "expired": "",
        "id_token": access_token,
        "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "refresh_token": "",
        "type": "codex",
    }
    out_path.write_text(json.dumps(auth_data))


def _evict_old_jobs() -> None:
    cutoff = time.time() - JOB_TTL
    stale = [jid for jid, j in _jobs.items() if j.created_at < cutoff]
    for jid in stale:
        del _jobs[jid]


# ── Request / Response models ─────────────────────────────────────────────────

class TokenRequest(BaseModel):
    """Submit an email|password|totp to retrieve a ChatGPT access token."""
    credentials: Optional[str] = None  # pipe-separated: email|pass|2fa
    email:        Optional[str] = None
    password:     Optional[str] = None
    totp_secret:  Optional[str] = None
    # If True, save the resulting token to CLIPROXY_AUTH_DIR automatically
    save_to_proxy: bool = False

    model_config = {"json_schema_extra": {
        "example": {
            "credentials": "user@example.com|MyPassword123|JBSWY3DPEHPK3PXP",
            "save_to_proxy": True,
        }
    }}

    def parse(self):
        """Return (email, password, totp_secret) tuple."""
        if self.credentials:
            parts = self.credentials.split("|")
            email = parts[0].strip() if len(parts) > 0 else ""
            password = parts[1].strip() if len(parts) > 1 else ""
            totp = parts[2].strip() if len(parts) > 2 else ""
            return email, password, totp
        return (
            self.email or "",
            self.password or "",
            self.totp_secret or "",
        )


class JobSubmittedResponse(BaseModel):
    job_id:  str
    status:  JobStatus
    poll_url: str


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
    }


# ── Token endpoints ───────────────────────────────────────────────────────────

@app.post(
    "/token",
    response_model=JobSubmittedResponse,
    status_code=202,
    tags=["Token"],
    summary="Submit a login job",
    description=(
        "Enqueue a ChatGPT login. Accepts JSON with 'credentials' (pipe-separated email|pass|2fa) "
        "or individual 'email', 'password', 'totp_secret' fields. "
        "Set 'save_to_proxy: true' to automatically persist the token to the cliproxyapi auth-dir. "
        "Returns a job_id immediately. Poll GET /job/{job_id} until status is `done` or `failed`."
    ),
)
async def submit_token_job(request: TokenRequest, background_tasks: BackgroundTasks):
    email, password, totp_secret = request.parse()
    if not email or not password:
        raise HTTPException(status_code=422, detail="email and password are required")

    job_id = str(uuid.uuid4())
    _jobs[job_id] = Job(job_id, email=email)

    background_tasks.add_task(
        _run_login_job,
        job_id,
        email,
        password,
        totp_secret,
        request.save_to_proxy,
    )

    return JobSubmittedResponse(
        job_id=job_id,
        status=JobStatus.PENDING,
        poll_url=f"/job/{job_id}",
    )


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


# ── Admin UI ──────────────────────────────────────────────────────────────────

@app.get("/admin", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
@app.get("/admin/", response_class=HTMLResponse, tags=["Admin UI"], include_in_schema=False)
async def admin_ui():
    """Serve the admin dashboard."""
    index = ADMIN_UI_DIR / "index.html"
    if not index.exists():
        return HTMLResponse("<h1>Admin UI not found</h1><p>admin_ui/index.html is missing.</p>", status_code=404)
    return HTMLResponse(index.read_text())
