"""
oauth_core.py — Patchright-based sub2api OAuth flow for ChatGPT token retrieval.

Flow:
  1) Ask the sub2api backend for an OpenAI OAuth authorization URL
     (returns ``auth_url`` + ``session_id``).
  2) Open that URL in a stealthy Patchright browser, log in with email/password,
     handle optional TOTP and optional Business/Team workspace selection.
  3) Capture the localhost callback URL (?code=...&state=...).
  4) Exchange code + state + session_id for the OpenAI token info.
  5) Create the OpenAI OAuth account in sub2api bound to the target group.
  6) Return (access_token, metadata).

Runtime dependencies:
    pip install patchright pyotp requests
    patchright install chrome

Notes on the sub2api API (verified against the backend source):
  * Admin API keys (``admin-...`` / ``adm_sc_...``) go in the ``x-api-key`` header;
    admin JWTs go in ``Authorization: Bearer <jwt>``.
  * Responses use the ``{code, message, data}`` envelope.
  * ``/api/v1/admin/openai/generate-auth-url`` accepts ``redirect_uri`` and returns
    ``{auth_url, session_id}``.  Group selection happens when the account is
    created, not when the URL is generated.
  * ``/api/v1/admin/openai/exchange-code`` requires ``session_id``, ``code`` and
    ``state`` and returns the OpenAI token info.
  * Creating the account is a separate step: ``POST /api/v1/admin/accounts``
    with platform=openai, type=oauth, credentials built from the token info and
    ``group_ids`` set to the target group.
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional, Any
from urllib.parse import parse_qs, urlparse

import pyotp
import requests
from patchright.async_api import async_playwright, Page


# ============================================================
# sub2api HTTP client
# ============================================================

class Sub2APIError(RuntimeError):
    """Raised when the sub2api backend rejects a request."""


class Sub2APIClient:
    """Minimal HTTP client for the sub2api admin OAuth endpoints."""

    def __init__(self, base: str, token: str = ""):
        self.base = base.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "ChatGPT2Token/2.0",
            "Accept": "application/json",
        })
        self.set_token(token)

    # ── auth / transport ───────────────────────────────────────────────────

    def set_token(self, token: str) -> None:
        """Use an admin API key in ``x-api-key`` or an admin JWT as Bearer."""
        token = (token or "").strip()
        self.session.headers.pop("Authorization", None)
        self.session.headers.pop("x-api-key", None)
        if not token:
            return
        if token.startswith("admin-") or token.startswith("adm_sc_"):
            self.session.headers["x-api-key"] = token
        else:
            self.session.headers["Authorization"] = f"Bearer {token}"

    @staticmethod
    def _unwrap(payload: Any) -> Any:
        """Peel sub2api's ``{code, message, data}`` envelope."""
        if isinstance(payload, dict) and "code" in payload:
            code = payload.get("code")
            if code not in (0, "0", None):
                message = (
                    payload.get("message")
                    or payload.get("reason")
                    or payload.get("error")
                    or f"sub2api error code {code}"
                )
                raise Sub2APIError(str(message))
            if "data" in payload:
                return payload["data"]
        return payload

    @staticmethod
    def _error_message(payload: Any) -> str:
        if isinstance(payload, dict):
            for key in ("message", "detail", "error", "reason"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
                if isinstance(value, list) and value:
                    return str(value[0])
        if isinstance(payload, str):
            return payload.strip()
        return ""

    def _request(self, method: str, path: str, json_body: Any = None, timeout: float = 20) -> Any:
        url = f"{self.base}{path}"
        try:
            resp = self.session.request(method, url, json=json_body, timeout=timeout)
        except requests.RequestException as exc:
            raise Sub2APIError(f"sub2api request failed ({method} {path}): {exc}") from exc

        try:
            payload = resp.json()
        except ValueError:
            payload = None

        if not resp.ok:
            message = (
                self._error_message(payload)
                or (resp.text or "").strip()[:300]
                or f"HTTP {resp.status_code}"
            )
            raise Sub2APIError(
                f"sub2api {method} {path} failed: HTTP {resp.status_code} {message}"
            )
        if payload is None:
            raise Sub2APIError(f"sub2api {method} {path} returned a non-JSON response")
        return self._unwrap(payload)

    # ── endpoints ──────────────────────────────────────────────────────────

    def login(self, email: str, password: str) -> str:
        """Authenticate with email/password and store the JWT on this client."""
        data = self._request(
            "POST",
            "/api/v1/auth/login",
            {"email": email, "password": password},
            timeout=15,
        )
        token = None
        if isinstance(data, dict):
            token = data.get("access_token") or data.get("token") or data.get("jwt")
        if not token:
            raise Sub2APIError("sub2api login response did not contain a token")
        self.set_token(token)
        return token

    def list_groups(self) -> list[dict]:
        data = self._request("GET", "/api/v1/admin/groups/all", timeout=15)
        if isinstance(data, dict):
            data = (
                data.get("items")
                or data.get("list")
                or data.get("groups")
                or data.get("data")
                or []
            )
        if not isinstance(data, list):
            raise Sub2APIError(f"unexpected groups/all response: {type(data).__name__}")
        return [g for g in data if isinstance(g, dict)]

    def get_group_id(self, name: str) -> int:
        """Resolve a group name to its numeric id."""
        wanted = (name or "").strip()
        groups = self.list_groups()
        for group in groups:
            if str(group.get("name") or "").strip().lower() == wanted.lower():
                gid = group.get("id")
                if gid is None:
                    gid = group.get("group_id")
                if gid is not None:
                    return int(gid)
        available = ", ".join(
            str(g.get("name")) for g in groups if g.get("name")
        )
        raise Sub2APIError(
            f"Group {name!r} not found in sub2api. Available groups: {available or '(none)'}"
        )

    def generate_auth_url(
        self,
        redirect_uri: str,
        proxy_id: Optional[int] = None,
    ) -> dict:
        """Ask sub2api to create an OAuth session and return its auth URL."""
        payload: dict[str, Any] = {}
        if redirect_uri:
            payload["redirect_uri"] = redirect_uri
        if proxy_id is not None:
            payload["proxy_id"] = proxy_id

        data = self._request(
            "POST",
            "/api/v1/admin/openai/generate-auth-url",
            payload,
            timeout=20,
        )
        if not isinstance(data, dict):
            raise Sub2APIError(f"unexpected generate-auth-url response: {data!r}")
        auth_url = (
            data.get("auth_url") or data.get("url") or data.get("authorization_url")
        )
        session_id = data.get("session_id") or data.get("sessionId")
        if not auth_url:
            raise Sub2APIError(f"sub2api did not return an auth_url: {data}")
        if not session_id:
            raise Sub2APIError(f"sub2api did not return a session_id: {data}")
        return {"auth_url": auth_url, "session_id": session_id, "raw": data}

    def exchange_code(
        self,
        session_id: str,
        code: str,
        state: str,
        redirect_uri: Optional[str] = None,
        proxy_id: Optional[int] = None,
    ) -> dict:
        """Exchange the OAuth callback code/state for OpenAI token info."""
        payload: dict[str, Any] = {
            "session_id": session_id,
            "code": code,
            "state": state,
        }
        if redirect_uri:
            payload["redirect_uri"] = redirect_uri
        if proxy_id is not None:
            payload["proxy_id"] = proxy_id

        data = self._request(
            "POST",
            "/api/v1/admin/openai/exchange-code",
            payload,
            timeout=30,
        )
        if not isinstance(data, dict) or not (
            data.get("access_token") or data.get("accessToken")
        ):
            raise Sub2APIError(
                f"sub2api exchange-code returned no access_token (keys: "
                f"{list(data) if isinstance(data, dict) else type(data).__name__})"
            )
        return data

    def create_account(
        self,
        token_info: dict,
        group_id: Optional[int] = None,
        email: Optional[str] = None,
        name: Optional[str] = None,
    ) -> dict:
        """Create the OpenAI OAuth account in sub2api and bind it to a group."""
        if not token_info.get("access_token") and not token_info.get("accessToken"):
            raise Sub2APIError("cannot create an account without an access_token")

        account_name = (
            name
            or token_info.get("email")
            or email
            or "OpenAI OAuth Account"
        ).strip()
        payload: dict[str, Any] = {
            "name": account_name,
            "platform": "openai",
            "type": "oauth",
            "credentials": build_account_credentials(token_info),
        }
        if group_id is not None:
            payload["group_ids"] = [int(group_id)]

        data = self._request("POST", "/api/v1/admin/accounts", payload, timeout=30)
        if not isinstance(data, dict):
            raise Sub2APIError(f"unexpected account creation response: {data!r}")
        return data


def build_account_credentials(token_info: dict) -> dict[str, Any]:
    """Build the credentials object sub2api stores for an OpenAI OAuth account.

    Mirrors the backend's ``OpenAIOAuthService.BuildAccountCredentials`` so the
    account created by this tool is identical to one created through the UI.
    """
    access_token = token_info.get("access_token") or token_info.get("accessToken")
    creds: dict[str, Any] = {"access_token": access_token}

    expires_at = token_info.get("expires_at")
    if isinstance(expires_at, (int, float)) and expires_at > 0:
        # The backend stores expires_at as an RFC3339 timestamp.
        creds["expires_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at)
        )
    elif isinstance(expires_at, str) and expires_at.strip():
        creds["expires_at"] = expires_at.strip()

    for key in (
        "refresh_token",
        "id_token",
        "email",
        "chatgpt_account_id",
        "chatgpt_user_id",
        "organization_id",
        "plan_type",
        "subscription_expires_at",
        "client_id",
    ):
        value = token_info.get(key)
        if isinstance(value, str):
            value = value.strip()
        if value:
            creds[key] = value
    return creds


# ============================================================
# Browser automation helpers
# ============================================================

EMAIL_SELECTORS = (
    'input[name="email"]',
    'input[type="email"]',
    'input[autocomplete="email"]',
    'input[id*="email"]',
)
PASSWORD_SELECTORS = (
    'input[name="password"]',
    'input[type="password"]',
    'input[autocomplete="current-password"]',
)
TOTP_SELECTORS = (
    'input[name="code"]',
    'input[autocomplete="one-time-code"]',
    'input[inputmode="numeric"]',
)


async def human_pause(min_s: float = 0.4, max_s: float = 1.4) -> None:
    await asyncio.sleep(random.uniform(min_s, max_s))


async def human_move_and_click(page: Page, locator, timeout: int = 15000) -> None:
    """Move the mouse to an element like a human and click it."""
    await locator.wait_for(state="visible", timeout=timeout)
    box = await locator.bounding_box()
    if box:
        x = box["x"] + box["width"] / 2 + random.uniform(-6, 6)
        y = box["y"] + box["height"] / 2 + random.uniform(-4, 4)
        await page.mouse.move(x, y, steps=random.randint(8, 16))
        await asyncio.sleep(random.uniform(0.15, 0.4))
        await page.mouse.down()
        await asyncio.sleep(random.uniform(0.06, 0.14))
        await page.mouse.up()
    else:
        await locator.click()


async def human_type(page: Page, locator, text: str) -> None:
    """Type text character-by-character with natural delays."""
    await human_move_and_click(page, locator)
    await locator.fill("")
    for ch in text:
        await locator.press(ch)
        await asyncio.sleep(random.uniform(0.05, 0.13))


async def _fill_react_input(page: Page, locator, value: str) -> None:
    await human_type(page, locator, value)
    try:
        if await locator.input_value() != value:
            await locator.fill(value)
    except Exception:
        await locator.fill(value)


async def _first_visible(page: Page, selectors):
    """Return the first currently visible locator matching any selector."""
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible():
                return loc
        except Exception:
            continue
    return None


async def _wait_for_any_visible(page: Page, selectors, timeout_s: float):
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        loc = await _first_visible(page, selectors)
        if loc is not None:
            return loc
        await asyncio.sleep(0.25)
    return None


async def _click_first_visible(
    page: Page, selectors: list[str], timeout_s: float = 5.0
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        loc = await _first_visible(page, selectors)
        if loc is not None:
            try:
                if not await loc.is_enabled():
                    await asyncio.sleep(0.25)
                    continue
                await human_move_and_click(page, loc, timeout=5000)
                return True
            except Exception:
                pass
        await asyncio.sleep(0.25)
    return False


async def _submit_email(page: Page, email: str, timeout_s: float = 30) -> None:
    loc = await _wait_for_any_visible(page, EMAIL_SELECTORS, timeout_s)
    if loc is None:
        raise RuntimeError(
            f"No email input found on the login page (url={page.url})"
        )
    await _fill_react_input(page, loc, email)
    await human_pause(0.6, 1.2)
    if not await _click_first_visible(
        page,
        [
            'button[type="submit"]',
            'button:has-text("Continue")',
            'button:has-text("继续")',
        ],
    ):
        raise RuntimeError("No email submit button found")


async def _submit_password(page: Page, password: str) -> None:
    loc = await _first_visible(page, PASSWORD_SELECTORS)
    if loc is None:
        raise RuntimeError(f"No password input found on the login page (url={page.url})")
    await _fill_react_input(page, loc, password)
    await human_pause(0.5, 1.0)
    if not await _click_first_visible(
        page,
        [
            'button[type="submit"]',
            'button:has-text("Continue")',
            'button:has-text("Log in")',
        ],
    ):
        raise RuntimeError("No password submit button found")


async def _submit_totp(page: Page, locator, code: str) -> None:
    await _fill_react_input(page, locator, code)
    await human_pause(0.8, 1.5)
    await _click_first_visible(
        page,
        [
            'button[type="submit"]',
            'button:has-text("Verify")',
            'button:has-text("Continue")',
        ],
        timeout_s=2.0,
    )


async def _select_business_workspace(page: Page) -> bool:
    """Click a Business/Team workspace entry if the selection page is visible.

    Returns True when an entry was clicked.
    """
    keywords = ("business", "team", "enterprise", "企业", "团队")
    try:
        candidates = page.locator('button, [role="button"], a[href*="workspace"]')
        count = await candidates.count()
    except Exception:
        return False

    for i in range(count):
        item = candidates.nth(i)
        try:
            if not await item.is_visible():
                continue
            text = (await item.inner_text()).strip().lower()
            if not text or len(text) > 80:
                continue
            if any(k in text for k in keywords):
                await human_move_and_click(page, item)
                print("[*] Selected Business/Team workspace")
                return True
        except Exception:
            continue
    return False


async def _wait_cloudflare_if_any(page: Page, max_wait: int = 20) -> None:
    for _ in range(max_wait):
        body = ""
        try:
            body = (await page.locator("body").inner_text(timeout=800)).lower()
        except Exception:
            pass
        if any(k in body for k in ("just a moment", "checking your browser")):
            await asyncio.sleep(1.5)
        else:
            return


# ============================================================
# OAuth callback helpers
# ============================================================

def callback_base(redirect_uri: str) -> str:
    return redirect_uri.split("?")[0].rstrip("/")


_CALLBACK_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Login complete</title>"
    "</head><body style='font-family:sans-serif;padding:40px'>"
    "<h1>Login complete</h1><p>You can close this tab and return to the app.</p>"
    "</body></html>"
)


class CallbackWatcher:
    """Capture the OAuth callback URL from network requests.

    Chrome shows ``chrome-error://chromewebdata/`` when nothing listens on the
    localhost callback port, which hides the ``code``/``state`` query string.
    The request event fires before that failure, and the context route fulfills
    the callback locally so the page stays on the callback URL.
    """

    def __init__(self, redirect_uri: str):
        self.base = callback_base(redirect_uri)
        self.pattern = re.compile(r"^" + re.escape(self.base) + r"(?:\?.*)?$")
        self.url: Optional[str] = None

    def matches(self, url: str) -> bool:
        return bool(self.pattern.match(url)) and ("code=" in url or "error=" in url)

    def capture(self, url: str) -> None:
        if self.url is None and self.matches(url):
            self.url = url


def _get_callback_url(
    context, redirect_uri: str, watcher: Optional[CallbackWatcher] = None
) -> Optional[str]:
    if watcher is not None and watcher.url:
        return watcher.url
    base = callback_base(redirect_uri)
    for p in context.pages:
        try:
            url = p.url
        except Exception:
            continue
        if url.startswith(base) and ("code=" in url or "error=" in url):
            return url
    return None


async def _attach_callback_interception(context, redirect_uri: str) -> CallbackWatcher:
    """Intercept the localhost callback so Chrome doesn't turn it into an error page."""
    watcher = CallbackWatcher(redirect_uri)

    async def _fulfill_callback(route) -> None:
        watcher.capture(route.request.url)
        try:
            await route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body=_CALLBACK_HTML,
            )
        except Exception:
            pass

    await context.route(watcher.pattern, _fulfill_callback)
    context.on("request", lambda request: watcher.capture(request.url))
    return watcher


