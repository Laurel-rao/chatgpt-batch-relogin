# AGENTS.md — ChatGPTAuthRetrieval

## Purpose
Two-service system:
1. **Auth Retrieval API** (`api.py`, port 8000) — Takes `email|password|2fa_secret`, stealthily logs into chatgpt.com via SeleniumBase UC+CDP Mode, returns the access token. Also serves the web admin dashboard and manages the CliProxyAPI configuration.
2. **CliProxyAPI LLM Proxy** (`cli-proxy-api`, port 8317) — Routes LLM requests using auth tokens from `~/.cli-proxy-api/`. Runs as a systemd user service.

## Ownership
- All browser automation logic lives in `browser_core.py`.
- CLI entry point: `get_token.py`.
- REST API + Admin API: `api.py` (FastAPI, async job-queue pattern + admin management endpoints).
- Admin Web UI: `admin_ui/` — served at `GET /admin` by `api.py`.
- Container: `Dockerfile` (Google Chrome + SeleniumBase patched chromedriver).
- CliProxyAPI binary: `/home/pet/cliproxyapi/cli-proxy-api` (v7.2.67).
- CliProxyAPI config: `/home/pet/cliproxyapi/config.yaml`.
- CliProxyAPI auth files: `~/.cli-proxy-api/auth_N.json`.
- CliProxyAPI systemd service: `/home/pet/.config/systemd/user/cliproxyapi.service`.

## Local Contracts

### Browser Automation Stack
- **SeleniumBase** with `SB(uc=True, test=True, incognito=True)` — primary browser driver.
- **UC Mode** (`uc=True`): patches chromedriver to remove `$cdc_*` / `navigator.webdriver` artifacts; launches Chrome before attaching the driver.
- **CDP Mode** (`sb.activate_cdp_mode(url)`): in SB v4.50+, **always pass the initial URL** to this call — calling it without a URL is a no-op that leaves `sb.cdp` as a `SimpleNamespace` stub. This disconnects WebDriver during page loads; all navigation and interaction via Chrome DevTools Protocol — no WebDriver fingerprint.
- **`sb.solve_captcha()`**: built-in Cloudflare Turnstile / reCAPTCHA auto-solver; call after every `goto()` that may hit a bot check.
- **`sb.press_keys()`**: human-speed typing (character-by-character with natural delays).
- **`sb.cdp.select(selector, timeout=N)`**: CDP-native element polling — waits until an element matching the selector is present and returns it. Use this instead of `wait_for_element_present()` (which does not exist on `SbCdp` in v4.50+).
- **`sb.reconnect()` / `sb.disconnect()`**: only reconnect to WebDriver when on a safe, non-bot-checked page; disconnect again immediately after.
- Do **NOT** override the user-agent string — SB docs warn this is a red flag to bots.
- Do **NOT** use headless mode — `SB(uc=True)` auto-starts Xvfb on headless Linux for a headed session.

### Login Flows
- **Native OpenAI**: email → "Continue" button (exact-text match, not SSO buttons) → password → optional TOTP.
- **Google SSO**: detected via `accounts.google.com` in URL after email submit; email identifier (pre-filled check) → `#identifierNext` → visible password field (`:not([aria-hidden="true"])`) → `#passwordNext` → optional TOTP.

### Token Request Formats (`POST /token`)
```json
{ "credentials": "email|pass|totp", "save_to_proxy": true }
{ "email": "...", "password": "...", "totp_secret": "...", "save_to_proxy": false }
```
`save_to_proxy: true` → persists the token as `auth_N.json` in `~/.cli-proxy-api/` for CliProxyAPI.

