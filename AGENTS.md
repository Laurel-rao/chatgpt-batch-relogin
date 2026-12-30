# AGENTS.md — ChatGPTAuthRetrieval

## Purpose
Two-service system:
1. **Auth Retrieval API** (`api.py`, port 8000) — Takes `email|password|2fa_secret` or `email----password----2fa_secret` (2FA optional, batch supported), runs the sub2api OpenAI OAuth flow through a stealthy Patchright browser, creates the OpenAI OAuth account in the target sub2api group and returns the access token. Also serves the web admin dashboard and manages the CliProxyAPI configuration.
2. **CliProxyAPI LLM Proxy** (`cli-proxy-api`, port 8317) — Routes LLM requests using auth tokens from `~/.cli-proxy-api/`. Runs as a systemd user service.

## Ownership
- The active OAuth browser automation + sub2api HTTP client live in `oauth_core.py`.
- Managed account profiles (original credentials + login results + probe state) live in `account_store.py`; token liveness probing lives in `account_probe.py`.
- `browser_core.py` is the legacy direct SeleniumBase chatgpt.com login — kept for compatibility, not imported by `api.py` or `get_token.py`.
- CLI entry point: `get_token.py`.
- REST API + Admin API: `api.py` (FastAPI, async job-queue pattern + admin management endpoints).
- Admin Web UI: `admin_ui/` — served at `GET /admin` by `api.py`.
- Tests: `tests/` — pytest, mocked OAuth flow / sub2api client (`.venv/bin/python -m pytest tests -q`).
- Container: `Dockerfile` (Google Chrome + Patchright + Xvfb; CMD uses `xvfb-run`).
- CliProxyAPI binary: `/home/pet/cliproxyapi/cli-proxy-api` (v7.2.67).
- CliProxyAPI config: `/home/pet/cliproxyapi/config.yaml`.
- CliProxyAPI auth files: `~/.cli-proxy-api/auth_N.json`.
- CliProxyAPI systemd service: `/home/pet/.config/systemd/user/cliproxyapi.service`.

## Local Contracts

### Browser Automation Stack
**Primary flow (`oauth_core.py`, Patchright / async Playwright fork):**
- `patchright.async_api.async_playwright` → `p.chromium.launch_persistent_context(user_data_dir=..., channel="chrome", headless=SUB2API_HEADLESS, ...)`.
- Each job gets a **fresh temporary profile** under `SUB2API_PROFILE_DIR` (removed afterwards) so concurrent jobs never share cookies or the Chrome profile lock.
- Human-like helpers: `human_pause()`, `human_move_and_click()`, `human_type()`, `_fill_react_input()`.
- Login selectors live in `EMAIL_SELECTORS`, `PASSWORD_SELECTORS`, `TOTP_SELECTORS`; polling uses `_wait_for_any_visible` / `_first_visible` because SPA navigation races with `count()` checks.
- The OAuth callback (`SUB2API_REDIRECT_URI`, default `http://localhost:1455/auth/callback`) needs no local listener. `_attach_callback_interception` registers a context route that fulfills the callback with `_CALLBACK_HTML` and a `request` listener that records the callback URL in `CallbackWatcher` — never rely on `page.url` alone, because an un-intercepted localhost callback turns into `chrome-error://chromewebdata/` and loses `code`/`state`.
- In containers running as root, `--no-sandbox` / `--disable-dev-shm-usage` are added automatically.

**Legacy stack (`browser_core.py`, SeleniumBase UC+CDP Mode — unused by API/CLI):**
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
- **sub2api OAuth (active)**: `generate-auth-url` → open auth URL → email → password → optional TOTP (only prompted if the account has 2FA; secret required then) → optional Business/Team workspace picker → capture localhost callback → `exchange-code` → create account in target group.
- **Legacy Native OpenAI**: email → "Continue" button (exact-text match, not SSO buttons) → password → optional TOTP.
- **Legacy Google SSO**: detected via `accounts.google.com` in URL after email submit; email identifier (pre-filled check) → `#identifierNext` → visible password field (`:not([aria-hidden="true"])`) → `#passwordNext` → optional TOTP.

