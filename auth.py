"""
auth.py — admin login, session cookies, CSRF, and API-token checks.

Stdlib + FastAPI/Starlette only. Secrets are never returned from GET APIs.

AdminAuth constructor kwargs:
  store_path: path to admin_auth.json (default ADMIN_AUTH_PATH or ./data/admin_auth.json)
  username: admin username (default ADMIN_USERNAME or "admin")
  password: plaintext password; if omitted, ADMIN_PASSWORD wins, else load/generate a hash
  api_token: API token; if omitted, ADMIN_API_TOKEN wins, else load/generate and persist
  session_ttl: session lifetime in seconds (default AUTH_SESSION_TTL_SECONDS or 86400)
  cookie_secure: set Secure on c2t_session (default AUTH_COOKIE_SECURE or false)
  announce: if True, print generated password/token once at init (default True)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

COOKIE_NAME = "c2t_session"
CSRF_HEADER = "X-CSRF-Token"
API_KEY_HEADER = "X-API-Key"
PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
SESSION_TOKEN_BYTES = 32
CSRF_TOKEN_BYTES = 32
GENERATED_PASSWORD_BYTES = 18
GENERATED_API_TOKEN_BYTES = 32

PUBLIC_API_ROUTES = {
    ("GET", "/api/health"),
    ("HEAD", "/api/health"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/setup"),
    ("GET", "/api/auth/session"),
    ("HEAD", "/api/auth/session"),
}
MIN_SETUP_PASSWORD_LENGTH = 8
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _canonical_path(path: str) -> str:
    if len(path) > 1 and path.endswith("/"):
        return path[:-1]
    return path


def _safe_equals(left: str, right: str) -> bool:
    left_b = left.encode("utf-8")
    right_b = right.encode("utf-8")
    if len(left_b) != len(right_b):
        hmac.compare_digest(left_b, left_b)
        return False
    return hmac.compare_digest(left_b, right_b)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _pbkdf2(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )


def _default_store_path() -> Path:
    return Path(os.environ.get("ADMIN_AUTH_PATH", "./data/admin_auth.json"))


class AdminAuth:
    """In-memory sessions plus persisted admin password hash and API token."""

    def __init__(
        self,
        store_path: str | Path | None = None,
        username: str | None = None,
        password: str | None = None,
        api_token: str | None = None,
        session_ttl: int | None = None,
        cookie_secure: bool | None = None,
        announce: bool = True,
    ):
        self.store_path = Path(store_path) if store_path is not None else _default_store_path()
        self.username = (
            username
            if username is not None
            else os.environ.get("ADMIN_USERNAME", "admin")
        ) or "admin"
        self.session_ttl = int(
            session_ttl
            if session_ttl is not None
            else os.environ.get("AUTH_SESSION_TTL_SECONDS", "86400")
        )
        self.cookie_secure = (
            bool(cookie_secure)
            if cookie_secure is not None
            else _env_flag("AUTH_COOKIE_SECURE", False)
        )
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._password_salt = b""
        self._password_hash = b""
        self._password_iterations = PBKDF2_ITERATIONS
        self._api_token = ""

        stored = self._read_store()
        stored_username = stored.get("username")
        if (
            username is None
            and not os.environ.get("ADMIN_USERNAME")
            and isinstance(stored_username, str)
            and stored_username.strip()
        ):
            self.username = stored_username.strip()
        generated_password: Optional[str] = None
        generated_token: Optional[str] = None
        dirty = False

        env_password = os.environ.get("ADMIN_PASSWORD") or ""
        if password:
            self._set_password(password)
        elif env_password:
            # Env wins over any previously persisted hash.
            self._set_password(env_password)
        elif self._load_password_record(stored):
            pass
        else:
            # Fresh installs wait for the first-run setup page instead of
            # generating a password that only appears in the server log.
            generated_password = None

        env_token = os.environ.get("ADMIN_API_TOKEN") or ""
        if api_token:
            self._api_token = api_token
        elif env_token:
            self._api_token = env_token
        elif isinstance(stored.get("api_token"), str) and stored["api_token"]:
            self._api_token = stored["api_token"]
        elif self._password_hash:
            generated_token = secrets.token_urlsafe(GENERATED_API_TOKEN_BYTES)
            self._api_token = generated_token
            stored["api_token"] = generated_token
            dirty = True

        if dirty:
            self._write_store(stored)

        if announce and generated_password:
            print(
                "[auth] ADMIN_PASSWORD was unset; generated a one-time admin password. "
                "Save it now; it will not be shown again.",
                file=sys.stderr,
                flush=True,
            )
            print(f"[auth] generated ADMIN_PASSWORD: {generated_password}", file=sys.stderr, flush=True)
        if announce and generated_token:
            print(
                "[auth] ADMIN_API_TOKEN was unset; generated a one-time API token. "
                "Save it now; it will not be shown again.",
                file=sys.stderr,
                flush=True,
            )
            print(f"[auth] generated ADMIN_API_TOKEN: {generated_token}", file=sys.stderr, flush=True)

    def _set_password(self, password: str) -> None:
        self._password_salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
        self._password_iterations = PBKDF2_ITERATIONS
        self._password_hash = _pbkdf2(password, self._password_salt, self._password_iterations)

    def _password_record(self) -> dict[str, Any]:
        return {
            "algo": "pbkdf2_sha256",
            "iterations": self._password_iterations,
            "salt": self._password_salt.hex(),
            "hash": self._password_hash.hex(),
        }

    def _load_password_record(self, stored: dict[str, Any]) -> bool:
        record = stored.get("password")
        if not isinstance(record, dict):
            return False
        try:
            iterations = int(record.get("iterations") or 0)
            salt = bytes.fromhex(str(record.get("salt") or ""))
            digest = bytes.fromhex(str(record.get("hash") or ""))
        except (TypeError, ValueError):
            return False
        if iterations < PBKDF2_ITERATIONS or not salt or not digest:
            return False
        self._password_salt = salt
        self._password_hash = digest
        self._password_iterations = iterations
        return True

    def _read_store(self) -> dict[str, Any]:
        try:
            if self.store_path.is_file():
                data = json.loads(self.store_path.read_text())
                if isinstance(data, dict):
                    return data
        except (OSError, ValueError):
            pass
        return {}

    def _write_store(self, data: dict[str, Any]) -> None:
        path = self.store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    @property
    def setup_required(self) -> bool:
        return not self._password_hash

    def complete_setup(self, username: str, password: str) -> None:
        if not self.setup_required:
            raise RuntimeError("already initialized")
        next_username = (username or "").strip() or self.username or "admin"
        if len(password or "") < MIN_SETUP_PASSWORD_LENGTH:
            raise ValueError(
                f"password must be at least {MIN_SETUP_PASSWORD_LENGTH} characters"
            )
        self.username = next_username
        self._set_password(password)
        stored = self._read_store()
        stored["username"] = self.username
        stored["password"] = self._password_record()
        stored["initialized"] = True
        if not self._api_token:
            self._api_token = secrets.token_urlsafe(GENERATED_API_TOKEN_BYTES)
            stored["api_token"] = self._api_token
        self._write_store(stored)

    def verify_login(self, username: str, password: str) -> bool:
        if self.setup_required or not self._password_hash:
            return False
        user_ok = _safe_equals(username or "", self.username)
        candidate = _pbkdf2(password or "", self._password_salt, self._password_iterations)
        password_ok = hmac.compare_digest(candidate, self._password_hash)
        return user_ok and password_ok

    def verify_api_token(self, token: str) -> bool:
        if not token or not self._api_token:
            return False
        return _safe_equals(token, self._api_token)

    def create_session(self) -> tuple[str, str]:
        raw_token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
        csrf_token = secrets.token_urlsafe(CSRF_TOKEN_BYTES)
        record = {
            "username": self.username,
            "csrf_token": csrf_token,
            "expires_at": time.time() + self.session_ttl,
        }
        with self._lock:
            self._purge_expired_locked()
            self._sessions[_hash_token(raw_token)] = record
        return raw_token, csrf_token

    def _purge_expired_locked(self) -> None:
        now = time.time()
        stale = [key for key, rec in self._sessions.items() if rec.get("expires_at", 0) <= now]
        for key in stale:
            del self._sessions[key]

    def get_session(self, raw_token: Optional[str]) -> Optional[dict[str, Any]]:
        if not raw_token:
            return None
        key = _hash_token(raw_token)
        with self._lock:
            self._purge_expired_locked()
            record = self._sessions.get(key)
            if record is None:
                return None
            return dict(record)

    def destroy_session(self, raw_token: Optional[str]) -> None:
        if not raw_token:
            return
        with self._lock:
            self._sessions.pop(_hash_token(raw_token), None)

    def session_from_request(self, request: Request) -> Optional[dict[str, Any]]:
        return self.get_session(request.cookies.get(COOKIE_NAME))

    def extract_api_token(self, request: Request) -> Optional[str]:
        header = request.headers.get("authorization") or ""
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
            if token:
                return token
        api_key = (request.headers.get("x-api-key") or "").strip()
        if api_key:
            return api_key
        return None

    def csrf_ok(self, session: dict[str, Any], provided: Optional[str]) -> bool:
        expected = str(session.get("csrf_token") or "")
        return _safe_equals(expected, provided or "")

    def set_session_cookie(self, response: Response, raw_token: str) -> None:
        response.set_cookie(
            key=COOKIE_NAME,
            value=raw_token,
            max_age=self.session_ttl,
            path="/",
            httponly=True,
            samesite="lax",
            secure=self.cookie_secure,
        )

    def clear_session_cookie(self, response: Response) -> None:
        response.delete_cookie(key=COOKIE_NAME, path="/")

    def session_payload(self, request: Request) -> dict[str, Any]:
        session = self.session_from_request(request)
        if session is None:
            return {
                "authenticated": False,
                "username": None,
                "csrf_token": None,
                "setup_required": self.setup_required,
            }
        return {
            "authenticated": True,
            "username": session.get("username") or self.username,
            "csrf_token": session.get("csrf_token"),
            "setup_required": False,
        }

    def protect(self, request: Request) -> Optional[JSONResponse]:
        """Return an error response if the request is not allowed; otherwise None."""
        presented = self.extract_api_token(request)
        if presented is not None:
            if self.verify_api_token(presented):
                return None
            return JSONResponse({"detail": "Authentication required"}, status_code=401)

        session = self.session_from_request(request)
        if session is None:
            return JSONResponse({"detail": "Authentication required"}, status_code=401)

        if request.method.upper() in MUTATING_METHODS:
            csrf = request.headers.get("x-csrf-token")
            if not self.csrf_ok(session, csrf):
                return JSONResponse(
                    {"detail": "CSRF token missing or invalid"},
                    status_code=403,
                )
        return None


def live_auth() -> AdminAuth:
    """Read the current AUTH object from api module globals (tests may replace it)."""
    import api as api_module

    if api_module.AUTH is None:
        api_module.AUTH = AdminAuth()
    return api_module.AUTH


def is_public_api_request(request: Request) -> bool:
    method = request.method.upper()
    path = _canonical_path(request.url.path)
    return (method, path) in PUBLIC_API_ROUTES


async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path != "/api" and not path.startswith("/api/"):
        return await call_next(request)
    if is_public_api_request(request):
        return await call_next(request)
    denied = live_auth().protect(request)
    if denied is not None:
        return denied
    return await call_next(request)


def install_auth_middleware(app) -> None:
    @app.middleware("http")
    async def _admin_auth_middleware(request: Request, call_next):
        return await auth_middleware(request, call_next)
