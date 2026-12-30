"""Decide whether a saved account may be probed or auto-relogged."""

from __future__ import annotations

from typing import Any, Optional

BANNED_MARKERS = (
    "you do not have an account because it has been deleted or deactivated",
    "account has been deleted or deactivated",
    "deleted or deactivated",
    "your account has been deactivated",
    "your openai account has been deactivated",
    "this account has been deactivated",
    "has been deactivated",
    "account has been disabled",
    "account has been banned",
    "account is deactivated",
    "account was deactivated",
)

EMAIL_CODE_MARKERS = (
    "email verification code",
    "email-verification",
    "check your inbox",
    "verification code we just sent",
    "填写邮箱验证码",
    "无法读取邮箱",
)


def is_banned_login_error(error: Any) -> bool:
    blob = str(error or "").lower()
    return any(marker in blob for marker in BANNED_MARKERS)


def is_email_code_login_error(error: Any) -> bool:
    blob = str(error or "").lower()
    return any(marker in blob for marker in EMAIL_CODE_MARKERS)


def probe_needs_relogin(probe: Optional[dict]) -> bool:
    """True when the token is dead, or no token exists to probe."""
    if not isinstance(probe, dict):
        return False
    status = str(probe.get("status") or "")
    if status == "dead":
        return True
    message = str(probe.get("message") or "").lower()
    return status == "error" and "no access token" in message


def auto_relogin_block_reason(
    *,
    login_error: Any = "",
    attempts: int = 0,
    max_retries: int = 3,
    has_password: bool = True,
) -> str:
    if is_banned_login_error(login_error):
        return "banned"
    if is_email_code_login_error(login_error):
        return "email_code"
    if not has_password:
        return "no_password"
    if int(attempts or 0) >= max(0, int(max_retries)):
        return "retries"
    return ""