### API Design (`api.py`)
- `POST /token` → returns `job_id` immediately (HTTP 202); login runs in background thread via `loop.run_in_executor()`.
- `GET /job/{job_id}` → poll until `status` is `done` or `failed`.
- `DELETE /job/{job_id}` → cleanup.
- `GET /jobs` → list all in-memory jobs.
- `GET /health` → liveness.
- `GET /admin` → serves the web admin dashboard (SPA).
- `GET /admin/accounts` → list auth JSON files with metadata.
- `DELETE /admin/accounts/{filename}` → remove an auth file.
- `PATCH /admin/accounts/{filename}` → toggle `disabled` field.
- `GET /admin/config` → read cliproxyapi config.yaml as JSON.
- `PUT /admin/config` → write full config.yaml from JSON body.
- `PATCH /admin/config` → update specific fields (host, port, api-keys, auth-dir, codex-instructions-enabled, streaming, request-retry, routing, remote-management, debug, etc.).
- `GET /admin/cliproxy/status` → check if cliproxyapi systemd service is running.
- `POST /admin/cliproxy/start|restart|stop|enable` → service lifecycle control.
- `MAX_CONCURRENT_BROWSERS` env var (default 3) controls the asyncio semaphore cap.
- `JOB_TTL_SECONDS` env var (default 1800) auto-evicts old jobs.
- `CLIPROXY_CONFIG_PATH` env var (default `/home/pet/cliproxyapi/config.yaml`) — path to cliproxyapi config.
- `CLIPROXY_AUTH_DIR` env var (default `~/.cli-proxy-api`) — auth files directory.
- `get_chatgpt_token()` is **synchronous** — must be called via `run_in_executor`, never with `await`.

### Auth JSON format (`~/.cli-proxy-api/auth_N.json`)
```json
{
  "access_token": "eyJ...",
  "account_id": "...",
  "disabled": false,
  "email": "user@example.com",
  "expired": "2026-07-22T09:00:51.000Z",
  "id_token": "eyJ...",
  "last_refresh": "2026-07-12T09:03:59.000Z",
  "refresh_token": "",
  "type": "codex"
}
```

### CliProxyAPI Config (`/home/pet/cliproxyapi/config.yaml`)
Key managed fields:
- `host`: `"127.0.0.1"` — localhost only; use `""` to expose on all interfaces.
- `port`: `8317`.
- `auth-dir`: `"~/.cli-proxy-api"` — where auth JSON files live.
- `api-keys`: list of keys clients use to query the proxy.
- `codex-instructions-enabled`: `true` — inject official Codex instructions.
- `streaming.keepalive-seconds`: `15`.
- `streaming.bootstrap-retries`: `1`.
- `request-retry`: `3`.
- `routing.strategy`: `"round-robin"`.

### Admin Web UI (`admin_ui/`)
- `admin_ui/index.html` — single-page dashboard with 4 tabs.
- `admin_ui/static/style.css` — premium dark-mode stylesheet.
- `admin_ui/static/app.js` — all frontend logic (tab switching, API calls, live job polling).
- Served at `GET /admin` by FastAPI StaticFiles + route.
- Tabs: Dashboard (stats + quick-add + service control), Accounts (CRUD), Config (form editor + raw YAML), Jobs (live polling table).

### Runtime Environment
- Python environment: `~/miniconda3/envs/web`
- Run admin API: `conda run -n web uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1`
- CliProxyAPI: managed by `systemctl --user start/stop/restart/enable cliproxyapi`

### Token Extraction
Navigate to `https://chatgpt.com/api/auth/session` in the same browser context after successful login; parse `accessToken` from the JSON body.

## Work Guidance
- When updating `browser_core.py`, keep CDP Mode active during all login steps; only `reconnect()` after the chat page is confirmed loaded.
- When adding new selectors, prefer CDP-native calls (`sb.cdp.*`) over WebDriver calls (`sb.find_element`).
- Strategic `sb.sleep()` calls (0.5–2s) between form actions are intentional — they mimic human dwell time.
- If `sb.solve_captcha()` fails, fall through silently (the login may still succeed without it).
- When editing `api.py` admin endpoints, always use `yaml.safe_load` / `yaml.dump` for the config file — never `json.load` on YAML.
- Do NOT install packages system-wide — use the `web` conda environment.

## Verification
- CLI: `python3 get_token.py "email|password|totp_secret"` → prints access token.
- Admin API: `conda run -n web uvicorn api:app --port 8000` → browse `http://localhost:8000/admin`.
- LLM Proxy: `systemctl --user status cliproxyapi` → confirms port 8317 is listening.
- Docker: `docker build -t chatgpt-auth . && docker run -p 8000:8000 chatgpt-auth`.

## Child DOX Index
No child AGENTS.md files. All scope is owned by this document.
