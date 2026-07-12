# AGENTS.md — ChatGPTAuthRetrieval

## Purpose
Automated ChatGPT session-token retrieval. Takes `email|password|2fa_secret`, stealthily logs into chatgpt.com via SeleniumBase UC+CDP Mode, and returns the access token. Exposed as both a CLI tool and a FastAPI REST service.

## Ownership
- All automation logic lives in `browser_core.py`.
- CLI entry point: `get_token.py`.
- REST API: `api.py` (FastAPI, async job-queue pattern).
- Container: `Dockerfile` (Google Chrome + SeleniumBase patched chromedriver).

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

### API Design (`api.py`)
- `POST /token` → returns `job_id` immediately (HTTP 202); login runs in background thread via `loop.run_in_executor()`.
- `GET /job/{job_id}` → poll until `status` is `done` or `failed`.
- `DELETE /job/{job_id}` → cleanup.
- `GET /health` → liveness.
- `MAX_CONCURRENT_BROWSERS` env var (default 3) controls the asyncio semaphore cap.
- `JOB_TTL_SECONDS` env var (default 1800) auto-evicts old jobs.
- `get_chatgpt_token()` is **synchronous** — must be called via `run_in_executor`, never with `await`.

### Token Extraction
Navigate to `https://chatgpt.com/api/auth/session` in the same browser context after successful login; parse `accessToken` from the JSON body.

## Work Guidance
- When updating `browser_core.py`, keep CDP Mode active during all login steps; only `reconnect()` after the chat page is confirmed loaded.
- When adding new selectors, prefer CDP-native calls (`sb.cdp.*`) over WebDriver calls (`sb.find_element`).
- Strategic `sb.sleep()` calls (0.5–2s) between form actions are intentional — they mimic human dwell time.
- If `sb.solve_captcha()` fails, fall through silently (the login may still succeed without it).

## Verification
- CLI: `python3 get_token.py "email|password|totp_secret"` → prints access token.
- API: `uvicorn api:app --port 8000` → `POST /token` with JSON body.
- Docker: `docker build -t chatgpt-auth . && docker run -p 8000:8000 chatgpt-auth`.

## Child DOX Index
No child AGENTS.md files. All scope is owned by this document.
