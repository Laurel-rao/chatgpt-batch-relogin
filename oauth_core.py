"""
oauth_core.py — Patchright-based sub2api OAuth flow for ChatGPT token retrieval.

Flow:
  1) Ask the sub2api backend for an OpenAI OAuth authorization URL
     (returns ``auth_url`` + ``session_id``).
  2) Open that URL in a stealthy Patchright browser, log in with email/password,
     handle optional TOTP and optional Business/Team workspace selection.
  3) Capture the localhost callback URL (?code=...&state=...).
  4) Exchange code + state + session_id for the OpenAI token info.
  5) Write the OpenAI OAuth result into sub2api: update the existing account,
     create a new one, or create a new one and delete the old match.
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
  * Existing accounts can be listed with ``GET /api/v1/admin/accounts``,
    updated with ``PUT /api/v1/admin/accounts/{id}``, and removed with
    ``DELETE /api/v1/admin/accounts/{id}``.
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
from contextvars import ContextVar
from typing import Callable, Optional, Any
from urllib.parse import parse_qs, urlparse, urlunparse

from login_log import sanitize_log_message

# Matches the sub2api admin form the operator uses for OpenAI OAuth accounts.
DEFAULT_ACCOUNT_CONCURRENCY = 10
DEFAULT_ACCOUNT_PRIORITY = 1
DEFAULT_ACCOUNT_RATE_MULTIPLIER = 1
DEFAULT_ACCOUNT_LOAD_FACTOR = 10
DEFAULT_PROFILE_DIR = str(Path("data") / "sub2api_profiles")
ACCOUNT_WRITE_MODES = ("create", "update", "replace")
DEFAULT_ACCOUNT_WRITE_MODE = "update"
_LEGACY_PROFILE_DIR_NAMES = {".sub2api_profiles", ".tmp_sub2api_profiles"}
_LEGACY_PROFILE_DIR_VALUES = {
    "~/.sub2api_profiles",
    "/tmp/sub2api_profiles",
    ".tmp_sub2api_profiles",
}

import pyotp
import requests
from patchright.async_api import async_playwright, Page

LoginLogFn = Callable[..., None]
_login_log_cb: ContextVar[Optional[LoginLogFn]] = ContextVar(
    "login_log_cb", default=None
)


def _profile_dir_text(raw: Optional[str]) -> str:
    return (raw or "").strip()


def is_legacy_profile_dir(raw: Optional[str]) -> bool:
    """True for empty values and old machine-specific Chrome profile defaults."""
    text = _profile_dir_text(raw).replace("\\", "/").rstrip("/")
    if not text:
        return True
    if text in _LEGACY_PROFILE_DIR_VALUES:
        return True
    return Path(text).name in _LEGACY_PROFILE_DIR_NAMES


def foreign_absolute_profile_dir(raw: Optional[str]) -> bool:
    """True when the saved path belongs to another OS family."""
    text = _profile_dir_text(raw)
    if not text:
        return False
    if os.name == "nt":
        return text.startswith("/") or text.startswith("~")
    return len(text) >= 2 and text[1] == ":"


def normalize_profile_dir_setting(raw: Optional[str]) -> str:
    """Keep a portable setting string; fall back when the saved path cannot travel."""
    text = _profile_dir_text(raw)
    if not text or is_legacy_profile_dir(text) or foreign_absolute_profile_dir(text):
        return DEFAULT_PROFILE_DIR
    return text


def normalize_account_write_mode(value: Any) -> str:
    """Return create / update / replace. Unknown values fall back to update."""
    text = str(value or "").strip().lower().replace("-", "_")
    aliases = {
        "create": "create",
        "new": "create",
        "1": "create",
        "update": "update",
        "2": "update",
        "replace": "replace",
        "recreate": "replace",
        "create_and_delete": "replace",
        "3": "replace",
    }
    return aliases.get(text, DEFAULT_ACCOUNT_WRITE_MODE)


def resolve_profile_dir(
    raw: Optional[str] = None, *, base: Optional[Path] = None
) -> Path:
    """Resolve the Chrome profile root for the current machine and create it."""
    setting = normalize_profile_dir_setting(raw)
    root = base or Path.cwd()
    path = Path(setting).expanduser()
    if not path.is_absolute():
        path = root / path
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        fallback = root / DEFAULT_PROFILE_DIR
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def emit_login_log(
    step: str,
    message: str,
    level: str = "info",
    *,
    console: Optional[str] = None,
    extra: Optional[dict] = None,
) -> None:
    """Print the existing console line and forward a sanitized copy to the UI log."""
    print(console if console is not None else f"[*] {message}")
    callback = _login_log_cb.get()
    if callback is None:
        return
    try:
        if extra:
            callback(step, sanitize_log_message(message), level, extra)
        else:
            callback(step, sanitize_log_message(message), level)
    except TypeError:
        try:
            callback(step, sanitize_log_message(message), level)
        except Exception:
            pass
    except Exception:
        pass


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
            "User-Agent": "sub2api-oauth/2.0",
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

    def _request(
        self,
        method: str,
        path: str,
        json_body: Any = None,
        timeout: float = 20,
        params: Optional[dict] = None,
        allow_404: bool = False,
    ) -> Any:
        url = f"{self.base}{path}"
        try:
            resp = self.session.request(
                method, url, json=json_body, timeout=timeout, params=params
            )
        except requests.RequestException as exc:
            raise Sub2APIError(f"sub2api request failed ({method} {path}): {exc}") from exc

        if allow_404 and resp.status_code == 404:
            return None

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

    def list_account_models(self, account_id: int) -> list:
        """Return the model catalog from ``GET /api/v1/admin/accounts/{id}/models``."""
        data = self._request(
            "GET",
            f"/api/v1/admin/accounts/{int(account_id)}/models",
            timeout=60,
        )
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            models = data.get("models") or data.get("data") or []
            return models if isinstance(models, list) else []
        return []

    def update_account(self, account_id: int, payload: dict) -> dict:
        """Update an account. Credential updates are merged by sub2api."""
        data = self._request(
            "PUT",
            f"/api/v1/admin/accounts/{int(account_id)}",
            payload,
            timeout=30,
        )
        if not isinstance(data, dict):
            raise Sub2APIError(f"unexpected account update response: {data!r}")
        return data

    def get_account(self, account_id: int) -> Optional[dict]:
        """Return one account, or None when sub2api reports 404."""
        data = self._request(
            "GET",
            f"/api/v1/admin/accounts/{int(account_id)}",
            timeout=20,
            allow_404=True,
        )
        return data if isinstance(data, dict) else None

    def delete_account(self, account_id: int) -> None:
        """Delete one sub2api account."""
        self._request(
            "DELETE",
            f"/api/v1/admin/accounts/{int(account_id)}",
            timeout=20,
        )

    def list_accounts(
        self,
        *,
        search: str = "",
        group_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[dict], int]:
        """Return one page of OpenAI OAuth accounts and the total page count."""
        params: dict[str, Any] = {
            "page": int(page),
            "page_size": int(page_size),
            "platform": "openai",
            "type": "oauth",
        }
        if search:
            params["search"] = search
        if group_id is not None:
            params["group"] = int(group_id)
        data = self._request(
            "GET",
            "/api/v1/admin/accounts",
            timeout=30,
            params=params,
        )
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)], 1
        if not isinstance(data, dict):
            raise Sub2APIError(f"unexpected accounts list response: {data!r}")
        items = data.get("items") or data.get("list") or data.get("accounts") or []
        if not isinstance(items, list):
            items = []
        try:
            pages = int(data.get("pages") or 1)
        except (TypeError, ValueError):
            pages = 1
        return [item for item in items if isinstance(item, dict)], max(1, pages)

    @staticmethod
    def _account_email(account: dict) -> str:
        credentials = account.get("credentials")
        if isinstance(credentials, dict):
            email = str(credentials.get("email") or "").strip().lower()
            if email:
                return email
        return str(account.get("name") or "").strip().lower()

    @staticmethod
    def _account_in_group(account: dict, group_id: Optional[int]) -> bool:
        if group_id is None:
            return True
        group_ids = account.get("group_ids")
        if isinstance(group_ids, list) and group_ids:
            parsed_ids = set()
            for item in group_ids:
                try:
                    parsed_ids.add(int(item))
                except (TypeError, ValueError):
                    continue
            return int(group_id) in parsed_ids
        groups = account.get("groups")
        if isinstance(groups, list):
            for group in groups:
                if isinstance(group, dict) and group.get("id") is not None:
                    if int(group["id"]) == int(group_id):
                        return True
                elif group == group_id or str(group) == str(group_id):
                    return True
        return not group_ids and not groups

    def find_accounts_for_email(
        self,
        email: str,
        *,
        group_id: Optional[int] = None,
        preferred_id: Optional[int] = None,
    ) -> list[dict]:
        """Find existing OpenAI OAuth accounts for this email in the target group."""
        wanted = (email or "").strip().lower()
        matches: list[dict] = []
        seen: set[int] = set()

        if preferred_id is not None:
            try:
                preferred = self.get_account(int(preferred_id))
            except Sub2APIError:
                preferred = None
            if (
                isinstance(preferred, dict)
                and preferred.get("id") is not None
                and str(preferred.get("platform") or "openai") == "openai"
            ):
                matches.append(preferred)
                seen.add(int(preferred["id"]))

        if not wanted:
            return matches

        page = 1
        while True:
            items, pages = self.list_accounts(
                search=wanted, group_id=group_id, page=page, page_size=100
            )
            for item in items:
                account_id = item.get("id")
                if account_id is None:
                    continue
                numeric_id = int(account_id)
                if numeric_id in seen:
                    continue
                if self._account_email(item) != wanted:
                    continue
                if not self._account_in_group(item, group_id):
                    continue
                matches.append(item)
                seen.add(numeric_id)
            if page >= pages:
                break
            page += 1
        return matches

    def account_model_mapping(self, account: Optional[dict]) -> dict[str, str]:
        """Return a normalized ``credentials.model_mapping`` from an account payload."""
        if not isinstance(account, dict):
            return {}
        credentials = account.get("credentials")
        mapping = credentials.get("model_mapping") if isinstance(credentials, dict) else None
        return normalize_model_mapping(mapping)

    def resolve_model_mapping(
        self,
        *,
        account_id: Optional[int] = None,
        email: str = "",
        group_id: Optional[int] = None,
    ) -> dict[str, str]:
        """Find an identity model mapping from a live sub2api account or its /models catalog."""
        candidates: list[dict] = []
        seen: set[int] = set()

        def _add(account: Optional[dict]) -> None:
            if not isinstance(account, dict) or account.get("id") is None:
                return
            numeric_id = int(account["id"])
            if numeric_id in seen:
                return
            seen.add(numeric_id)
            candidates.append(account)

        if account_id is not None:
            try:
                _add(self.get_account(int(account_id)))
            except (Sub2APIError, TypeError, ValueError):
                pass
        if (email or "").strip():
            try:
                for account in self.find_accounts_for_email(
                    email,
                    group_id=group_id,
                    preferred_id=account_id,
                ):
                    _add(account)
            except Sub2APIError:
                pass

        for account in candidates:
            mapping = self.account_model_mapping(account)
            if mapping:
                return mapping
            try:
                mapping = identity_model_mapping(self.list_account_models(int(account["id"])))
            except (Sub2APIError, TypeError, ValueError, KeyError):
                mapping = {}
            if mapping:
                return mapping
        return {}

    def refresh_account_credentials(self, account_id: int, token_info: dict) -> dict:
        """Write new OAuth tokens onto an existing account and refresh model_mapping."""
        credentials = build_account_credentials(token_info)
        try:
            mapping = identity_model_mapping(self.list_account_models(int(account_id)))
        except Sub2APIError:
            mapping = {}
        if mapping:
            credentials = {**credentials, "model_mapping": mapping}
        updated = self.update_account(int(account_id), {"credentials": credentials})
        updated["credentials"] = {
            **(updated.get("credentials") if isinstance(updated.get("credentials"), dict) else {}),
            **credentials,
        }
        return updated

    def apply_login_result(
        self,
        token_info: dict,
        *,
        email: str,
        group_id: Optional[int] = None,
        mode: str = DEFAULT_ACCOUNT_WRITE_MODE,
        preferred_account_id: Optional[int] = None,
        concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY,
        priority: int = DEFAULT_ACCOUNT_PRIORITY,
    ) -> dict:
        """Create, update, or replace the sub2api account after a successful login."""
        write_mode = normalize_account_write_mode(mode)
        existing: list[dict] = []
        if write_mode in ("update", "replace"):
            existing = self.find_accounts_for_email(
                email,
                group_id=group_id,
                preferred_id=preferred_account_id,
            )

        if write_mode == "update" and existing:
            account = self.refresh_account_credentials(int(existing[0]["id"]), token_info)
            account["_write_mode"] = "update"
            account["_replaced_account_ids"] = []
            return account

        account = self.create_account(
            token_info,
            group_id=group_id,
            email=email,
            concurrency=concurrency,
            priority=priority,
        )
        replaced: list[int] = []
        if write_mode == "replace":
            new_id = account.get("id")
            for old in existing:
                old_id = old.get("id")
                if old_id is None:
                    continue
                if new_id is not None and int(old_id) == int(new_id):
                    continue
                self.delete_account(int(old_id))
                replaced.append(int(old_id))
        account["_write_mode"] = "replace" if write_mode == "replace" else "create"
        account["_replaced_account_ids"] = replaced
        return account

    def create_account(
        self,
        token_info: dict,
        group_id: Optional[int] = None,
        email: Optional[str] = None,
        name: Optional[str] = None,
        concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY,
        priority: int = DEFAULT_ACCOUNT_PRIORITY,
    ) -> dict:
        """Create the OpenAI OAuth account in sub2api and bind it to a group.

        ``concurrency`` and ``priority`` come from the Config tab. After
        creation the account model catalog is read and written back as an
        identity ``model_mapping``.
        """
        if not token_info.get("access_token") and not token_info.get("accessToken"):
            raise Sub2APIError("cannot create an account without an access_token")

        account_name = (
            name
            or token_info.get("email")
            or email
            or "OpenAI OAuth Account"
        ).strip()
        credentials = build_account_credentials(token_info)
        payload: dict[str, Any] = {
            "name": account_name,
            "platform": "openai",
            "type": "oauth",
            "credentials": credentials,
            "concurrency": int(concurrency),
            "priority": int(priority),
            "rate_multiplier": DEFAULT_ACCOUNT_RATE_MULTIPLIER,
            "load_factor": DEFAULT_ACCOUNT_LOAD_FACTOR,
            "auto_pause_on_expired": True,
        }
        if group_id is not None:
            payload["group_ids"] = [int(group_id)]

        data = self._request("POST", "/api/v1/admin/accounts", payload, timeout=30)
        if not isinstance(data, dict):
            raise Sub2APIError(f"unexpected account creation response: {data!r}")

        account_id = data.get("id")
        if account_id is None:
            return data
        try:
            mapping = identity_model_mapping(self.list_account_models(int(account_id)))
        except Sub2APIError:
            return data
        if not mapping:
            return data
        credentials = {**credentials, "model_mapping": mapping}
        updated = self.update_account(
            int(account_id),
            {
                "credentials": credentials,
                "concurrency": int(concurrency),
                "priority": int(priority),
                "rate_multiplier": DEFAULT_ACCOUNT_RATE_MULTIPLIER,
                "load_factor": DEFAULT_ACCOUNT_LOAD_FACTOR,
            },
        )
        updated["credentials"] = {
            **(updated.get("credentials") if isinstance(updated.get("credentials"), dict) else {}),
            **credentials,
        }
        return updated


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

    mapping = normalize_model_mapping(token_info.get("model_mapping"))
    if mapping:
        creds["model_mapping"] = mapping
    return creds


def normalize_model_mapping(mapping: Any) -> dict[str, str]:
    """Keep non-empty ``{source: target}`` model mapping entries."""
    if not isinstance(mapping, dict):
        return {}
    normalized: dict[str, str] = {}
    for source, target in mapping.items():
        source_id = str(source).strip()
        target_id = str(target).strip()
        if source_id and target_id:
            normalized[source_id] = target_id
    return normalized


def identity_model_mapping(models: Any) -> dict[str, str]:
    """Turn a ``/models`` catalog into ``{model_id: model_id}``."""
    mapping: dict[str, str] = {}
    if not isinstance(models, list):
        return mapping
    for item in models:
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(item.get("id") or "").strip()
        else:
            continue
        if model_id and "*" not in model_id:
            mapping[model_id] = model_id
    return mapping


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

CLOUDFLARE_MARKERS = (
    "just a moment",
    "checking your browser",
    "performing security verification",
    "verify you are not a bot",
    "verifying you are human",
    "needs to review the security of your connection",
)


def cloudflare_challenge_text(title: str = "", body: str = "") -> bool:
    blob = f"{title}\n{body}".lower()
    return any(marker in blob for marker in CLOUDFLARE_MARKERS)


EMAIL_VERIFICATION_MARKERS = (
    "check your inbox",
    "verification code we just sent",
    "enter the verification code we just sent",
    "resend email",
)

ACCOUNT_BLOCKED_MARKERS = (
    "you do not have an account because it has been deleted or deactivated",
    "account has been deleted or deactivated",
    "your account has been deactivated",
    "your openai account has been deactivated",
    "this account has been deactivated",
    "account has been disabled",
    "account has been banned",
    "account is deactivated",
    "account was deactivated",
)

_AUTH_ERROR_SKIP_LINES = {
    "try again",
    "diagnostics",
    "copy diagnostics",
    "authentication error",
}


def login_block_reason(title: str = "", body: str = "", url: str = "") -> Optional[str]:
    """Return a terminal login-page error, or None if the flow can continue."""
    blob = f"{title}\n{body}\n{url}".lower()
    if any(marker in blob for marker in ACCOUNT_BLOCKED_MARKERS):
        return "OpenAI account has been deleted or deactivated"
    if "email-verification" in blob or any(
        marker in blob for marker in EMAIL_VERIFICATION_MARKERS
    ):
        return "OpenAI requires an email verification code"
    if "authentication error" in (title or "").lower():
        excerpt = _auth_error_excerpt(body)
        if excerpt:
            return f"OpenAI authentication error: {excerpt}"
        return "OpenAI authentication error"
    return None


def _auth_error_excerpt(body: str) -> str:
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    useful = [
        line
        for line in lines
        if line.lower() not in _AUTH_ERROR_SKIP_LINES
        and not line.lower().startswith("chatgpt terms")
    ]
    return " ".join(useful[:2])[:240]


_PAGE_INFO_SKIP_LINES = _AUTH_ERROR_SKIP_LINES | {
    "continue",
    "log in",
    "login",
    "sign in",
    "verify",
    "next",
    "back",
    "or",
}


def sanitize_page_url(url: str) -> str:
    """Keep the OpenAI page location without query secrets."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    return sanitize_log_message(raw)[:500]