def parse_callback(url: str) -> dict:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    return {
        "code": (qs.get("code") or [None])[0],
        "state": (qs.get("state") or [None])[0],
        "error": (qs.get("error") or [None])[0],
    }


async def _wait_for_password_or_callback(
    page: Page,
    redirect_uri: str,
    timeout_s: float = 60,
    watcher: Optional[CallbackWatcher] = None,
) -> Optional[str]:
    """Wait until the password field shows up, or the callback is already reached.

    Returns the callback URL if the flow completed without a password step,
    otherwise None once the password field is visible.
    """
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        callback = _get_callback_url(page.context, redirect_uri, watcher)
        if callback:
            return callback
        if await _first_visible(page, PASSWORD_SELECTORS) is not None:
            return None
        await asyncio.sleep(0.3)
    raise RuntimeError(
        f"Password field did not appear after submitting the email (url={page.url})"
    )


async def _complete_login_and_wait_callback(
    page: Page,
    redirect_uri: str,
    totp_secret: Optional[str],
    totp_override: Optional[str],
    select_business: bool,
    timeout_s: float = 150,
    watcher: Optional[CallbackWatcher] = None,
) -> str:
    """Handle TOTP / workspace selection while waiting for the OAuth callback."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    totp_submitted = 0
    workspace_selected = False

    while asyncio.get_running_loop().time() < deadline:
        callback = _get_callback_url(page.context, redirect_uri, watcher)
        if callback:
            return callback

        totp_loc = await _first_visible(page, TOTP_SELECTORS)
        if totp_loc is not None:
            if totp_submitted >= 2:
                raise RuntimeError(
                    "TOTP verification failed — still on the verification page "
                    "after two attempts"
                )
            if not totp_secret and not totp_override:
                raise RuntimeError(
                    "Two-factor authentication is required for this account but "
                    "no TOTP secret was provided"
                )
            if totp_override and totp_submitted == 0:
                code = totp_override
            else:
                code = pyotp.TOTP(totp_secret).now()
            print(f"[*] Submitting TOTP: {code[:2]}****")
            await _submit_totp(page, totp_loc, code)
            totp_submitted += 1

            # Give the page time to leave the TOTP step before deciding the code
            # was rejected — avoids double-submitting within the same second.
            leave_deadline = asyncio.get_running_loop().time() + 20
            while asyncio.get_running_loop().time() < leave_deadline:
                cb = _get_callback_url(page.context, redirect_uri, watcher)
                if cb:
                    return cb
                if await _first_visible(page, TOTP_SELECTORS) is None:
                    break
                await asyncio.sleep(0.4)
            await human_pause(1.2, 2.2)
            await _wait_cloudflare_if_any(page)
            continue

        if select_business and not workspace_selected:
            if await _select_business_workspace(page):
                workspace_selected = True
                await human_pause(0.8, 1.5)
                continue

        await asyncio.sleep(0.6)

    raise RuntimeError(
        f"Timed out waiting for the OAuth callback. Current URL: {page.url}\n"
        "If the browser reached localhost with a different path, adjust "
        "SUB2API_REDIRECT_URI."
    )


# ============================================================
# Main OAuth flow
# ============================================================

async def run_sub2api_oauth(
    client: Sub2APIClient,
    group_id: int,
    email: str,
    password: str,
    totp_secret: Optional[str] = None,
    totp_override: Optional[str] = None,
    select_business: bool = True,
    redirect_uri: str = "http://localhost:1455/auth/callback",
    profile_dir: Optional[str] = None,
    headless: bool = False,
) -> tuple[str, dict]:
    """
    Run the full sub2api OAuth flow and return (access_token, metadata).

    ``profile_dir`` is a base directory; every run gets its own fresh temporary
    browser profile inside it so concurrent jobs never share cookies or the
    Chrome profile lock.
    """
    # Step 1: generate authorization URL (auth_url + session_id)
    print("[*] Requesting OpenAI OAuth URL from sub2api...")
    gen = await asyncio.to_thread(client.generate_auth_url, redirect_uri)
    auth_url = gen["auth_url"]
    session_id = gen["session_id"]
    print(f"[*] auth_url: {auth_url[:80]}...")

    auth_qs = parse_qs(urlparse(auth_url).query)
    expected_state = (auth_qs.get("state") or [None])[0]
    if expected_state:
        print(f"[*] expected state: {expected_state}")

    profile_root = Path(profile_dir or str(Path.home() / ".sub2api_profiles"))
    profile_root.mkdir(parents=True, exist_ok=True)
    user_data_dir = tempfile.mkdtemp(prefix="run-", dir=str(profile_root))

    browser_args = [
        "--disable-blink-features=AutomationControlled",
        "--window-position=-32000,-32000",
    ]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        # Running as root inside a container: Chrome needs --no-sandbox.
        browser_args += ["--no-sandbox", "--disable-dev-shm-usage"]

    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                channel="chrome",
                headless=headless,
                no_viewport=True,
                locale="en-US",
                timezone_id="America/New_York",
                args=browser_args,
            )
            page = context.pages[0] if context.pages else await context.new_page()

            try:
                watcher = await _attach_callback_interception(context, redirect_uri)

                print("[*] Opening authorization URL in browser...")
                await page.goto(auth_url, wait_until="domcontentloaded", timeout=60000)
                await _wait_cloudflare_if_any(page)
                await human_pause(1.0, 2.0)

                callback_url = _get_callback_url(context, redirect_uri, watcher)
                if not callback_url:
                    # Email step
                    print("[*] Submitting email...")
                    await _submit_email(page, email)
                    await human_pause(0.8, 1.6)

                    callback_url = await _wait_for_password_or_callback(
                        page, redirect_uri, watcher=watcher
                    )
                    if not callback_url:
                        # Password step
                        print("[*] Submitting password...")
                        await _submit_password(page, password)
                        await human_pause(1.0, 2.0)

                        # TOTP (optional) + workspace selection + callback wait
                        callback_url = await _complete_login_and_wait_callback(
                            page=page,
                            redirect_uri=redirect_uri,
                            totp_secret=totp_secret,
                            totp_override=totp_override,
                            select_business=select_business,
                            watcher=watcher,
                        )

                print(f"[*] Callback captured: {callback_url[:120]}...")

                params = parse_callback(callback_url)
                if params["error"]:
                    raise RuntimeError(f"OAuth callback returned error: {params['error']}")
                if not params["code"]:
                    raise RuntimeError(f"OAuth callback missing code: {callback_url}")
                if expected_state and params["state"] != expected_state:
                    raise RuntimeError(
                        f"OAuth state mismatch. expected={expected_state}, "
                        f"got={params['state']}"
                    )

                # Step 3: exchange code for token info
                print("[*] Submitting code/state to sub2api...")
                token_info = await asyncio.to_thread(
                    client.exchange_code,
                    session_id,
                    params["code"],
                    params["state"] or "",
                    redirect_uri,
                )

                # Step 4: create the account in sub2api bound to the group
                print("[*] Creating OpenAI OAuth account in sub2api...")
                account = await asyncio.to_thread(
                    client.create_account,
                    token_info,
                    group_id,
                    email,
                )
                print(
                    f"[*] sub2api account created: id={account.get('id')} "
                    f"name={account.get('name')!r}"
                )

                access_token = (
                    token_info.get("access_token") or token_info.get("accessToken")
                )
                metadata = dict(token_info)
                metadata.update({
                    "email": token_info.get("email") or email,
                    "sub2api_account_id": account.get("id"),
                    "sub2api_account_name": account.get("name"),
                    "sub2api_group_id": group_id,
                    "sub2api_account_concurrency": account.get("concurrency"),
                    "sub2api_account_priority": account.get("priority"),
                    "sub2api_account_expires_at": account.get("expires_at"),
                    "sub2api_account_auto_pause_on_expired": account.get(
                        "auto_pause_on_expired"
                    ),
                    "sub2api_account_extra": account.get("extra"),
                })
                return access_token, metadata

            finally:
                await context.close()
    finally:
        shutil.rmtree(user_data_dir, ignore_errors=True)


async def get_chatgpt_token_oauth(
    email: str,
    password: str,
    totp_secret: Optional[str] = None,
    *,
    sub2api_base: str,
    sub2api_admin_token: str = "",
    sub2api_admin_email: str = "",
    sub2api_admin_password: str = "",
    sub2api_group_name: str = "codex",
    sub2api_redirect_uri: str = "http://localhost:1455/auth/callback",
    select_business: bool = True,
    profile_dir: Optional[str] = None,
    headless: bool = False,
) -> tuple[str, dict]:
    """
    Convenience wrapper that creates the Sub2APIClient, resolves the group,
    runs the OAuth flow and returns (access_token, metadata).
    """
    if not sub2api_admin_token and not (sub2api_admin_email and sub2api_admin_password):
        raise ValueError(
            "sub2api credentials required: provide admin token or admin email+password"
        )

    client = Sub2APIClient(sub2api_base, sub2api_admin_token)
    if not sub2api_admin_token:
        await asyncio.to_thread(
            client.login, sub2api_admin_email, sub2api_admin_password
        )

    group_id = await asyncio.to_thread(client.get_group_id, sub2api_group_name)

    access_token, metadata = await run_sub2api_oauth(
        client=client,
        group_id=group_id,
        email=email,
        password=password,
        totp_secret=totp_secret,
        totp_override=None,
        select_business=select_business,
        redirect_uri=sub2api_redirect_uri,
        profile_dir=profile_dir,
        headless=headless,
    )
    if isinstance(metadata, dict):
        metadata.setdefault("sub2api_group_name", sub2api_group_name)
    return access_token, metadata
