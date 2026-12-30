# ChatGPT2Token

**Automated ChatGPT access-token retrieval via the sub2api OpenAI OAuth flow.**

A stealthy Patchright (Playwright fork) browser signs in to OpenAI with email / password / optional TOTP, captures the OAuth callback, and hands the code to a sub2api backend. The backend exchanges it for tokens, stores the new OpenAI OAuth account in the chosen group, and this service returns the access token. It can also write the token to CliProxyAPI's `auth_*.json` directory.

Exposed as a **REST API** with async job queuing (single or batch), a **web admin dashboard**, or callable directly from the **CLI**.

---

## Table of Contents

- [How it Works](#how-it-works)
- [Features](#features)
- [Project Structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [CLI Usage](#cli-usage)
- [API Usage](#api-usage)
  - [Endpoints](#endpoints)
  - [Single Account](#single-account)
  - [Batch Accounts](#batch-accounts)
- [Admin Dashboard](#admin-dashboard)
- [Docker](#docker)
- [Architecture](#architecture)
- [Notes](#notes)

---

## How it Works

1. The service calls sub2api `POST /api/v1/admin/openai/generate-auth-url` and receives an OAuth `auth_url` + `session_id`.
2. Patchright launches Google Chrome with a **fresh per-run profile**, opens the auth URL, and fills email → password → TOTP (if the account has 2FA) → Business/Team workspace (if enabled and shown).
3. The browser is redirected to `SUB2API_REDIRECT_URI` (default `http://localhost:1455/auth/callback?code=...&state=...`). Nothing needs to listen on that port — the browser context intercepts the callback, captures its URL from the network request, and shows a local “Login complete” page instead of Chrome's `chrome-error://chromewebdata/`.
4. The captured `code` + `state` + `session_id` are sent to sub2api `POST /api/v1/admin/openai/exchange-code`, which returns the OpenAI token info (`access_token`, `refresh_token`, `id_token`, `expires_at`, `chatgpt_account_id`, …).
5. The service creates the OpenAI OAuth account in sub2api (`POST /api/v1/admin/accounts`, `platform=openai`, `type=oauth`, `group_ids=[target group]`), so the account is immediately usable by sub2api.
6. The original credentials (email / password / 2FA secret, recorded when the job is submitted) and the latest login result are saved to an account profile under `SAVED_ACCOUNTS_DIR` (`data/saved_accounts/` by default). The Accounts tab lists these profiles and can probe token liveness via `GET https://chatgpt.com/backend-api/me`.
7. The access token is returned in the job result. With `save_to_proxy: true` a full CliProxyAPI `auth_N.json` (access/refresh/id token, expiry, account id) is written to `CLIPROXY_AUTH_DIR`. The admin UI **does not** save to CliProxyAPI; it only creates the sub2api account and returns the token.

> `browser_core.py` (direct SeleniumBase chatgpt.com login) is kept for backward compatibility but is no longer used by the API or CLI.

---

## Features

| Feature | Details |
|---|---|
| 🔐 OpenAI OAuth via sub2api | Auth URL generation, code exchange, account creation |
| 📱 TOTP 2FA | Optional; generated in-process via `pyotp` when the account asks for it |
| 🏢 Workspace selection | Optional Business/Team workspace picker support |
| 👥 Single & batch jobs | `POST /token` and `POST /token/batch` (multi-line credentials) |
| 🗂️ Managed accounts | Accounts tab saves original email / password / 2FA secret and latest login result per email |
| 🩺 Liveness probe | Per-account or Probe All: token checked against `chatgpt.com/backend-api/me` (alive / dead / error) |
| 📤 sub2api JSON | Copy or download a sub2api-importable `{exported_at, proxies, accounts:[...]}` payload |
| ⚙️ Concurrency control | Semaphore caps simultaneous browsers; each job gets an isolated temporary Chrome profile |
| 🧾 CliProxyAPI persistence | Optional full `auth_N.json` with refresh/id tokens and expiry |
| 📊 Admin dashboard | Accounts, config, jobs, and sub2api backend status at `/admin` |
| 🐳 Docker-ready | Chrome + Xvfb included; headed Chrome runs through `xvfb-run` |

---

## Project Structure

```
ChatGPT2Token/
├── oauth_core.py     # Patchright OAuth flow + sub2api HTTP client
├── account_store.py  # Managed account profiles (credentials + login result + probe) + sub2api JSON export
├── account_probe.py  # Token liveness probe via chatgpt.com/backend-api/me
├── api.py            # FastAPI REST service + admin API + serves admin UI
├── get_token.py      # CLI entrypoint
├── browser_core.py   # Legacy SeleniumBase direct-login flow (unused by API/CLI)
├── admin_ui/         # Single-page admin dashboard
├── tests/            # Unit tests (mocked sub2api/browser flow)
├── requirements.txt
├── requirements-dev.txt  # Runtime deps + pytest/httpx
├── pytest.ini        # Disables SeleniumBase's folder-wiping pytest plugin
├── .env.example      # Example environment configuration (not auto-loaded)
├── Dockerfile
└── AGENTS.md
```

---

## Prerequisites

- **Python** 3.10+
- **Google Chrome** installed on the host (`channel="chrome"` is used).
- A **sub2api** backend reachable from this service, plus either:
  - an admin API key (`admin-...` / `adm_sc_...`) set as `SUB2API_ADMIN_TOKEN`, or
  - admin email + password (`SUB2API_ADMIN_EMAIL` / `SUB2API_ADMIN_PASSWORD`).
- The target group name (`SUB2API_GROUP_NAME`) must exist in sub2api. If it does not, the error lists the available groups.
- On headless Linux hosts, an X display (e.g. `xvfb-run`) is needed unless `SUB2API_HEADLESS=true`.

---

## Installation

```bash
git clone https://github.com/PetterPet01/ChatGPT2Token.git
cd ChatGPT2Token

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # includes runtime deps + pytest/httpx for tests
patchright install chrome             # no-op if Google Chrome is already installed
python -m pytest tests -q
```

---

## Configuration

Environment variables (see [`.env.example`](.env.example)):

| Variable | Default | Description |
|---|---|---|
| `SUB2API_BASE` | `http://127.0.0.1:8080` | sub2api backend base URL |
| `SUB2API_ADMIN_TOKEN` | — | Admin API key (`admin-...` / `adm_sc_...`) or admin JWT. API keys are sent as `x-api-key`, JWTs as `Authorization: Bearer` |
| `SUB2API_ADMIN_EMAIL` | — | Admin email, used when no token is set |
| `SUB2API_ADMIN_PASSWORD` | — | Admin password, used when no token is set |
| `SUB2API_GROUP_NAME` | `codex` | Default target group name (must exist; the admin UI lists active OpenAI and composite groups and lets you pick one per submission) |
| `SUB2API_REDIRECT_URI` | `http://localhost:1455/auth/callback` | OAuth callback URI registered with the auth flow |
| `SUB2API_SELECT_BUSINESS` | `true` | Click a Business/Team workspace entry when the picker appears |
| `SUB2API_PROFILE_DIR` | `~/.sub2api_profiles` | Base directory for per-run temporary Chrome profiles |
| `SUB2API_HEADLESS` | `false` | Run the browser headless |
| `MAX_CONCURRENT_BROWSERS` | `3` | Max simultaneous browser jobs |
| `JOB_TTL_SECONDS` | `1800` | Seconds to keep finished jobs in memory |
| `SAVED_ACCOUNTS_DIR` | `./data/saved_accounts` | Directory for account profiles (original credentials + login info + probe results). Files are 0600 and `data/` is gitignored |
| `SUB2API_CONFIG_PATH` | `./data/sub2api_config.json` | Values saved from the Config tab (base, admin token/email/password, group, redirect URI, browser options). Overrides env defaults on restart; file is 0600 and gitignored |
| `CLIPROXY_CONFIG_PATH` | `/home/pet/cliproxyapi/config.yaml` | CliProxyAPI config file |
| `CLIPROXY_AUTH_DIR` | `~/.cli-proxy-api` | CliProxyAPI auth JSON directory |

The `.env` file is **not** loaded automatically. Export the variables, e.g.:

```bash
set -a && source .env && set +a
```

> The default group name is `codex` for compatibility with the original standalone script. If that group does not exist, the admin UI automatically selects the first active OpenAI group from `GET /admin/sub2api/groups`; API/CLI callers should pass `sub2api_group` / `SUB2API_GROUP_NAME` explicitly. A failed lookup lists the available groups.

---

## CLI Usage

```bash
python3 get_token.py "email|password|totp_secret"
python3 get_token.py "email----password----totp_secret"
```

The 2FA secret is optional (`email|password` works for accounts without 2FA). Both delimiters are auto-detected, so a line copied from the admin UI's format also works.

**Example:**

```bash
export SUB2API_BASE="https://your-sub2api.example"
export SUB2API_ADMIN_TOKEN="admin-..."
export SUB2API_GROUP_NAME="your-group"

python3 get_token.py "user@example.com----MyPassword123----JBSWY3DPEHPK3PXP"
```

**Output:**

```
[*] Starting sub2api OAuth login flow...
[*] Requesting OpenAI OAuth URL from sub2api...
[*] Opening authorization URL in browser...
...
==================================================
ACCESS TOKEN:
eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...
==================================================

[*] sub2api account id: 123
```

---

## API Usage

Start the server (single worker):

```bash
uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1
```

Interactive docs at **[http://localhost:8000/docs](http://localhost:8000/docs)**.

### Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/token` | Submit a login job → returns `job_id` immediately (HTTP 202) |
| `POST` | `/token/batch` | Submit multiple logins from multi-line credentials or an `accounts` list |
| `GET` | `/job/{job_id}` | Poll job status / retrieve the access token and metadata |
| `DELETE` | `/job/{job_id}` | Delete a finished job from memory |
| `GET` | `/jobs` | List all in-memory jobs |
| `GET` | `/health` | Liveness check + sub2api configuration flags |
| `GET` | `/admin/sub2api/config` | Non-sensitive sub2api configuration summary |
| `GET` | `/admin/sub2api/groups` | List sub2api groups (with `default_group` / `default_available`) for the UI group picker |
| `GET` | `/admin/saved-accounts` | List managed accounts (summaries only — never passwords, TOTP secrets or tokens) |
| `GET` | `/admin/saved-accounts/{id}/credentials` | Original saved credentials (`email----password----totp`) for Copy Creds / re-login |
| `GET` | `/admin/saved-accounts/{id}/export` | sub2api-format JSON payload (importable via sub2api Import Data) |
| `POST` | `/admin/saved-accounts/{id}/probe` | Probe token liveness; result is persisted on the account |
| `POST` | `/admin/saved-accounts/probe-all` | Probe all managed accounts |
| `DELETE` | `/admin/saved-accounts/{id}` | Delete the managed account profile (sub2api account is not touched) |
| `GET` | `/admin/accounts` | Legacy: list CliProxyAPI auth files |
| `DELETE` | `/admin/accounts/{filename}` | Legacy: remove a CliProxyAPI auth file |
| `PATCH` | `/admin/accounts/{filename}` | Legacy: toggle the `disabled` flag |
| `GET/PUT/PATCH` | `/admin/config` | Read / write / patch CliProxyAPI config.yaml |
| `GET/POST` | `/admin/cliproxy/{status,start,restart,stop,enable}` | CliProxyAPI service control |
| `GET` | `/admin` | Web admin dashboard |

### Single Account

**1. Submit a job:**

```bash
curl -s -X POST http://localhost:8000/token \
  -H "Content-Type: application/json" \
  -d '{
    "credentials": "user@example.com----MyPassword123----JBSWY3DPEHPK3PXP",
    "save_to_proxy": false,
    "sub2api_group": "codex"
  }'
```

Or use individual fields (`email`, `password`, `totp_secret`; 2FA optional). `sub2api_group` and `select_business` are optional per-request overrides. `credentials` also accepts the pipe format `email|password|totp`.

**Response (HTTP 202 — immediate):**

```json
{
  "job_id": "a3f1c7d2-...",
  "status": "pending",
  "poll_url": "/job/a3f1c7d2-..."
}
```

**2. Poll for the result** (login takes ~30–90 s):

```bash
curl http://localhost:8000/job/a3f1c7d2-...
```

```json
{
  "job_id": "a3f1c7d2-...",
  "email": "user@example.com",
  "status": "done",
  "token": "eyJhbGciOiJSUzI1NiIs...",
  "error": null,
  "metadata": {
    "access_token": "eyJ...",
    "refresh_token": "v1...",
    "id_token": "eyJ...",
    "expires_at": 1798599999,
    "email": "user@example.com",
    "chatgpt_account_id": "acct-...",
    "sub2api_account_id": 123,
    "sub2api_account_name": "user@example.com",
    "sub2api_group_id": 3
  },
  "created_at": 1798599000.0,
  "finished_at": 1798599050.3
}
```

When `save_to_proxy: true`, a full `auth_N.json` is also written to `CLIPROXY_AUTH_DIR`. If that write fails (for example `~/.cli-proxy-api` is not writable), the job still finishes as `done` and the error is recorded in `metadata.cli_proxy_save_error`.

**3. Clean up:**

```bash
curl -X DELETE http://localhost:8000/job/a3f1c7d2-...
```

**Job status lifecycle:**

```
pending → running → done
                 ↘ failed
```

### Batch Accounts

One account per line, both `----` and `|` delimiters are auto-detected:

```bash
curl -s -X POST http://localhost:8000/token/batch \
  -H "Content-Type: application/json" \
  -d '{
    "credentials": "user1@example.com----pass1----TOTP1\nuser2@example.com|pass2|TOTP2",
    "save_to_proxy": true
  }'
```

Response contains `count` and a `jobs` array with `job_id` / `poll_url` for each account. Alternatively pass `"accounts": [{"email": "...", "password": "..."}]`. Invalid lines are rejected with the line number.

---

## Admin Dashboard

Open **http://localhost:8000/admin** after starting the server. Tabs:

- **Dashboard** — job counts, saved-account count, CliProxyAPI status, sub2api backend status, quick-add (multi-line + sub2api group picker) and service controls.
- **Accounts** — managed account list. The add form saves email / password / 2FA secret and starts a login; the list shows credentials status, sub2api account/group, token expiry, last login status and probe status. Actions: **Probe**, **Login** again with saved credentials, **Copy JSON**, **Export JSON**, **Copy Creds**, **Delete**. The group picker includes active OpenAI **and composite** groups (e.g. 统一分组).
- **Config** — edit the **sub2api Backend** card (Base URL, Admin API key/JWT, Admin Email/Password, Target Group with backend group suggestions, OAuth Redirect URI, browser profile dir, Business/Team workspace and headless toggles) and save it to `data/sub2api_config.json`; saved values take effect immediately and override env defaults after restart. Below it is the CliProxyAPI YAML editor. Blank secret fields keep the saved value; clear checkboxes remove it.
- **Jobs** — live polling table of submitted jobs; failed jobs show the error reason inline (and in the Error modal), successful jobs show their sub2api account id.

---

## Docker

```bash
docker build -t chatgpt2token .
docker run -p 8000:8000 \
  -e SUB2API_BASE="https://your-sub2api.example" \
  -e SUB2API_ADMIN_TOKEN="admin-..." \
  -e SUB2API_GROUP_NAME="your-group" \
  -e SUB2API_HEADLESS=false \
  chatgpt2token
```

The image installs Google Chrome and Xvfb and starts the service through `xvfb-run` so Chrome stays headed for better bot-detection resistance. Set `SUB2API_HEADLESS=true` if you prefer headless Chrome.

**With custom concurrency:**

```bash
docker run -p 8000:8000 \
  -e MAX_CONCURRENT_BROWSERS=5 \
  -e JOB_TTL_SECONDS=3600 \
  ... chatgpt2token
```

**CLI mode inside Docker:**

```bash
docker run --rm \
  -e SUB2API_BASE=... -e SUB2API_ADMIN_TOKEN=... \
  chatgpt2token \
  python3 get_token.py "user@example.com|MyPassword123|SECRET"
```

---

## Architecture

```
Client
  │
  │  POST /token {credentials, save_to_proxy, ...}
  ▼
FastAPI (api.py)
  │   ← returns job_id immediately (HTTP 202)
  │
  │  background task
  ▼
asyncio.Semaphore  ← caps MAX_CONCURRENT_BROWSERS parallel browsers
  │
  ▼
get_chatgpt_token_oauth()  (oauth_core.py)
  │
  ├── sub2api: generate-auth-url → auth_url + session_id
  ├── Patchright + Chrome (fresh temp profile)
  │     ├── email → Continue
  │     ├── password
  │     ├── TOTP (only if prompted; requires totp_secret)
  │     ├── Business/Team workspace (optional)
  │     └── wait for localhost callback → code + state
  ├── sub2api: exchange-code(session_id, code, state) → token info
  ├── sub2api: create account (platform=openai, type=oauth, group_ids=[group])
  └── return access_token + metadata
```

---

## Notes

- **Single worker**: run uvicorn with `--workers 1`. The semaphore lives in-process; multiple workers would each get their own uncoordinated semaphore.
- **Concurrency**: each browser uses ~300–400 MB RAM. Start with `MAX_CONCURRENT_BROWSERS=3` and scale based on available memory. Each job gets its own temporary Chrome profile (created under `SUB2API_PROFILE_DIR` and removed afterwards), so parallel jobs never share cookies or hit Chrome's profile lock.
- **Account duplication**: every successful job creates a new OAuth account in the target sub2api group. Re-running the same email creates another account.
- **Saved account profiles**: credentials and tokens are stored in `SAVED_ACCOUNTS_DIR` with 0600 file permissions; `data/` is gitignored. Summaries never expose secrets; the raw credentials/export endpoints are intended for the local admin UI only.
- **sub2api config persistence**: the Config tab's sub2api settings (including admin token/password) are stored in `SUB2API_CONFIG_PATH` (default `data/sub2api_config.json`, 0600, gitignored); `GET /admin/sub2api/config` only returns booleans for saved secrets.
- **Liveness probe**: uses the saved access token against `https://chatgpt.com/backend-api/me`. `200` → `alive`, `401/403` → `dead`, network/other statuses → `error`; results and latency are saved per account.
- **2FA**: if the account has TOTP enabled, the TOTP secret must be supplied; the flow fails with a clear error if the TOTP prompt appears without one.
- **Cloudflare / CAPTCHA**: headed Chrome (Xvfb on servers) gives the best results. Manual intervention may occasionally be required for CAPTCHA challenges.
- **Legacy flow**: `browser_core.py` still works for direct chatgpt.com login but is not wired into the API/CLI.
