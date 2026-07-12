"""
api.py — FastAPI service for ChatGPT auth token retrieval.

Design:
  POST /token  →  Enqueues a login job, returns job_id immediately (non-blocking).
  GET  /job/{job_id}  →  Poll for job status and result.
  GET  /health  →  Liveness check.

Concurrency:
  A semaphore (MAX_CONCURRENT_BROWSERS env var, default 3) caps the number of
  simultaneous browser instances to prevent OOM on memory-constrained servers.
  Excess requests queue automatically via asyncio.

Usage:
  uvicorn api:app --host 0.0.0.0 --port 8000
  uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1  (single worker required for shared semaphore)
"""

import asyncio
import uuid
import os
import time
from enum import Enum
from typing import Optional

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from browser_core import get_chatgpt_token


# ── Config ────────────────────────────────────────────────────────────────────

MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT_BROWSERS", "3"))
JOB_TTL = int(os.environ.get("JOB_TTL_SECONDS", str(60 * 30)))  # keep jobs 30 min

# ── In-memory job store ────────────────────────────────────────────────────────

class JobStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    DONE     = "done"
    FAILED   = "failed"


class Job:
    __slots__ = ("id", "status", "token", "error", "created_at", "finished_at")

    def __init__(self, job_id: str):
        self.id:          str            = job_id
        self.status:      JobStatus      = JobStatus.PENDING
        self.token:       Optional[str]  = None
        self.error:       Optional[str]  = None
        self.created_at:  float          = time.time()
        self.finished_at: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "job_id":      self.id,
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
    title="ChatGPT Auth Retrieval API",
    description=(
        "Submit credentials to retrieve a ChatGPT access token. "
        "Login is async (30-60s); poll /job/{job_id} for the result."
    ),
    version="1.0.0",
)


# ── Background worker ─────────────────────────────────────────────────────────

async def _run_login_job(job_id: str, email: str, password: str, totp_secret: str) -> None:
    """Acquire the browser semaphore, run the login, update job state.

    get_chatgpt_token is synchronous (SeleniumBase SB is a sync context manager),
    so we run it in a thread-pool executor to avoid blocking the async event loop.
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
        except Exception as exc:
            job.error  = str(exc)
            job.status = JobStatus.FAILED
        finally:
            job.finished_at = time.time()

    # Evict old jobs to keep memory bounded
    _evict_old_jobs()


def _evict_old_jobs() -> None:
    cutoff = time.time() - JOB_TTL
    stale = [jid for jid, j in _jobs.items() if j.created_at < cutoff]
    for jid in stale:
        del _jobs[jid]


# ── Request / Response models ─────────────────────────────────────────────────

class TokenRequest(BaseModel):
    email:        str
    password:     str
    totp_secret:  str

    model_config = {"json_schema_extra": {
        "example": {
            "email":       "user@example.com",
            "password":    "MyPassword123",
            "totp_secret": "JBSWY3DPEHPK3PXP",
        }
    }}


class JobSubmittedResponse(BaseModel):
    job_id:  str
    status:  JobStatus
    poll_url: str


# ── Endpoints ─────────────────────────────────────────────────────────────────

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


@app.post(
    "/token",
    response_model=JobSubmittedResponse,
    status_code=202,
    tags=["Token"],
    summary="Submit a login job",
    description=(
        "Enqueue a ChatGPT login. Returns a job_id immediately. "
        "Poll GET /job/{job_id} until status is `done` or `failed`."
    ),
)
async def submit_token_job(request: TokenRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    _jobs[job_id] = Job(job_id)

    background_tasks.add_task(
        _run_login_job,
        job_id,
        request.email,
        request.password,
        request.totp_secret,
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