def summarize_openai_page(title: str = "", body: str = "", url: str = "") -> dict:
    """Extract the main visible OpenAI login/MFA copy for failure logs."""
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    useful: list[str] = []
    for line in lines:
        lowered = line.lower()
        if lowered in _PAGE_INFO_SKIP_LINES:
            continue
        if lowered.startswith("chatgpt terms") or lowered.startswith("privacy"):
            continue
        useful.append(line[:180])
        if len(useful) >= 8:
            break
    return {
        "page_url": sanitize_page_url(url),
        "page_title": sanitize_log_message(title)[:200],
        "page_text": sanitize_log_message(" | ".join(useful))[:800],
    }


def chrome_user_agent_without_headless(user_agent: str) -> str:
    """Drop the HeadlessChrome token so headless Chrome matches headed Chrome."""
    return (user_agent or "").replace("HeadlessChrome/", "Chrome/").replace(
        "HeadlessChrome", "Chrome"
    )


_HEADLESS_USER_AGENT: Optional[str] = None


async def resolve_headless_user_agent(playwright) -> str:
    """Read this Chrome's headless UA once and rewrite it to the headed form."""
    global _HEADLESS_USER_AGENT
    if _HEADLESS_USER_AGENT:
        return _HEADLESS_USER_AGENT
    probe_dir = tempfile.mkdtemp(prefix="c2t-ua-")
    try:
        context = await playwright.chromium.launch_persistent_context(
            user_data_dir=probe_dir,
            channel="chrome",
            headless=True,
            no_viewport=True,
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            native = await page.evaluate("navigator.userAgent")
        finally:
            await context.close()
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
    _HEADLESS_USER_AGENT = chrome_user_agent_without_headless(str(native or ""))
    return _HEADLESS_USER_AGENT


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
        if await _cloudflare_challenge_present(page):
            raise RuntimeError(
                "Cloudflare verification blocked the login page "
                f"(url={page.url})"
            )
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


_WORKSPACE_BUSINESS_KEYWORDS = ("business", "team", "enterprise", "企业", "团队")
_WORKSPACE_PERSONAL_KEYWORDS = ("personal", "个人")
_WORKSPACE_SKIP_LABELS = {"continue", "cancel", "select a workspace", "继续", "取消"}


def is_workspace_picker(title: str = "", body: str = "", url: str = "") -> bool:
    """True on the Codex consent page that asks which workspace to use."""
    blob = f"{title}\n{body}\n{url}".lower()
    if "select a workspace" in blob:
        return True
    return "/sign-in-with-chatgpt/" in blob and "/consent" in blob


def choose_workspace_label(labels: list[str], prefer_business: bool = True) -> str:
    """Pick the workspace option that should be confirmed."""
    cleaned: list[str] = []
    for label in labels:
        text = " ".join(str(label or "").split())
        if not text or len(text) > 80:
            continue
        if text.lower() in _WORKSPACE_SKIP_LABELS:
            continue
        cleaned.append(text)

    def matches(label: str, keywords: tuple[str, ...]) -> bool:
        lowered = label.lower()
        return any(keyword in lowered for keyword in keywords)

    if prefer_business:
        for label in cleaned:
            if matches(label, _WORKSPACE_BUSINESS_KEYWORDS):
                return label
    for label in cleaned:
        if matches(label, _WORKSPACE_PERSONAL_KEYWORDS):
            return label
    if cleaned and not prefer_business:
        return cleaned[0]
    return ""


async def _select_business_workspace(page: Page, prefer_business: bool = True) -> bool:
    """Confirm the workspace picker. Returns True after Continue is clicked."""
    title, body = await _page_challenge_text(page)
    url = ""
    try:
        url = page.url
    except Exception:
        url = ""
    if not is_workspace_picker(title, body, url):
        return False

    labels: list[str] = []
    candidates = page.locator(
        '[role="radio"], input[type="radio"], label, [role="option"], button, a'
    )
    try:
        count = await candidates.count()
    except Exception:
        count = 0
    visible = []
    for i in range(count):
        item = candidates.nth(i)
        try:
            if not await item.is_visible():
                continue
            text = " ".join((await item.inner_text()).split())
            if not text or text.lower() in _WORKSPACE_SKIP_LABELS or len(text) > 80:
                continue
            labels.append(text)
            visible.append((text, item))
        except Exception:
            continue

    choice = choose_workspace_label(labels, prefer_business)
    if choice:
        for text, item in visible:
            if text != choice:
                continue
            try:
                checked = await item.get_attribute("aria-checked")
                if checked == "true":
                    break
                await human_move_and_click(page, item)
            except Exception:
                continue
            break

    clicked = await _click_first_visible(
        page,
        [
            'button:has-text("Continue")',
            'button:has-text("继续")',
            'button[type="submit"]',
        ],
        timeout_s=3.0,
    )
    if not clicked:
        return False
    emit_login_log(
        "workspace",
        f"Confirmed workspace: {choice or 'current selection'}",
    )
    return True


async def _page_challenge_text(page: Page) -> tuple[str, str]:
    title = ""
    body = ""
    try:
        title = await page.title()
    except Exception:
        pass
    try:
        body = await page.locator("body").inner_text(timeout=800)
    except Exception:
        pass
    return title, body


async def _cloudflare_challenge_present(page: Page) -> bool:
    title, body = await _page_challenge_text(page)
    return cloudflare_challenge_text(title, body)


async def _capture_login_failure(page: Page) -> None:
    """Screenshot the current OpenAI page and record its visible copy."""
    try:
        title, body = await _page_challenge_text(page)
        url = ""
        try:
            url = page.url
        except Exception:
            url = ""
        info = summarize_openai_page(title, body, url)
        png = None
        try:
            png = await page.screenshot(type="png", full_page=False)
        except Exception:
            png = None
        summary = info["page_title"] or info["page_url"] or "OpenAI page"
        if info["page_text"]:
            summary = f"{summary}: {info['page_text']}"
        extra = dict(info)
        if png:
            extra["screenshot_png"] = png
        emit_login_log("page", summary, "error", extra=extra)
    except Exception:
        pass


async def _raise_if_login_blocked(page: Page) -> None:
    title, body = await _page_challenge_text(page)
    url = ""
    try:
        url = page.url
    except Exception:
        url = ""
    reason = login_block_reason(title, body, url)
    if not reason:
        return
    emit_login_log("result", reason, "error")
    raise RuntimeError(f"{reason} (url={page.url})")


async def _wait_cloudflare_if_any(page: Page, max_wait: int = 20) -> None:
    for _ in range(max_wait):
        if not await _cloudflare_challenge_present(page):
            return
        await asyncio.sleep(1.5)


async def _ensure_login_page_ready(page: Page, *, headless: bool) -> None:
    del headless
    await _wait_cloudflare_if_any(page, max_wait=20)
    if not await _cloudflare_challenge_present(page):
        return
    raise RuntimeError(
        "Cloudflare verification did not complete on the login page "
        f"(url={page.url})"
    )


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
        await _raise_if_login_blocked(page)
        if await _first_visible(page, PASSWORD_SELECTORS) is not None:
            return None
        await asyncio.sleep(0.3)
    await _raise_if_login_blocked(page)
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
        await _raise_if_login_blocked(page)

        totp_loc = await _first_visible(page, TOTP_SELECTORS)
        if totp_loc is not None:
            # The same code input is used by authenticator 2FA and email codes.
            # Wait until the page copy is readable, then fail on inbox verification.
            challenge_deadline = asyncio.get_running_loop().time() + 4
            while asyncio.get_running_loop().time() < challenge_deadline:
                await _raise_if_login_blocked(page)
                title, body = await _page_challenge_text(page)
                blob = f"{title}\n{body}".lower()
                if "authenticator" in blob or "mfa-challenge" in (page.url or ""):
                    break
                if (body or "").strip():
                    break
                await asyncio.sleep(0.3)
            await _raise_if_login_blocked(page)
            totp_loc = await _first_visible(page, TOTP_SELECTORS)
            if totp_loc is None:
                continue
            if totp_submitted >= 2:
                title, body = await _page_challenge_text(page)
                info = summarize_openai_page(title, body, page.url)
                detail = info["page_text"] or info["page_title"]
                suffix = f". Page: {detail}" if detail else ""
                raise RuntimeError(
                    "2FA verification failed — still on the verification page "
                    f"after two attempts{suffix}"
                )
            if not totp_secret and not totp_override:
                raise RuntimeError(
                    "Two-factor authentication is required for this account but "
                    "no 2FA secret was provided"
                )
            if totp_override and totp_submitted == 0:
                code = totp_override
            else:
                code = pyotp.TOTP(totp_secret).now()
            title, body = await _page_challenge_text(page)
            emit_login_log(
                "totp",
                "Submitting 2FA code",
                console=(
                    f"[*] Submitting 2FA code: {code[:2]}**** "
                    f"page={title!r} url={sanitize_page_url(page.url)}"
                ),
            )
            await _submit_totp(page, totp_loc, code)
            totp_submitted += 1

            # Give the page time to leave the TOTP step before deciding the code
            # was rejected — avoids double-submitting within the same second.
            leave_deadline = asyncio.get_running_loop().time() + 20
            while asyncio.get_running_loop().time() < leave_deadline:
                cb = _get_callback_url(page.context, redirect_uri, watcher)
                if cb:
                    return cb
                await _raise_if_login_blocked(page)
                if await _first_visible(page, TOTP_SELECTORS) is None:
                    break
                await asyncio.sleep(0.4)
            await human_pause(1.2, 2.2)
            await _wait_cloudflare_if_any(page)
            await _raise_if_login_blocked(page)
            continue

        if not workspace_selected:
            if await _select_business_workspace(page, prefer_business=select_business):
                workspace_selected = True
                await human_pause(0.8, 1.5)
                continue

        await asyncio.sleep(0.6)

    await _raise_if_login_blocked(page)
    title, body = await _page_challenge_text(page)
    excerpt = _auth_error_excerpt(body) or (title or "").strip()
    detail = f" Page: {excerpt}" if excerpt else ""
    raise RuntimeError(
        f"Timed out waiting for the OAuth callback. Current URL: {page.url}.{detail}\n"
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
    log: Optional[LoginLogFn] = None,
    account_concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY,
    account_priority: int = DEFAULT_ACCOUNT_PRIORITY,
    account_write_mode: str = DEFAULT_ACCOUNT_WRITE_MODE,
    preferred_account_id: Optional[int] = None,
) -> tuple[str, dict]:
    """
    Run the full sub2api OAuth flow and return (access_token, metadata).

    ``profile_dir`` is a base directory; every run gets its own fresh temporary
    browser profile inside it so concurrent jobs never share cookies or the
    Chrome profile lock.

    Headless Chrome advertises ``HeadlessChrome`` in the user agent, which
    Cloudflare treats as a bot. Headless launches reuse the same Chrome UA
    string with that token removed.
    """
    token = _login_log_cb.set(log)
    try:
        return await _run_sub2api_oauth_logged(
            client=client,
            group_id=group_id,
            email=email,
            password=password,
            totp_secret=totp_secret,
            totp_override=totp_override,
            select_business=select_business,
            redirect_uri=redirect_uri,
            profile_dir=profile_dir,
            headless=headless,
            account_concurrency=account_concurrency,
            account_priority=account_priority,
            account_write_mode=account_write_mode,
            preferred_account_id=preferred_account_id,
        )
    finally:
        _login_log_cb.reset(token)


async def _run_sub2api_oauth_logged(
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
    account_concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY,
    account_priority: int = DEFAULT_ACCOUNT_PRIORITY,
    account_write_mode: str = DEFAULT_ACCOUNT_WRITE_MODE,
    preferred_account_id: Optional[int] = None,
) -> tuple[str, dict]:
    # Step 1: generate authorization URL (auth_url + session_id)
    emit_login_log("auth_url", "Requesting OpenAI OAuth URL from sub2api")
    gen = await asyncio.to_thread(client.generate_auth_url, redirect_uri)
    auth_url = gen["auth_url"]
    session_id = gen["session_id"]
    emit_login_log(
        "auth_url",
        "Authorization URL received",
        console=f"[*] auth_url: {auth_url[:80]}...",
    )

    auth_qs = parse_qs(urlparse(auth_url).query)
    expected_state = (auth_qs.get("state") or [None])[0]
    if expected_state:
        print(f"[*] expected state: {expected_state}")

    profile_root = resolve_profile_dir(profile_dir)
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
            launch_kwargs = {
                "user_data_dir": user_data_dir,
                "channel": "chrome",
                "headless": headless,
                "no_viewport": True,
                "locale": "en-US",
                "timezone_id": "America/New_York",
                "args": browser_args,
            }
            if headless:
                launch_kwargs["user_agent"] = await resolve_headless_user_agent(p)
            context = await p.chromium.launch_persistent_context(**launch_kwargs)
            page = context.pages[0] if context.pages else await context.new_page()

            try:
                watcher = await _attach_callback_interception(context, redirect_uri)

                emit_login_log("browser", "Opening authorization URL in browser")
                await page.goto(auth_url, wait_until="domcontentloaded", timeout=60000)
                await human_pause(1.0, 2.0)
                await _ensure_login_page_ready(page, headless=headless)

                callback_url = _get_callback_url(context, redirect_uri, watcher)
                if not callback_url:
                    # Email step
                    emit_login_log("email", "Submitting email")
                    await _submit_email(page, email)
                    await human_pause(0.8, 1.6)

                    callback_url = await _wait_for_password_or_callback(
                        page, redirect_uri, watcher=watcher
                    )
                    if not callback_url:
                        # Password step
                        emit_login_log("password", "Submitting password")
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

                emit_login_log(
                    "callback",
                    "OAuth callback captured",
                    console=f"[*] Callback captured: {callback_url[:120]}...",
                )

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
                emit_login_log("exchange", "Submitting code/state to sub2api")
                token_info = await asyncio.to_thread(
                    client.exchange_code,
                    session_id,
                    params["code"],
                    params["state"] or "",
                    redirect_uri,
                )

                # Step 4: write the login result into sub2api
                write_mode = normalize_account_write_mode(account_write_mode)
                emit_login_log(
                    "create_account",
                    f"Writing OpenAI OAuth account to sub2api ({write_mode})",
                )
                account = await asyncio.to_thread(
                    client.apply_login_result,
                    token_info,
                    email=email,
                    group_id=group_id,
                    mode=write_mode,
                    preferred_account_id=preferred_account_id,
                    concurrency=account_concurrency,
                    priority=account_priority,
                )
                replaced_ids = account.get("_replaced_account_ids") or []
                emit_login_log(
                    "create_account",
                    (
                        f"sub2api account {account.get('_write_mode')}: "
                        f"id={account.get('id')}"
                        + (
                            f", deleted old ids={replaced_ids}"
                            if replaced_ids
                            else ""
                        )
                    ),
                    console=(
                        f"[*] sub2api account {account.get('_write_mode')}: "
                        f"id={account.get('id')} name={account.get('name')!r}"
                    ),
                )

                access_token = (
                    token_info.get("access_token") or token_info.get("accessToken")
                )
                metadata = dict(token_info)
                returned_credentials = account.get("credentials")
                model_mapping = None
                if isinstance(returned_credentials, dict):
                    model_mapping = returned_credentials.get("model_mapping")
                if not isinstance(model_mapping, dict) or not model_mapping:
                    try:
                        model_mapping = await asyncio.to_thread(
                            client.resolve_model_mapping,
                            account_id=account.get("id"),
                            email=email,
                            group_id=group_id,
                        )
                    except Exception:
                        model_mapping = None
                metadata.update({
                    "email": token_info.get("email") or email,
                    "sub2api_account_id": account.get("id"),
                    "sub2api_account_name": account.get("name"),
                    "sub2api_group_id": group_id,
                    "sub2api_account_concurrency": account.get("concurrency"),
                    "sub2api_account_priority": account.get("priority"),
                    "sub2api_account_rate_multiplier": account.get("rate_multiplier"),
                    "sub2api_account_load_factor": account.get("load_factor"),
                    "sub2api_account_expires_at": account.get("expires_at"),
                    "sub2api_account_auto_pause_on_expired": account.get(
                        "auto_pause_on_expired"
                    ),
                    "sub2api_account_extra": account.get("extra"),
                    "model_mapping": model_mapping if isinstance(model_mapping, dict) else None,
                })
                return access_token, metadata

            except Exception:
                await _capture_login_failure(page)
                raise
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
    log: Optional[LoginLogFn] = None,
    account_concurrency: int = DEFAULT_ACCOUNT_CONCURRENCY,
    account_priority: int = DEFAULT_ACCOUNT_PRIORITY,
    account_write_mode: str = DEFAULT_ACCOUNT_WRITE_MODE,
    preferred_account_id: Optional[int] = None,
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
        log=log,
        account_concurrency=account_concurrency,
        account_priority=account_priority,
        account_write_mode=account_write_mode,
        preferred_account_id=preferred_account_id,
    )
    if isinstance(metadata, dict):
        metadata.setdefault("sub2api_group_name", sub2api_group_name)
    return access_token, metadata
