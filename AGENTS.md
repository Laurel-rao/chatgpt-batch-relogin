# AGENTS.md — ChatGPTAuthRetrieval

## Purpose
Two-service system:
1. **Auth Retrieval API** (`api.py`, port 8000) — Takes `email|password|2fa_secret` or `email----password----2fa_secret` (2FA optional, batch supported), runs the sub2api OpenAI OAuth flow through a stealthy Patchright browser, creates the OpenAI OAuth account in the target sub2api group and returns the access token. JSON APIs live under `/api` and require admin authentication except `GET /api/health`, login/session, and the `/admin` HTML/static files. Also serves the login-protected web admin dashboard at `GET /admin` and manages the CliProxyAPI configuration.
2. **CliProxyAPI LLM Proxy** (`cli-proxy-api`, port 8317) — Routes LLM requests using auth tokens from `~/.cli-proxy-api/`. Runs as a systemd user service.

## Ownership
- The active OAuth browser automation + sub2api HTTP client live in `oauth_core.py`.
- Managed account profiles (original credentials + login results + probe state) live in `account_store.py`; token liveness probing lives in `account_probe.py`. Background auto-probe / auto-relogin decisions live in `auto_relogin.py`.
- Admin notifications (webhook / WeCom / email) live in `notify.py`. Config is persisted to `NOTIFY_CONFIG_PATH`.
- `browser_core.py` is the legacy direct SeleniumBase chatgpt.com login — kept for compatibility, not imported by `api.py` or `get_token.py`.
- CLI entry point: `get_token.py`.
- REST API + Admin API: `api.py` (FastAPI, async job-queue pattern + admin management endpoints under `/api`).
- Admin Web UI: `frontend/` (React + TypeScript + Vite + shadcn/ui). `api.py` serves `frontend/dist` at `GET /admin` and `/admin/assets/*`. If the build is missing, it falls back to legacy `admin_ui/` and `/admin/static/*`. The dashboard requires login.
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
- Headless Chrome reports `HeadlessChrome` in `navigator.userAgent`. Headless launches rewrite that token to `Chrome` so the login page sees the same UA as headed Chrome.
- Each job gets a **fresh temporary profile** under `SUB2API_PROFILE_DIR` (removed afterwards) so concurrent jobs never share cookies or the Chrome profile lock. The default is the relative path `data/sub2api_profiles`, resolved from the process working directory on macOS, Linux, and Windows. Empty, legacy, or foreign-OS absolute paths fall back to that default.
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
- **sub2api OAuth (active)**: `generate-auth-url` → open auth URL → email → password → optional TOTP (only prompted if the account has 2FA; secret required then) → optional workspace picker (`Select a workspace` / `/consent`: choose Business/Team when `select_business` is on, otherwise Personal, then click Continue) → capture localhost callback → `exchange-code` → create account in target group. The workspace page is an extra step, not a terminal login failure.
- **Legacy Native OpenAI**: email → "Continue" button (exact-text match, not SSO buttons) → password → optional TOTP.
- **Legacy Google SSO**: detected via `accounts.google.com` in URL after email submit; email identifier (pre-filled check) → `#identifierNext` → visible password field (`:not([aria-hidden="true"])`) → `#passwordNext` → optional TOTP.

### Token Request Formats (`POST /api/token`)
```json
{ "credentials": "email----pass----totp", "save_to_proxy": true, "sub2api_group": "codex", "select_business": true }
{ "credentials": "email|pass|totp", "save_to_proxy": true }
{ "email": "...", "password": "...", "totp_secret": "...", "save_to_proxy": false }
```
- `----` and `|` delimiters are both accepted; 2FA is optional. `sub2api_group` / `select_business` override env defaults per request.
- `POST /api/token/batch` accepts multi-line `credentials` or `accounts: [...]` and returns `{count, jobs[]}`. `poll_url` is `/api/job/{job_id}`. Non-credential lines in `credentials` are skipped; the request fails only when no valid account remains.
- `save_to_proxy: true` (API option only — the admin UI no longer sends it) → persists a full `auth_N.json` (access/refresh/id token, `expired`, `account_id`) in `~/.cli-proxy-api/` for CliProxyAPI. A persistence failure must **not** fail the job: the job stays `done` and the error goes to `metadata.cli_proxy_save_error`.

