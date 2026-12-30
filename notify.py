"""Admin notifications for login, probe, and auto re-login events.

Config is persisted to NOTIFY_CONFIG_PATH (default ./data/notify_config.json)
with 0600 permissions. GET APIs never return SMTP passwords, webhook secrets,
or raw WeCom webhook URLs. Message bodies are sanitized so passwords, TOTP
secrets, tokens, and OAuth query strings are never sent.
"""

from __future__ import annotations

import json
import os
import re
import smtplib
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import requests

from login_log import sanitize_log_message

EVENT_TYPES = (
    "login_success",
    "login_failed",
    "account_banned",
    "probe_dead",
    "auto_relogin",
)
CHANNELS = ("webhook", "wecom", "email")
DEFAULT_EVENTS = {
    "login_success": False,
    "login_failed": True,
    "account_banned": True,
    "probe_dead": True,
    "auto_relogin": True,
}
EVENT_TITLES = {
    "login_success": "Login succeeded",
    "login_failed": "Login failed",
    "account_banned": "Account banned or deactivated",
    "probe_dead": "Token probe failed",
    "auto_relogin": "Auto re-login queued",
    "test": "Notification test",
}
WEBHOOK_SECRET_HEADER = "X-Notify-Secret"
HTTP_TIMEOUT = 10
SMTP_TIMEOUT = 15
_URL_RE = re.compile(r"https?://[^\s]+", re.IGNORECASE)


def default_config_path() -> Path:
    return Path(
        os.environ.get(
            "NOTIFY_CONFIG_PATH",
            str(Path(__file__).parent / "data" / "notify_config.json"),
        )
    )


def _utc_iso(ts: Optional[float] = None) -> str:
    return time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time())
    )


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _require_http_url(url: str, field: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field} must start with http:// or https://")
    return text


_WECOM_SEND_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
_WECOM_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,}$")


