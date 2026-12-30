"""Parse ChatGPT credential lines from mixed paste formats."""

from __future__ import annotations

import re

_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
)
_EMAIL_LABEL_RE = re.compile(
    r"(?:账号|邮箱|账户|email|account|user)\s*[:：=]?\s*",
    re.IGNORECASE,
)
_PASSWORD_LABEL_RE = re.compile(
    r"(?:密码|password|passwd|pwd)\s*[:：=]?\s*",
    re.IGNORECASE,
)
_TOTP_LABEL_RE = re.compile(
    r"(?:密钥|秘钥|2fa(?:[_\s-]?secret)?|totp(?:[_\s-]?secret)?|secret)\s*[:：=]?\s*",
    re.IGNORECASE,
)
_TOTP_RE = re.compile(r"^[A-Za-z2-7]{16,}$")


def plain_email(value: str) -> bool:
    """True when the value is a single email, not a whole credential line."""
    email = (value or "").strip()
    if not email or any(ch.isspace() for ch in email):
        return False
    if "|" in email or "----" in email or "@" not in email:
        return False
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain and "@" not in domain


def clean_totp(value: str) -> str:
    """Drop trailing notes such as '禁用' after a TOTP secret."""
    secret = (value or "").strip()
    if not secret:
        return ""
    return secret.split()[0]


def looks_like_totp(value: str) -> bool:
    secret = clean_totp(value).replace(" ", "")
    return bool(_TOTP_RE.fullmatch(secret))


def _from_delimiter(line: str, sep: str) -> tuple[str, str, str] | None:
    if sep not in line:
        return None
    parts = [part.strip() for part in line.split(sep, 2)]
    while len(parts) < 3:
        parts.append("")
    email, password, totp = parts[0], parts[1], clean_totp(parts[2])
    if email and password:
        return email, password, totp
    return None


def _from_labeled(line: str) -> tuple[str, str, str] | None:
    email_label = _EMAIL_LABEL_RE.search(line)
    password_label = _PASSWORD_LABEL_RE.search(line)
    if not password_label:
        return None

    email = ""
    if email_label:
        match = _EMAIL_RE.search(line, email_label.end())
        if match:
            email = match.group(0)
    if not email:
        match = _EMAIL_RE.search(line)
        if match:
            email = match.group(0)
    if not email or not plain_email(email):
        return None

    totp_label = _TOTP_LABEL_RE.search(line, password_label.end())
    password_end = totp_label.start() if totp_label else len(line)
    password = line[password_label.end() : password_end].strip()
    totp = ""
    if totp_label:
        totp = clean_totp(line[totp_label.end() :])
    if not password:
        return None
    return email, password, totp


def _from_whitespace(line: str) -> tuple[str, str, str] | None:
    if "\t" in line:
        parts = [part.strip() for part in line.split("\t") if part.strip()]
    else:
        parts = line.split()
    if len(parts) < 2 or not plain_email(parts[0]):
        return None
    if len(parts) == 2:
        return parts[0], parts[1], ""
    if looks_like_totp(parts[-1]):
        password = " ".join(parts[1:-1]).strip()
        if password:
            return parts[0], password, clean_totp(parts[-1])
    password = " ".join(parts[1:]).strip()
    return (parts[0], password, "") if password else None


def parse_credential_line(raw: str) -> tuple[str, str, str]:
    """Return ``(email, password, totp)`` or empty strings when unrecognized.

    Supports ``----``, ``|``, tabs, spaces, and labeled lines such as
    ``账号email 密码secret 密钥totp``. Header / note lines stay unrecognized.
    """
    line = (raw or "").strip()
    if not line:
        return "", "", ""

    delimited: list[tuple[str, str, str]] = []
    for sep in ("----", "|"):
        parsed = _from_delimiter(line, sep)
        if parsed:
            delimited.append(parsed)
    for email, password, totp in delimited:
        if password and plain_email(email):
            return email, password, totp
    for email, password, totp in delimited:
        if email and password:
            return email, password, totp

    labeled = _from_labeled(line)
    if labeled:
        return labeled

    spaced = _from_whitespace(line)
    if spaced:
        return spaced
    return "", "", ""