### Admin Authentication
- Admin UI requires login at `/admin`. Auth endpoints: `POST /api/auth/login`, `POST /api/auth/setup`, `GET /api/auth/session`, `POST /api/auth/logout`.
- Browser clients use the httpOnly SameSite session cookie `c2t_session`; write requests (`POST` / `PUT` / `PATCH` / `DELETE`) must also send `X-CSRF-Token`.
- Scripts authenticate with `Authorization: Bearer $ADMIN_API_TOKEN` or `X-API-Key`. API-token requests skip CSRF.
- Public without auth: `GET /api/health`, `POST /api/auth/login`, `POST /api/auth/setup` (only while uninitialized), `GET /api/auth/session`, and the `/admin` HTML plus `/admin/assets/*` or legacy `/admin/static/*`. Everything else under `/api` requires auth.
- Env: `ADMIN_USERNAME` (default `admin`), `ADMIN_PASSWORD`, `ADMIN_API_TOKEN`, `AUTH_SESSION_TTL_SECONDS` (default `86400`), `AUTH_COOKIE_SECURE` (default `false`), `ADMIN_AUTH_PATH` (default `./data/admin_auth.json`).
- If `ADMIN_PASSWORD` is unset and no password hash is stored, the first visit requires `POST /api/auth/setup`. After setup, an API token is generated and stored in `data/admin_auth.json` (0600, gitignored). Never document real secret values.
- List endpoints never return `ADMIN_PASSWORD` or `ADMIN_API_TOKEN`. `GET /api/auth/session` never returns secrets. Cookie writes need CSRF; API token skips CSRF. `data/admin_auth.json` is gitignored.