def normalize_wecom_webhook_url(url: str) -> str:
    """Accept a full WeCom robot URL or a bare webhook key."""
    text = (url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        key = text[4:] if text.lower().startswith("key=") else text
        if not _WECOM_KEY_RE.match(key):
            raise ValueError("wecom.webhook_url must be a full URL or webhook key")
        return f"{_WECOM_SEND_URL}?key={key}"
    normalized = _require_http_url(text, "wecom.webhook_url")
    parsed = urlparse(normalized)
    host = (parsed.netloc or "").lower()
    if "qyapi.weixin.qq.com" not in host or "key=" not in (parsed.query or ""):
        raise ValueError(
            "wecom.webhook_url must be https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."
        )
    return normalized


def redact_secrets(text: Any, extra_urls: Optional[list[str]] = None) -> str:
    """Strip tokens, query strings, and known webhook URLs from error text."""
    cleaned = sanitize_log_message(text)
    for url in extra_urls or []:
        raw = (url or "").strip()
        if raw:
            cleaned = cleaned.replace(raw, "[webhook]")
            parsed = urlparse(raw)
            if parsed.query:
                cleaned = cleaned.replace(parsed.query, "…")
    cleaned = _URL_RE.sub(_redact_url_match, cleaned)
    return cleaned[:500]


def _redact_url_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    parsed = urlparse(raw)
    host = parsed.netloc or "host"
    if "qyapi.weixin.qq.com" in host or "weixin.qq.com" in host:
        return f"{parsed.scheme}://{host}/…"
    if parsed.query:
        return f"{parsed.scheme}://{host}{parsed.path}?…"
    return raw


def default_config() -> dict:
    return {
        "enabled": False,
        "webhook": {
            "enabled": False,
            "url": "",
            "secret": "",
        },
        "wecom": {
            "enabled": False,
            "webhook_url": "",
        },
        "email": {
            "enabled": False,
            "smtp_host": "",
            "smtp_port": 587,
            "use_tls": True,
            "use_ssl": False,
            "username": "",
            "password": "",
            "from_addr": "",
            "to_addrs": "",
        },
        "events": dict(DEFAULT_EVENTS),
    }


def _merge_loaded(raw: Any) -> dict:
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = _as_bool(raw.get("enabled"), False)
    webhook = raw.get("webhook") if isinstance(raw.get("webhook"), dict) else {}
    cfg["webhook"]["enabled"] = _as_bool(webhook.get("enabled"), False)
    cfg["webhook"]["url"] = str(webhook.get("url") or "").strip()
    cfg["webhook"]["secret"] = str(webhook.get("secret") or "")
    wecom = raw.get("wecom") if isinstance(raw.get("wecom"), dict) else {}
    cfg["wecom"]["enabled"] = _as_bool(wecom.get("enabled"), False)
    raw_wecom_url = str(wecom.get("webhook_url") or "").strip()
    try:
        cfg["wecom"]["webhook_url"] = (
            normalize_wecom_webhook_url(raw_wecom_url) if raw_wecom_url else ""
        )
    except ValueError:
        cfg["wecom"]["webhook_url"] = raw_wecom_url
    email = raw.get("email") if isinstance(raw.get("email"), dict) else {}
    cfg["email"]["enabled"] = _as_bool(email.get("enabled"), False)
    cfg["email"]["smtp_host"] = str(email.get("smtp_host") or "").strip()
    cfg["email"]["smtp_port"] = max(1, min(65535, _as_int(email.get("smtp_port"), 587)))
    cfg["email"]["use_tls"] = _as_bool(email.get("use_tls"), True)
    cfg["email"]["use_ssl"] = _as_bool(email.get("use_ssl"), False)
    cfg["email"]["username"] = str(email.get("username") or "").strip()
    cfg["email"]["password"] = str(email.get("password") or "")
    cfg["email"]["from_addr"] = str(email.get("from_addr") or "").strip()
    cfg["email"]["to_addrs"] = str(email.get("to_addrs") or "").strip()
    events = raw.get("events") if isinstance(raw.get("events"), dict) else {}
    for name in EVENT_TYPES:
        if name in events:
            cfg["events"][name] = _as_bool(events.get(name), DEFAULT_EVENTS[name])
    return cfg


def _split_addrs(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


class NotifyStore:
    """Load, persist, and dispatch admin notifications."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_config_path()
        self._lock = threading.Lock()
        self._config = default_config()
        self.reload()

    def reload(self) -> dict:
        loaded = default_config()
        try:
            if self.path.is_file():
                loaded = _merge_loaded(json.loads(self.path.read_text()))
        except (OSError, ValueError):
            loaded = default_config()
        with self._lock:
            self._config = loaded
            return json.loads(json.dumps(self._config))

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._config))

    def public_config(self) -> dict:
        cfg = self.snapshot()
        return {
            "enabled": bool(cfg["enabled"]),
            "webhook": {
                "enabled": bool(cfg["webhook"]["enabled"]),
                "url": cfg["webhook"]["url"],
                "has_secret": bool(cfg["webhook"]["secret"]),
            },
            "wecom": {
                "enabled": bool(cfg["wecom"]["enabled"]),
                "has_webhook_url": bool(cfg["wecom"]["webhook_url"]),
            },
            "email": {
                "enabled": bool(cfg["email"]["enabled"]),
                "smtp_host": cfg["email"]["smtp_host"],
                "smtp_port": cfg["email"]["smtp_port"],
                "use_tls": bool(cfg["email"]["use_tls"]),
                "use_ssl": bool(cfg["email"]["use_ssl"]),
                "username": cfg["email"]["username"],
                "has_password": bool(cfg["email"]["password"]),
                "from_addr": cfg["email"]["from_addr"],
                "to_addrs": cfg["email"]["to_addrs"],
            },
            "events": {name: bool(cfg["events"][name]) for name in EVENT_TYPES},
            "config_path": str(self.path),
        }

    def _apply_patch_to(self, cfg: dict, patch: Optional[dict]) -> dict:
        if patch is None:
            patch = {}
        if not isinstance(patch, dict):
            raise ValueError("notify config must be an object")

        if "enabled" in patch:
            cfg["enabled"] = _as_bool(patch.get("enabled"), cfg["enabled"])

        webhook_patch = patch.get("webhook")
        if isinstance(webhook_patch, dict):
            if "enabled" in webhook_patch:
                cfg["webhook"]["enabled"] = _as_bool(
                    webhook_patch.get("enabled"), cfg["webhook"]["enabled"]
                )
            if "url" in webhook_patch and webhook_patch.get("url") is not None:
                cfg["webhook"]["url"] = _require_http_url(
                    str(webhook_patch.get("url") or ""), "webhook.url"
                )
            if _as_bool(webhook_patch.get("clear_secret"), False):
                cfg["webhook"]["secret"] = ""
            elif webhook_patch.get("secret") is not None and str(
                webhook_patch.get("secret") or ""
            ).strip():
                cfg["webhook"]["secret"] = str(webhook_patch.get("secret"))

        wecom_patch = patch.get("wecom")
        if isinstance(wecom_patch, dict):
            if "enabled" in wecom_patch:
                cfg["wecom"]["enabled"] = _as_bool(
                    wecom_patch.get("enabled"), cfg["wecom"]["enabled"]
                )
            if _as_bool(wecom_patch.get("clear_webhook_url"), False):
                cfg["wecom"]["webhook_url"] = ""
            elif wecom_patch.get("webhook_url") is not None and str(
                wecom_patch.get("webhook_url") or ""
            ).strip():
                cfg["wecom"]["webhook_url"] = normalize_wecom_webhook_url(
                    str(wecom_patch.get("webhook_url") or "")
                )

        email_patch = patch.get("email")
        if isinstance(email_patch, dict):
            if "enabled" in email_patch:
                cfg["email"]["enabled"] = _as_bool(
                    email_patch.get("enabled"), cfg["email"]["enabled"]
                )
            if "smtp_host" in email_patch and email_patch.get("smtp_host") is not None:
                cfg["email"]["smtp_host"] = str(email_patch.get("smtp_host") or "").strip()
            if "smtp_port" in email_patch and email_patch.get("smtp_port") is not None:
                port = _as_int(email_patch.get("smtp_port"), 0)
                if port < 1 or port > 65535:
                    raise ValueError("email.smtp_port must be between 1 and 65535")
                cfg["email"]["smtp_port"] = port
            if "use_tls" in email_patch:
                cfg["email"]["use_tls"] = _as_bool(
                    email_patch.get("use_tls"), cfg["email"]["use_tls"]
                )
            if "use_ssl" in email_patch:
                cfg["email"]["use_ssl"] = _as_bool(
                    email_patch.get("use_ssl"), cfg["email"]["use_ssl"]
                )
            if "username" in email_patch and email_patch.get("username") is not None:
                cfg["email"]["username"] = str(email_patch.get("username") or "").strip()
            if _as_bool(email_patch.get("clear_password"), False):
                cfg["email"]["password"] = ""
            elif email_patch.get("password") is not None and str(
                email_patch.get("password") or ""
            ):
                cfg["email"]["password"] = str(email_patch.get("password"))
            if "from_addr" in email_patch and email_patch.get("from_addr") is not None:
                cfg["email"]["from_addr"] = str(email_patch.get("from_addr") or "").strip()
            if "to_addrs" in email_patch and email_patch.get("to_addrs") is not None:
                cfg["email"]["to_addrs"] = str(email_patch.get("to_addrs") or "").strip()

        events_patch = patch.get("events")
        if isinstance(events_patch, dict):
            for name in EVENT_TYPES:
                if name in events_patch:
                    cfg["events"][name] = _as_bool(
                        events_patch.get(name), cfg["events"][name]
                    )
        return cfg

    def apply_patch(self, patch: Optional[dict]) -> dict:
        cfg = self._apply_patch_to(self.snapshot(), patch)
        with self._lock:
            self._config = cfg
        return self.public_config()

    def persist(self) -> None:
        cfg = self.snapshot()
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def emit(
        self,
        event: str,
        *,
        email: str = "",
        message: str = "",
        title: str = "",
        ignore_event_filter: bool = False,
        channels: Optional[list[str]] = None,
        require_enabled: bool = True,
    ) -> dict:
        cfg = self.snapshot()
        event_name = str(event or "").strip() or "test"
        if require_enabled and not cfg["enabled"]:
            return {"ok": True, "skipped": True, "results": {}}
        if (
            not ignore_event_filter
            and event_name in EVENT_TYPES
            and not cfg["events"].get(event_name, False)
        ):
            return {"ok": True, "skipped": True, "results": {}}

        payload = self._build_payload(event_name, email=email, message=message, title=title)
        selected = self._select_channels(cfg, channels, require_channel_enabled=require_enabled)
        results: dict[str, dict] = {}
        for name in selected:
            results[name] = self._send_channel(name, cfg, payload)
        ok = all(item.get("ok") for item in results.values()) if results else True
        return {"ok": ok, "skipped": False, "results": results}

    def send_test(self, channel: str = "all", draft: Optional[dict] = None) -> dict:
        requested = str(channel or "all").strip().lower() or "all"
        if requested not in {"all", *CHANNELS}:
            raise ValueError("channel must be webhook, wecom, email, or all")
        cfg = self.snapshot()
        if draft:
            cfg = self._apply_patch_to(cfg, draft)
        if requested == "all":
            selected = [
                name
                for name in CHANNELS
                if cfg[name]["enabled"] and self._channel_configured(name, cfg)
            ]
            if not selected:
                return {
                    "ok": False,
                    "results": {},
                    "error": "No enabled and configured notify channels",
                }
        else:
            selected = [requested]
        payload = self._build_payload(
            "test",
            email="",
            message="This is a test notification from ChatGPT Auth Retrieval.",
            title=EVENT_TITLES["test"],
        )
        results = {name: self._send_channel(name, cfg, payload) for name in selected}
        ok = all(item.get("ok") for item in results.values()) if results else False
        return {"ok": ok, "results": results}

    def _select_channels(
        self,
        cfg: dict,
        channels: Optional[list[str]],
        *,
        require_channel_enabled: bool,
    ) -> list[str]:
        names = list(channels) if channels else list(CHANNELS)
        selected = []
        for name in names:
            if name not in CHANNELS:
                continue
            if require_channel_enabled and not cfg[name]["enabled"]:
                continue
            if not self._channel_configured(name, cfg):
                continue
            selected.append(name)
        return selected

    def _channel_configured(self, name: str, cfg: dict) -> bool:
        if name == "webhook":
            return bool(cfg["webhook"]["url"])
        if name == "wecom":
            return bool(cfg["wecom"]["webhook_url"])
        if name == "email":
            email = cfg["email"]
            return bool(
                email["smtp_host"]
                and email["from_addr"]
                and _split_addrs(email["to_addrs"])
            )
        return False

    def _build_payload(
        self, event: str, *, email: str, message: str, title: str
    ) -> dict:
        safe_email = sanitize_log_message(email).strip()
        if "@" not in safe_email:
            safe_email = ""
        safe_message = redact_secrets(message)
        safe_title = redact_secrets(title or EVENT_TITLES.get(event, event))
        return {
            "event": event,
            "title": safe_title,
            "message": safe_message,
            "email": safe_email,
            "time": _utc_iso(),
        }

    def _send_channel(self, name: str, cfg: dict, payload: dict) -> dict:
        try:
            if name == "webhook":
                self._send_webhook(cfg["webhook"], payload)
            elif name == "wecom":
                self._send_wecom(cfg["wecom"], payload)
            elif name == "email":
                self._send_email(cfg["email"], payload)
            else:
                return {"ok": False, "error": f"Unknown channel {name}"}
            return {"ok": True}
        except Exception as exc:
            extra = []
            if name == "wecom":
                extra.append(cfg["wecom"].get("webhook_url") or "")
            if name == "webhook":
                extra.append(cfg["webhook"].get("url") or "")
            return {"ok": False, "error": redact_secrets(exc, extra)}

    def _send_webhook(self, webhook: dict, payload: dict) -> None:
        url = str(webhook.get("url") or "").strip()
        if not url:
            raise RuntimeError("Webhook URL is not configured")
        headers = {"Content-Type": "application/json"}
        secret = str(webhook.get("secret") or "")
        if secret:
            headers[WEBHOOK_SECRET_HEADER] = secret
        response = requests.post(url, json=payload, headers=headers, timeout=HTTP_TIMEOUT)
        if response.status_code >= 400:
            raise RuntimeError(f"Webhook HTTP {response.status_code}")

    def _send_wecom(self, wecom: dict, payload: dict) -> None:
        url = str(wecom.get("webhook_url") or "").strip()
        if not url:
            raise RuntimeError("WeCom webhook URL is not configured")
        lines = [f"**{payload['title']}**"]
        if payload.get("email"):
            lines.append(f"Account: {payload['email']}")
        if payload.get("message"):
            lines.append(payload["message"])
        lines.append(f"Time: {payload['time']}")
        body = {
            "msgtype": "markdown",
            "markdown": {"content": "\n".join(lines)},
        }
        response = requests.post(url, json=body, timeout=HTTP_TIMEOUT)
        if response.status_code >= 400:
            raise RuntimeError(f"WeCom HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            data = {}
        if isinstance(data, dict) and data.get("errcode") not in (None, 0):
            code = data.get("errcode")
            errmsg = str(data.get("errmsg") or "").strip()
            if code == 93000:
                raise RuntimeError(
                    "WeCom webhook URL is invalid or the robot was removed from the group"
                )
            detail = f"WeCom errcode {code}"
            if errmsg:
                detail = f"{detail}: {errmsg}"
            raise RuntimeError(detail)

    def _send_email(self, email_cfg: dict, payload: dict) -> None:
        host = str(email_cfg.get("smtp_host") or "").strip()
        from_addr = str(email_cfg.get("from_addr") or "").strip()
        recipients = _split_addrs(str(email_cfg.get("to_addrs") or ""))
        if not host or not from_addr or not recipients:
            raise RuntimeError("SMTP host, from address, and recipients are required")
        port = max(1, min(65535, _as_int(email_cfg.get("smtp_port"), 587)))
        use_ssl = _as_bool(email_cfg.get("use_ssl"), False)
        use_tls = _as_bool(email_cfg.get("use_tls"), True)
        username = str(email_cfg.get("username") or "")
        password = str(email_cfg.get("password") or "")

        msg = EmailMessage()
        msg["Subject"] = payload["title"]
        msg["From"] = from_addr
        msg["To"] = ", ".join(recipients)
        body_lines = [payload["message"] or payload["title"]]
        if payload.get("email"):
            body_lines.append(f"Account: {payload['email']}")
        body_lines.append(f"Event: {payload['event']}")
        body_lines.append(f"Time: {payload['time']}")
        msg.set_content("\n".join(body_lines))

        if use_ssl:
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT)
        else:
            client = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        try:
            client.ehlo()
            if use_tls and not use_ssl:
                client.starttls()
                client.ehlo()
            if username:
                client.login(username, password)
            client.send_message(msg)
        finally:
            try:
                client.quit()
            except Exception:
                pass