### Token Request Formats (`POST /token`)
```json
{ "credentials": "email----pass----totp", "save_to_proxy": true, "sub2api_group": "codex", "select_business": true }
{ "credentials": "email|pass|totp", "save_to_proxy": true }
{ "email": "...", "password": "...", "totp_secret": "...", "save_to_proxy": false }
```
- `----` and `|` delimiters are both accepted; 2FA is optional. `sub2api_group` / `select_business` override env defaults per request.
- `POST /token/batch` accepts multi-line `credentials` or `accounts: [...]` and returns `{count, jobs[]}`.
- `save_to_proxy: true` (API option only — the admin UI no longer sends it) → persists a full `auth_N.json` (access/refresh/id token, `expired`, `account_id`) in `~/.cli-proxy-api/` for CliProxyAPI. A persistence failure must **not** fail the job: the job stays `done` and the error goes to `metadata.cli_proxy_save_error`.

### API Design (`api.py`)
- `POST /token` → returns `job_id` immediately (HTTP 202); the OAuth flow runs as an async background task inside the browser semaphore.
- `POST /token/batch` → enqueues one job per account line/list item (HTTP 202).
- `GET /job/{job_id}` → poll until `status` is `done` or `failed`.
- `DELETE /job/{job_id}` → cleanup.
- `GET /jobs` → list all in-memory jobs.
- `GET /health` → liveness + `sub2api_configured` / `sub2api_base`.
- `GET /admin/sub2api/config` → non-sensitive sub2api config summary.
- `PUT /admin/sub2api/config` (also `PATCH`) → update sub2api base / groups / secrets / browser options at runtime; persists to `SUB2API_CONFIG_PATH` (0600, gitignored). Blank `admin_token` / `admin_password` keep the saved value; `clear_admin_token` / `clear_admin_password` remove it.
- `GET /admin/sub2api/groups` → list sub2api groups + `default_group` / `default_available`; used by the UI group picker.
- `GET /admin/saved-accounts` → managed account summaries (never includes password / TOTP secret / tokens).
- `GET /admin/saved-accounts/{id}/credentials` → original `email/password/totp_secret` + `credentials_line`.
- `GET /admin/saved-accounts/{id}/export` → sub2api-format JSON (`{exported_at, proxies, accounts:[...]}`).
- `POST /admin/saved-accounts/{id}/probe` and `POST /admin/saved-accounts/probe-all` → liveness probe via `https://chatgpt.com/backend-api/me`; persists status/message/latency.
- `DELETE /admin/saved-accounts/{id}` → delete the local profile only.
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
- sub2api env vars: `SUB2API_BASE` (default `http://127.0.0.1:8080`), `SUB2API_ADMIN_TOKEN` (admin API key `admin-...`/`adm_sc_...` → `x-api-key`, or JWT → Bearer), `SUB2API_ADMIN_EMAIL`/`SUB2API_ADMIN_PASSWORD`, `SUB2API_GROUP_NAME` (default `codex`, must exist on the backend; UI offers active OpenAI + composite groups), `SUB2API_REDIRECT_URI`, `SUB2API_SELECT_BUSINESS`, `SUB2API_PROFILE_DIR`, `SUB2API_HEADLESS`.
- `SAVED_ACCOUNTS_DIR` (default `./data/saved_accounts`) stores one 0600 JSON profile per normalized email: original credentials, latest login metadata, probe result. `data/` is gitignored; never commit it.
- `SUB2API_CONFIG_PATH` (default `./data/sub2api_config.json`): UI-saved override of the `SUB2API_*` env vars, loaded at startup and preferred over env. Persist via `_persist_sub2api_config()`; the GET endpoint must never return raw `admin_token` / `admin_password`.
- `get_chatgpt_token_oauth()` / `run_sub2api_oauth()` are **async**; the blocking `requests` calls inside `Sub2APIClient` are offloaded with `asyncio.to_thread`.
- sub2api admin responses use the `{code, message, data}` envelope — always unwrap via `Sub2APIClient._unwrap` / `_request`.
- OAuth API contract (verified against backend): `POST /api/v1/admin/openai/generate-auth-url {redirect_uri}` → `{auth_url, session_id}`; `POST /api/v1/admin/openai/exchange-code {session_id, code, state, redirect_uri}` → token info; then `POST /api/v1/admin/accounts {name, platform:"openai", type:"oauth", credentials, group_ids:[id]}` to store the account.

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
- sub2api backend: configure via env vars (see `.env.example`); the deployed instance's group list may not include the default `codex` — set `SUB2API_GROUP_NAME` accordingly.