### API Design (`api.py`)
UI stays at `GET /admin`, `/admin/assets/*`, and legacy `/admin/static/*`. All JSON APIs are under `/api`. Do not change documentation of external sub2api paths such as `/api/v1/admin/openai/generate-auth-url`.
- `POST /api/auth/login`, `POST /api/auth/setup`, `GET /api/auth/session`, `POST /api/auth/logout` → admin login / first-run setup / session / logout.
- `POST /api/token` → returns `job_id` immediately (HTTP 202); `poll_url` is `/api/job/{job_id}`; the OAuth flow runs as an async background task inside the browser semaphore.
- `POST /api/token/batch` → enqueues one job per account line/list item (HTTP 202).
- `GET /api/job/{job_id}` → poll until `status` is `done` or `failed`.
- `DELETE /api/job/{job_id}` → cleanup.
- `GET /api/jobs` → list login jobs. Jobs persist to `JOBS_PATH` (default `./data/jobs.json`, 0600) so the Jobs tab survives refresh and restart. Pending/running jobs become `failed` after a restart.
- `GET /api/admin/logs` → newest login logs; optional `account_id`, `email`, `job_id`, `limit`. Failure rows may include `page_title`, `page_url`, `page_text`, and `screenshot`.
- `GET /api/admin/logs/{id}/screenshot` → PNG captured when a browser login failed.
- `GET /api/admin/saved-accounts/{id}/logs` → login logs for one saved account.
- `GET /api/health` → liveness + `sub2api_configured` / `sub2api_base` (public).
- `GET /api/admin/sub2api/config` → non-sensitive sub2api config summary.
- `PUT /api/admin/sub2api/config` (also `PATCH`) → update sub2api base / groups / secrets / browser options at runtime; persists to `SUB2API_CONFIG_PATH` (0600, gitignored). Blank `admin_token` / `admin_password` keep the saved value; `clear_admin_token` / `clear_admin_password` remove it.
- `GET /api/admin/notify/config` → non-sensitive notify config. Never returns SMTP password, webhook secret, or raw WeCom webhook URL (`has_secret` / `has_webhook_url` / `has_password` flags).
- `PUT /api/admin/notify/config` (also `PATCH`) → save webhook / WeCom / email channels and event checkboxes; persists to `NOTIFY_CONFIG_PATH` (0600, gitignored). Blank secrets keep the saved value; `clear_secret` / `clear_webhook_url` / `clear_password` remove them.
- `POST /api/admin/notify/test` → 探测发送 through `webhook` / `wecom` / `email` / `all`. Ignores event checkboxes. Returns per-channel `ok` / `error` without leaking secrets.
- `POST /api/admin/sub2api/probe` → probe sub2api reachability and admin authentication. Returns `ok`, `reachable`, `authenticated`, `latency_ms`, `group_count`, and `error`. Never returns secrets.
- `GET /api/admin/sub2api/groups` → list sub2api groups + `default_group` / `default_available`; used by the UI group picker.
- `GET /api/admin/saved-accounts` → managed account summaries (never includes password / TOTP secret / tokens).
- `GET /api/admin/saved-accounts/{id}/credentials` → original `email/password/totp_secret` + `credentials_line`.
- `GET /api/admin/saved-accounts/{id}/export` → sub2api-format JSON (`{exported_at, proxies, accounts:[...]}`). Export includes `credentials.model_mapping`; if the saved profile has none, it is rebuilt from the live sub2api account or `/models`.
- `POST /api/admin/saved-accounts/{id}/write` → write the saved tokens and model mapping into sub2api using the current account write mode. `POST /api/admin/saved-accounts/write-all` writes every saved account that already has a login result. Responses never include tokens.
- `POST /api/admin/saved-accounts/{id}/probe` and `POST /api/admin/saved-accounts/probe-all` → liveness probe via `https://chatgpt.com/backend-api/me`; persists status/message/latency.
- Background auto-probe (default on) picks a random next interval per account between `AUTO_PROBE_MIN_SECONDS` and `AUTO_PROBE_MAX_SECONDS`. A dead token, or a missing token, queues an automatic re-login from saved credentials. Skip auto re-login when the last login error is a banned/deactivated account or an email verification code requirement, retries reach `AUTO_RELOGIN_MAX_RETRIES`, the account has no password, or a login job is already running. Banned/deactivated accounts are also skipped by auto-probe, so they do not keep sending `probe_dead`. A repeated identical dead probe does not notify again. Successful login resets the retry counter. Config tab fields: `auto_probe_enabled`, `auto_probe_min_seconds`, `auto_probe_max_seconds`, `auto_relogin_max_retries`. Tests set `AUTO_PROBE_ENABLED=false`.
- `GET /api/admin/auto-probe` → background auto-probe task status for the Jobs tab. `POST /api/admin/auto-probe/run` runs one cycle now; returns 409 when auto-probe is paused. Auto re-login jobs are tagged `source: auto_relogin`.
- `DELETE /api/admin/saved-accounts/{id}` → delete the local profile only.
- `GET /admin` → serves the built React admin dashboard; login required. Falls back to legacy `admin_ui/` if `frontend/dist` is missing.
- `GET /admin/assets/*` → built frontend assets.
- `GET /admin/static/*` → legacy admin UI static assets.
- `GET /api/admin/accounts` → list auth JSON files with metadata.
- `DELETE /api/admin/accounts/{filename}` → remove an auth file.
- `PATCH /api/admin/accounts/{filename}` → toggle `disabled` field.
- `GET /api/admin/config` → read cliproxyapi config.yaml as JSON.
- `PUT /api/admin/config` → write full config.yaml from JSON body.
- `PATCH /api/admin/config` → update specific fields (host, port, api-keys, auth-dir, codex-instructions-enabled, streaming, request-retry, routing, remote-management, debug, etc.).
- `GET /api/admin/cliproxy/status` → check if cliproxyapi systemd service is running.
- `POST /api/admin/cliproxy/start|restart|stop|enable` → service lifecycle control.
- `MAX_CONCURRENT_BROWSERS` env var (default 3) controls the login concurrency cap. The Config tab can override it at runtime (`max_concurrent`, 1–10) and persist it to `SUB2API_CONFIG_PATH`. Batch jobs run concurrently up to this cap; they must not use FastAPI `BackgroundTasks`, which execute sequentially.
- `LOGIN_LOG_PATH` (default `./data/login_logs.jsonl`) stores sanitized login logs. Browser login failures also save a PNG under `data/login_screenshots/` and record the OpenAI page title, path, and visible text. `GET /api/admin/logs/{id}/screenshot` returns that PNG. List endpoints never return passwords, TOTP secrets, tokens, screenshot bytes, or OAuth query strings.
- `JOB_TTL_SECONDS` env var (default 604800, 7 days) auto-evicts old jobs. `JOBS_PATH` (default `./data/jobs.json`) stores the job list across restarts.
- `CLIPROXY_CONFIG_PATH` env var (default `/home/pet/cliproxyapi/config.yaml`) — path to cliproxyapi config.
- `CLIPROXY_AUTH_DIR` env var (default `~/.cli-proxy-api`) — auth files directory.
- sub2api env vars: `SUB2API_BASE` (default `http://127.0.0.1:8080`), `SUB2API_ADMIN_TOKEN` (admin API key `admin-...`/`adm_sc_...` → `x-api-key`, or JWT → Bearer), `SUB2API_ADMIN_EMAIL`/`SUB2API_ADMIN_PASSWORD`, `SUB2API_GROUP_NAME` (default `codex`, must exist on the backend; UI offers active OpenAI + composite groups), `SUB2API_REDIRECT_URI`, `SUB2API_SELECT_BUSINESS`, `SUB2API_PROFILE_DIR` (default `data/sub2api_profiles`), `SUB2API_HEADLESS`, `SUB2API_ACCOUNT_WRITE_MODE` (`create` / `update` / `replace`, default `update`).
- `SAVED_ACCOUNTS_DIR` (default `./data/saved_accounts`) stores one 0600 JSON profile per normalized email: original credentials, latest login metadata, probe result. `data/` is gitignored; never commit it.
- `SUB2API_CONFIG_PATH` (default `./data/sub2api_config.json`): UI-saved override of the `SUB2API_*` env vars, loaded at startup and preferred over env. Persist via `_persist_sub2api_config()`; the GET endpoint must never return raw `admin_token` / `admin_password`.
- `NOTIFY_CONFIG_PATH` (default `./data/notify_config.json`): UI-saved notification channels and event filters. File is 0600 and gitignored. Events: `login_success` (default off), `login_failed`, `account_banned`, `probe_dead`, `auto_relogin` (defaults on). Notify send is async; a notify failure must never fail a login job or probe. Messages must never include password, TOTP secret, access/refresh/id tokens, or OAuth query strings.
- Admin auth env vars: `ADMIN_USERNAME` (default `admin`), `ADMIN_PASSWORD`, `ADMIN_API_TOKEN`, `AUTH_SESSION_TTL_SECONDS` (default `86400`), `AUTH_COOKIE_SECURE` (default `false`), `ADMIN_AUTH_PATH` (default `./data/admin_auth.json`). Generated hashes/secrets persist to `ADMIN_AUTH_PATH` (0600); `data/` is gitignored; never commit it.
- `get_chatgpt_token_oauth()` / `run_sub2api_oauth()` are **async**; the blocking `requests` calls inside `Sub2APIClient` are offloaded with `asyncio.to_thread`.
- sub2api admin responses use the `{code, message, data}` envelope — always unwrap via `Sub2APIClient._unwrap` / `_request`.
- OAuth API contract (verified against backend): `POST /api/v1/admin/openai/generate-auth-url {redirect_uri}` → `{auth_url, session_id}`; `POST /api/v1/admin/openai/exchange-code {session_id, code, state, redirect_uri}` → token info; then write the account with `account_write_mode`. Default `update` finds the existing account by saved id or email and `PUT /api/v1/admin/accounts/{id}` with refreshed credentials. `create` always `POST /api/v1/admin/accounts`. `replace` creates first, then `DELETE /api/v1/admin/accounts/{id}` for the old match.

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

