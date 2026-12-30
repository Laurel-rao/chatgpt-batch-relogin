"""
account_probe.py — check whether a stored OpenAI OAuth access token is still alive.

Uses ChatGPT's authenticated ``/backend-api/me`` endpoint with the saved access
token. 200 means the token is accepted; 401/403 means it is invalid or expired.
Other outcomes (network errors, unexpected HTTP status) are reported as ``error``.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

import requests

PROBE_URL = "https://chatgpt.com/backend-api/me"
PROBE_TIMEOUT = 20
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
)


def _utc_iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _expiry_timestamp(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def probe_access_token(
    access_token: str,
    expires_at: Optional[float] = None,
    timeout: float = PROBE_TIMEOUT,
) -> dict[str, Any]:
    """Probe an OpenAI access token and return a JSON-serializable result."""
    checked_at_ts = time.time()
    expiry_ts = _expiry_timestamp(expires_at)
    token_expired = bool(expiry_ts is not None and expiry_ts <= checked_at_ts)

    if not access_token or not str(access_token).strip():
        return {
            "status": "error",
            "message": "No access token available — log in first",
            "http_status": None,
            "latency_ms": None,
            "checked_at": _utc_iso(checked_at_ts),
            "checked_at_ts": checked_at_ts,
            "token_expired": token_expired,
            "email": None,
        }

    headers = {
        "accept": "application/json",
        "authorization": f"Bearer {str(access_token).strip()}",
        "user-agent": _USER_AGENT,
        "X-OpenAI-Target-Path": "/backend-api/me",
        "X-OpenAI-Target-Route": "/backend-api/me",
    }

    started = time.monotonic()
    try:
        response = requests.get(PROBE_URL, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        latency_ms = round((time.monotonic() - started) * 1000)
        return {
            "status": "error",
            "message": f"Network error: {exc}",
            "http_status": None,
            "latency_ms": latency_ms,
            "checked_at": _utc_iso(checked_at_ts),
            "checked_at_ts": checked_at_ts,
            "token_expired": token_expired,
            "email": None,
        }

    latency_ms = round((time.monotonic() - started) * 1000)
    result: dict[str, Any] = {
        "status": "error",
        "message": "",
        "http_status": response.status_code,
        "latency_ms": latency_ms,
        "checked_at": _utc_iso(time.time()),
        "checked_at_ts": time.time(),
        "token_expired": token_expired,
        "email": None,
    }

    if response.status_code == 200:
        email = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                email = payload.get("email")
        except ValueError:
            pass
        result.update({
            "status": "alive",
            "message": "Token is valid",
            "email": email,
        })
    elif response.status_code in (401, 403):
        result.update({
            "status": "dead",
            "message": f"Token rejected (HTTP {response.status_code})",
        })
    else:
        result.update({
            "status": "error",
            "message": f"Unexpected response (HTTP {response.status_code})",
        })
    return result
