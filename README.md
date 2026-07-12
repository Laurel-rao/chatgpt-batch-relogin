# ChatGPT2Token

**Automated ChatGPT access-token retrieval** via stealth browser automation.

Supports native OpenAI login, Google SSO, and TOTP 2FA — runs headless on servers and in Docker via Xvfb.  
Exposed as a **REST API** with async job queuing, or callable directly from the command line.

---

## Table of Contents

- [How it Works](#how-it-works)
- [Features](#features)
- [Project Structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [CLI Usage](#cli-usage)
- [API Usage](#api-usage)
  - [Endpoints](#endpoints)
  - [Example Flow](#example-flow)
- [Docker](#docker)
- [Configuration](#configuration)
- [Architecture](#architecture)

---

## How it Works

1. A headful Chromium browser navigates to `chatgpt.com` and clicks **Log in**.
2. The email is submitted and the resulting URL is inspected:
   - **OpenAI native** (`auth.openai.com`) → fills password, handles TOTP 2FA.
   - **Google SSO** (`accounts.google.com`) → fills Google email, password, handles TOTP 2FA.
3. After a successful redirect back to `chatgpt.com`, the script fetches `/api/auth/session` and extracts the `accessToken`.
4. On headless servers (no `DISPLAY`), an **Xvfb virtual framebuffer** is started automatically so Chrome still runs in "headful" mode — preserving its full browser fingerprint against bot detection.

---

## Features

| Feature | Details |
|---|---|
| 🔐 OpenAI native login | Email + password flow |
| 🔐 Google SSO login | Auto-detected by post-email URL |
| 📱 TOTP 2FA | Generated in-process via `pyotp` |
| 🖥️ Server / Docker | Xvfb auto-started when no display found |
| 🚀 REST API | FastAPI + async job queue (non-blocking) |
| ⚙️ Concurrency control | Semaphore caps simultaneous browser instances |
| 🐳 Docker-ready | Single `docker build && docker run` |

---

## Project Structure

```
ChatGPT2Token/
├── browser_core.py   # Core Playwright automation (shared by CLI & API)
├── get_token.py      # CLI entrypoint
├── api.py            # FastAPI REST service
├── requirements.txt  # Python dependencies
└── Dockerfile        # Container image (includes Xvfb + Playwright Chromium)
```

---

## Prerequisites

**System packages** (Ubuntu / Debian):
```bash
sudo apt-get install -y xvfb xauth
```
> Not needed if running inside Docker — the image installs everything.

**Python**: 3.10+

---

## Installation

```bash
git clone https://github.com/PetterPet01/ChatGPT2Token.git
cd ChatGPT2Token

pip install -r requirements.txt
playwright install chromium
playwright install-deps chromium
```

---

## CLI Usage

```bash
python3 get_token.py "email|password|totp_secret"
```

**Example:**
```bash
python3 get_token.py "user@example.com|MyPassword123|JBSWY3DPEHPK3PXP"
```

**Output:**
```
[*] Starting login flow...
==================================================
ACCESS TOKEN:
eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...
==================================================
```

If the account has no 2FA, the `totp_secret` field is still required — pass any placeholder string (e.g. `none`).

---

## API Usage

Start the server:

```bash
uvicorn api:app --host 0.0.0.0 --port 8000
```

Interactive docs at **[http://localhost:8000/docs](http://localhost:8000/docs)**.

### Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/token` | Submit a login job → returns `job_id` immediately |
| `GET` | `/job/{job_id}` | Poll job status and retrieve token when done |
| `DELETE` | `/job/{job_id}` | Delete a finished job from memory |
| `GET` | `/health` | Liveness check + active job counts |

### Example Flow

**1. Submit a job:**
```bash
curl -s -X POST http://localhost:8000/token \
  -H "Content-Type: application/json" \
  -d '{
    "email":       "user@example.com",
    "password":    "MyPassword123",
    "totp_secret": "JBSWY3DPEHPK3PXP"
  }'
```

**Response (HTTP 202 — immediate):**
```json
{
  "job_id":   "a3f1c7d2-...",
  "status":   "pending",
  "poll_url": "/job/a3f1c7d2-..."
}
```

**2. Poll for the result** (login takes ~30–60 s):
```bash
curl http://localhost:8000/job/a3f1c7d2-...
```

```json
{
  "job_id":      "a3f1c7d2-...",
  "status":      "done",
  "token":       "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "error":       null,
  "created_at":  1720000000.0,
  "finished_at": 1720000042.3
}
```

**3. Clean up:**
```bash
curl -X DELETE http://localhost:8000/job/a3f1c7d2-...
```

**Job status lifecycle:**

```
pending → running → done
                 ↘ failed
```

---

## Docker

**Build and run:**
```bash
docker build -t chatgpt2token .
docker run -p 8000:8000 chatgpt2token
```

**With custom concurrency:**
```bash
docker run -p 8000:8000 \
  -e MAX_CONCURRENT_BROWSERS=5 \
  -e JOB_TTL_SECONDS=3600 \
  chatgpt2token
```

**CLI mode inside Docker:**
```bash
docker run --rm chatgpt2token \
  python3 get_token.py "user@example.com|MyPassword123|SECRET"
```

---

## Configuration

All settings are controlled via environment variables:

| Variable | Default | Description |
|---|---|---|
| `MAX_CONCURRENT_BROWSERS` | `3` | Max simultaneous browser instances. Each uses ~300–400 MB RAM. |
| `JOB_TTL_SECONDS` | `1800` | Seconds to keep a finished job in memory before auto-eviction. |

---

## Architecture

```
Client
  │
  │  POST /token {email, password, totp_secret}
  ▼
FastAPI (api.py)
  │   ← returns job_id immediately (HTTP 202)
  │
  │  background task
  ▼
asyncio.Semaphore  ← caps MAX_CONCURRENT_BROWSERS parallel browsers
  │
  ▼
get_chatgpt_token()  (browser_core.py)
  │
  ├── No DISPLAY?  →  start Xvfb virtual framebuffer
  │
  ├── Launch headful Chromium
  │
  ├── Navigate chatgpt.com → Log in
  │
  ├── Email submit
  │     ├── accounts.google.com?  →  Google SSO flow + TOTP
  │     └── auth.openai.com?      →  OpenAI flow + TOTP
  │
  ├── Wait for chatgpt.com redirect
  │
  └── Fetch /api/auth/session  →  return accessToken
```

---

## Notes

- **Concurrency**: Each Chromium instance uses ~300–400 MB RAM. Start with `MAX_CONCURRENT_BROWSERS=3` and scale up based on available memory.
- **Single worker**: Run uvicorn with `--workers 1`. The semaphore lives in-process; multiple workers would each get their own uncoordinated semaphore.
- **Scale horizontally**: Deploy multiple containers behind a load balancer rather than increasing workers inside a single container.
- **Cloudflare / CAPTCHA**: Running Chrome in headful mode (via Xvfb) is the best available defense. Manual intervention may occasionally be required for CAPTCHA challenges.