### Admin Web UI (`frontend/`)
- `frontend/` — official shadcn/ui + React + TypeScript + Vite + Tailwind admin dashboard.
- Build with `cd frontend && pnpm install && pnpm build`. FastAPI serves `frontend/dist/index.html` at `GET /admin` and hashed assets at `/admin/assets/*`.
- If `frontend/dist` is missing, `api.py` falls back to legacy `admin_ui/` (`index.html` + `/admin/static/*`).
- The dashboard requires login; frontend JSON calls go to `/api/*` with the session cookie and `X-CSRF-Token` on writes.
- Tabs: Dashboard (stats + quick-add + service control), Accounts (CRUD), Config (form editor + raw JSON), Jobs (live polling table).
- After frontend source changes, rebuild `frontend/dist` before expecting `/admin` to pick them up.

### Runtime Environment
- Python environment: `~/miniconda3/envs/web`
- Run admin API: `conda run -n web uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1`
- CliProxyAPI: managed by `systemctl --user start/stop/restart/enable cliproxyapi`
- sub2api backend: configure via env vars (see `.env.example`); the deployed instance's group list may not include the default `codex` — set `SUB2API_GROUP_NAME` accordingly.

### Token Extraction
The OAuth code is captured from the browser callback URL and exchanged by sub2api; the returned `access_token` (plus `refresh_token` / `id_token` / `expires_at` metadata) is used for the job result and CliProxyAPI auth file. The legacy `browser_core.py` path reads chatgpt.com `/api/auth/session` instead (unrelated to this service's `GET /api/auth/session`).

## Work Guidance
- When changing the sub2api client, match the envelope + `session_id` contract above and keep `tests/test_oauth_core.py` passing; `exchange-code` does not write the account — `apply_login_result` must still run. Default write mode is `update`.
- For browser automation changes in `oauth_core.py`, keep selectors in the module-level tuples and prefer polling (`_wait_for_any_visible`) over immediate `.count()` finite checks; 2FA must remain optional.
- Keep the localhost callback interception + `CallbackWatcher` intact; `tests/test_browser_callback.py` is the regression test for Chrome's error-page URL loss.
- In the admin UI, jobs must display `job.error` inline and fetch error details by `job_id` (never interpolate raw error text into an `onclick` string).
- Token jobs submitted from the admin UI must not save to CliProxyAPI (`save_to_proxy` is omitted, backend default `false`); only the HTTP API/CLI body may opt into it.
- Account profiles must keep credentials + login info separate from summaries: list endpoints must never expose `password`, `totp_secret`, `access_token` or `refresh_token`; only `/api/admin/saved-accounts/{id}/credentials` and `/api/admin/saved-accounts/{id}/export` return raw data. The account id is `acct-<sha1(email)[:16]>` (case-insensitive email).
- `upsert_credentials()` runs when a login job is submitted (even if it later fails); `mark_login_success()` / `mark_login_failed()` update the profile. Probe uses `account_probe.probe_access_token()` and stores status `alive` / `dead` / `error` plus message, HTTP status, latency and timestamps.
- Auto re-login must not run for banned/deactivated accounts, accounts that require an email verification code, or after `AUTO_RELOGIN_MAX_RETRIES`. Keep `auto_relogin.py` as the decision helper and disable the background loop in tests.
- Notify hooks: login success/fail in `_run_login_job`; `account_banned` via `auto_relogin.is_banned_login_error`; `probe_dead` when probe status is `dead`; `auto_relogin` when `_enqueue_saved_relogin` actually queues a job. Keep `GET /api/admin/notify/config` free of SMTP passwords, webhook secrets, and raw WeCom URLs. Tests isolate `NOTIFY_CONFIG_PATH`.
- Do not share one persistent Chrome profile across concurrent jobs — `run_sub2api_oauth` creates a per-run temp profile.
- When updating `browser_core.py`, keep CDP Mode active during all login steps; only `reconnect()` after the chat page is confirmed loaded.
- When adding new selectors, prefer CDP-native calls (`sb.cdp.*`) over WebDriver calls (`sb.find_element`).
- Strategic `sb.sleep()` calls (0.5–2s) between form actions are intentional — they mimic human dwell time.
- If `sb.solve_captcha()` fails, fall through silently (the login may still succeed without it).
- When editing `api.py` admin endpoints, always use `yaml.safe_load` / `yaml.dump` for the config file — never `json.load` on YAML.
- Keep JSON APIs under `/api`; UI routes stay at `GET /admin`, `/admin/assets/*`, and legacy `/admin/static/*`. `poll_url` must be `/api/job/{job_id}`. Do not rewrite external sub2api paths such as `/api/v1/admin/openai/generate-auth-url`.
- After changing `frontend/` source, run `cd frontend && pnpm build` so `/admin` serves the new bundle.
- Admin UI requires login. Browser writes need `c2t_session` + `X-CSRF-Token`; `Authorization: Bearer` / `X-API-Key` skip CSRF. Public routes: `GET /api/health`, login/session, `/admin` HTML/static. Everything else under `/api` requires auth.
- List endpoints and `GET /api/auth/session` must never return `ADMIN_PASSWORD` or `ADMIN_API_TOKEN`. Fresh installs without a stored password require first-run setup; after setup the API token is persisted to `ADMIN_AUTH_PATH` (0600, gitignored) — never commit or document real secret values.
- Do NOT install packages system-wide — use the `web` conda environment.

## Verification
- Unit tests: `.venv/bin/python -m pytest tests -q`.
- CLI: `SUB2API_BASE=... SUB2API_ADMIN_TOKEN=... SUB2API_GROUP_NAME=... .venv/bin/python get_token.py "email|password|totp_secret"` → prints access token.
- Admin API: `.venv/bin/uvicorn api:app --port 8000 --workers 1` → browse `http://localhost:8000/admin`. Fresh installs show the setup page first; already initialized instances show login. Build the UI first with `cd frontend && pnpm build`. If `ADMIN_API_TOKEN` was generated after setup, copy it from the server log or `data/admin_auth.json` (do not print it in docs). Protected JSON calls use `/api/...` with `-H "X-API-Key: $ADMIN_API_TOKEN"` (or `Authorization: Bearer`). `GET /api/health` is public.
- LLM Proxy: `systemctl --user status cliproxyapi` → confirms port 8317 is listening.
- Docker: `docker build -t chatgpt-auth . && docker run -p 8000:8000 chatgpt-auth`. The image builds `frontend/` in a Node stage and copies `frontend/dist` into the runtime image.

## Child DOX Index
No child AGENTS.md files. All scope is owned by this document.