### Token Extraction
The OAuth code is captured from the browser callback URL and exchanged by sub2api; the returned `access_token` (plus `refresh_token` / `id_token` / `expires_at` metadata) is used for the job result and CliProxyAPI auth file. The legacy `browser_core.py` path reads `/api/auth/session` instead.

## Work Guidance
- When changing the sub2api client, match the envelope + `session_id` contract above and keep `tests/test_oauth_core.py` passing; `exchange-code` does not create the account — `create_account` must still run.
- For browser automation changes in `oauth_core.py`, keep selectors in the module-level tuples and prefer polling (`_wait_for_any_visible`) over immediate `.count()` finite checks; 2FA must remain optional.
- Keep the localhost callback interception + `CallbackWatcher` intact; `tests/test_browser_callback.py` is the regression test for Chrome's error-page URL loss.
- In the admin UI, jobs must display `job.error` inline and fetch error details by `job_id` (never interpolate raw error text into an `onclick` string).
- Token jobs submitted from the admin UI must not save to CliProxyAPI (`save_to_proxy` is omitted, backend default `false`); only the HTTP API/CLI body may opt into it.
- Account profiles must keep credentials + login info separate from summaries: list endpoints must never expose `password`, `totp_secret`, `access_token` or `refresh_token`; only `/credentials` and `/export` return raw data. The account id is `acct-<sha1(email)[:16]>` (case-insensitive email).
- `upsert_credentials()` runs when a login job is submitted (even if it later fails); `mark_login_success()` / `mark_login_failed()` update the profile. Probe uses `account_probe.probe_access_token()` and stores status `alive` / `dead` / `error` plus message, HTTP status, latency and timestamps.
- Do not share one persistent Chrome profile across concurrent jobs — `run_sub2api_oauth` creates a per-run temp profile.
- When updating `browser_core.py`, keep CDP Mode active during all login steps; only `reconnect()` after the chat page is confirmed loaded.
- When adding new selectors, prefer CDP-native calls (`sb.cdp.*`) over WebDriver calls (`sb.find_element`).
- Strategic `sb.sleep()` calls (0.5–2s) between form actions are intentional — they mimic human dwell time.
- If `sb.solve_captcha()` fails, fall through silently (the login may still succeed without it).
- When editing `api.py` admin endpoints, always use `yaml.safe_load` / `yaml.dump` for the config file — never `json.load` on YAML.
- Do NOT install packages system-wide — use the `web` conda environment.

## Verification
- Unit tests: `.venv/bin/python -m pytest tests -q`.
- CLI: `SUB2API_BASE=... SUB2API_ADMIN_TOKEN=... SUB2API_GROUP_NAME=... .venv/bin/python get_token.py "email|password|totp_secret"` → prints access token.
- Admin API: `.venv/bin/uvicorn api:app --port 8000 --workers 1` → browse `http://localhost:8000/admin`.
- LLM Proxy: `systemctl --user status cliproxyapi` → confirms port 8317 is listening.
- Docker: `docker build -t chatgpt-auth . && docker run -p 8000:8000 chatgpt-auth`.

## Child DOX Index
No child AGENTS.md files. All scope is owned by this document.
