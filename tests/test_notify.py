"""Notification config, dispatch, and event-hook tests."""

import json
import os
import stat
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

import api
from account_store import SavedAccountStore
from auth import AdminAuth
from login_log import LoginLogStore
from notify import NotifyStore

TEST_ADMIN_USERNAME = "admin"
TEST_ADMIN_PASSWORD = "test-password"
TEST_API_TOKEN = "test-api-token"


def install_test_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("ADMIN_API_TOKEN", TEST_API_TOKEN)
    monkeypatch.setattr(
        api,
        "AUTH",
        AdminAuth(
            store_path=tmp_path / "admin_auth.json",
            username=TEST_ADMIN_USERNAME,
            password=TEST_ADMIN_PASSWORD,
            api_token=TEST_API_TOKEN,
        ),
    )


def login_admin(client):
    response = client.post(
        "/api/auth/login",
        json={"username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD},
    )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]


def wait_job(client, poll_url, timeout=2.0):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(poll_url).json()
        if last.get("status") in {"done", "failed"}:
            return last
        time.sleep(0.02)
    raise AssertionError(f"job did not finish: {last}")


def drain_notify(timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        pending = [task for task in list(api._notify_tasks) if not task.done()]
        if not pending:
            return
        time.sleep(0.02)


@pytest.fixture
def notify_store(monkeypatch, tmp_path):
    store = NotifyStore(tmp_path / "notify_config.json")
    monkeypatch.setattr(api, "NOTIFY_STORE", store)
    monkeypatch.setattr(api, "NOTIFY_CONFIG_PATH", store.path)
    return store


@pytest.fixture
def client(monkeypatch, tmp_path, notify_store):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "admin-test")
    monkeypatch.setattr(api, "SUB2API_ADMIN_EMAIL", "")
    monkeypatch.setattr(api, "SUB2API_ADMIN_PASSWORD", "")
    monkeypatch.setattr(api, "AUTO_PROBE_ENABLED", False)
    monkeypatch.setattr(
        api,
        "SAVED_ACCOUNTS_STORE",
        SavedAccountStore(tmp_path / "saved_accounts"),
    )
    monkeypatch.setattr(
        api,
        "LOGIN_LOG_STORE",
        LoginLogStore(tmp_path / "login_logs.jsonl"),
    )
    from job_store import JobStore

    monkeypatch.setattr(api, "JOB_STORE", JobStore(tmp_path / "jobs.json"))
    install_test_auth(monkeypatch, tmp_path)
    api._jobs.clear()
    api._limiter.limit = api.MAX_CONCURRENT
    api._limiter._in_use = 0
    api._limiter._cond = None
    with TestClient(api.app) as test_client:
        login_admin(test_client)
        yield test_client


@pytest.fixture
def fake_oauth(monkeypatch):
    async def _fake(**kwargs):
        return "access-token-1", {
            "access_token": "access-token-1",
            "refresh_token": "refresh-token-1",
            "id_token": "id-token-1",
            "expires_at": 1700000000,
            "email": kwargs["email"],
        }

    monkeypatch.setattr(api, "get_chatgpt_token_oauth", _fake)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"errcode": 0}

    def json(self):
        return self._payload


def test_notify_config_hides_secrets_and_keeps_blank_values(client, notify_store):
    saved = client.put(
        "/api/admin/notify/config",
        json={
            "enabled": True,
            "webhook": {
                "enabled": True,
                "url": "https://hooks.example/notify",
                "secret": "webhook-secret-value",
            },
            "wecom": {
                "enabled": True,
                "webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-secret-key",
            },
            "email": {
                "enabled": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "use_tls": True,
                "username": "mailer",
                "password": "smtp-secret-password",
                "from_addr": "noreply@example.com",
                "to_addrs": "ops@example.com",
            },
            "events": {"login_success": True, "login_failed": True},
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    dumped = json.dumps(body)
    assert body["webhook"]["has_secret"] is True
    assert body["wecom"]["has_webhook_url"] is True
    assert body["email"]["has_password"] is True
    assert "webhook-secret-value" not in dumped
    assert "smtp-secret-password" not in dumped
    assert "wecom-secret-key" not in dumped
    assert "webhook_url" not in body["wecom"]
    assert "password" not in body["email"]
    assert "secret" not in body["webhook"]
    assert stat.S_IMODE(os.stat(notify_store.path).st_mode) == 0o600

    kept = client.patch(
        "/api/admin/notify/config",
        json={
            "webhook": {"secret": ""},
            "wecom": {"webhook_url": ""},
            "email": {"password": ""},
        },
    )
    assert kept.status_code == 200
    snapshot = notify_store.snapshot()
    assert snapshot["webhook"]["secret"] == "webhook-secret-value"
    assert "wecom-secret-key" in snapshot["wecom"]["webhook_url"]
    assert snapshot["email"]["password"] == "smtp-secret-password"

    cleared = client.patch(
        "/api/admin/notify/config",
        json={
            "webhook": {"clear_secret": True},
            "wecom": {"clear_webhook_url": True},
            "email": {"clear_password": True},
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["webhook"]["has_secret"] is False
    assert cleared.json()["wecom"]["has_webhook_url"] is False
    assert cleared.json()["email"]["has_password"] is False


def test_notify_routes_require_auth(notify_store, monkeypatch, tmp_path):
    install_test_auth(monkeypatch, tmp_path)
    with TestClient(api.app) as bare:
        assert bare.get("/api/admin/notify/config").status_code == 401
        assert bare.put("/api/admin/notify/config", json={"enabled": True}).status_code == 401
        assert bare.post("/api/admin/notify/test", json={"channel": "all"}).status_code == 401


def test_notify_test_send_uses_mocked_http_and_smtp(client, notify_store, monkeypatch):
    posts = []
    smtp_sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append({"url": url, "json": json, "headers": headers or {}})
        if "qyapi.weixin.qq.com" in url:
            return FakeResponse(payload={"errcode": 0, "errmsg": "ok"})
        return FakeResponse()

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host = host
            self.port = port

        def ehlo(self):
            return None

        def starttls(self):
            return None

        def login(self, username, password):
            smtp_sent.append({"login": username, "password_set": bool(password)})

        def send_message(self, msg):
            assert isinstance(msg, EmailMessage)
            smtp_sent.append({"subject": msg["Subject"], "to": msg["To"]})

        def quit(self):
            return None

    monkeypatch.setattr("notify.requests.post", fake_post)
    monkeypatch.setattr("notify.smtplib.SMTP", FakeSMTP)

    client.put(
        "/api/admin/notify/config",
        json={
            "enabled": False,
            "webhook": {
                "enabled": True,
                "url": "https://hooks.example/notify",
                "secret": "webhook-secret-value",
            },
            "wecom": {
                "enabled": True,
                "webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-secret-key",
            },
            "email": {
                "enabled": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "use_tls": True,
                "username": "mailer",
                "password": "smtp-secret-password",
                "from_addr": "noreply@example.com",
                "to_addrs": "ops@example.com,alerts@example.com",
            },
            "events": {
                "login_success": False,
                "login_failed": False,
                "account_banned": False,
                "probe_dead": False,
                "auto_relogin": False,
            },
        },
    )

    webhook = client.post("/api/admin/notify/test", json={"channel": "webhook"})
    assert webhook.status_code == 200
    assert webhook.json()["results"]["webhook"]["ok"] is True
    assert posts[0]["json"]["event"] == "test"
    assert posts[0]["headers"]["X-Notify-Secret"] == "webhook-secret-value"
    assert "webhook-secret-value" not in webhook.text

    wecom = client.post("/api/admin/notify/test", json={"channel": "wecom"})
    assert wecom.status_code == 200
    assert wecom.json()["results"]["wecom"]["ok"] is True
    assert posts[-1]["json"]["msgtype"] == "markdown"
    assert "wecom-secret-key" not in wecom.text

    email = client.post("/api/admin/notify/test", json={"channel": "email"})
    assert email.status_code == 200
    assert email.json()["results"]["email"]["ok"] is True
    assert any(item.get("subject") == "Notification test" for item in smtp_sent)
    assert "smtp-secret-password" not in email.text

    all_channels = client.post("/api/admin/notify/test", json={"channel": "all"})
    assert all_channels.status_code == 200
    assert set(all_channels.json()["results"]) == {"webhook", "wecom", "email"}
    assert all_channels.json()["ok"] is True


def test_event_filter_skips_unchecked_types(notify_store, monkeypatch):
    posts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(json)
        return FakeResponse()

    monkeypatch.setattr("notify.requests.post", fake_post)
    notify_store.apply_patch(
        {
            "enabled": True,
            "webhook": {"enabled": True, "url": "https://hooks.example/notify"},
            "events": {
                "login_success": False,
                "login_failed": True,
                "account_banned": True,
                "probe_dead": True,
                "auto_relogin": True,
            },
        }
    )
    skipped = notify_store.emit(
        "login_success", email="user@example.com", message="Login succeeded"
    )
    assert skipped["skipped"] is True
    assert posts == []

    sent = notify_store.emit(
        "login_failed",
        email="user@example.com",
        message="Login timed out password=super-secret token=abc",
    )
    assert sent["skipped"] is False
    assert sent["results"]["webhook"]["ok"] is True
    assert posts[0]["event"] == "login_failed"
    assert posts[0]["email"] == "user@example.com"
    dumped = json.dumps(posts[0])
    assert "super-secret" not in dumped
    assert "token=abc" not in dumped


def test_login_job_succeeds_when_notify_raises(client, fake_oauth, notify_store, monkeypatch):
    notify_store.apply_patch(
        {
            "enabled": True,
            "webhook": {"enabled": True, "url": "https://hooks.example/notify"},
            "events": {"login_success": True},
        }
    )

    def boom(*args, **kwargs):
        raise RuntimeError("notify backend down")

    monkeypatch.setattr(notify_store, "emit", boom)
    response = client.post(
        "/api/token",
        json={"credentials": "user@example.com----pw----TOTP"},
    )
    assert response.status_code == 202
    job = wait_job(client, response.json()["poll_url"])
    drain_notify()
    assert job["status"] == "done"
    assert job["token"] == "access-token-1"


def test_login_failure_and_banned_events_are_scheduled(client, notify_store, monkeypatch):
    seen = []

    def capture(event, email="", message="", **kwargs):
        seen.append({"event": event, "email": email, "message": message})
        return {"ok": True, "skipped": False, "results": {}}

    async def _fail(**kwargs):
        raise RuntimeError("Your account has been deactivated")

    monkeypatch.setattr(notify_store, "emit", capture)
    monkeypatch.setattr(api, "get_chatgpt_token_oauth", _fail)
    notify_store.apply_patch({"enabled": True, "events": {"login_failed": True}})

    response = client.post(
        "/api/token", json={"credentials": "banned@example.com----pw"}
    )
    job = wait_job(client, response.json()["poll_url"])
    drain_notify()
    assert job["status"] == "failed"
    events = {item["event"] for item in seen}
    assert "login_failed" in events
    assert "account_banned" in events
    assert all(item["email"] == "banned@example.com" for item in seen)
    assert all("pw" != item["message"] for item in seen)


def test_probe_dead_and_auto_relogin_hooks(client, notify_store, monkeypatch):
    seen = []

    def capture(event, email="", message="", **kwargs):
        seen.append(event)
        return {"ok": True, "skipped": False, "results": {}}

    monkeypatch.setattr(notify_store, "emit", capture)
    notify_store.apply_patch({"enabled": True})

    store = api.SAVED_ACCOUNTS_STORE
    store.upsert_credentials("dead@example.com", "pw", "", "job-1")
    store.mark_login_success(
        "dead@example.com",
        "job-1",
        {"access_token": "tok", "expires_at": 1700000000, "email": "dead@example.com"},
    )
    saved_id = store.account_id("dead@example.com")

    monkeypatch.setattr(
        api,
        "probe_access_token",
        lambda *args, **kwargs: {
            "status": "dead",
            "message": "HTTP 401",
            "http_status": 401,
            "latency_ms": 12,
        },
    )
    probed = client.post(f"/api/admin/saved-accounts/{saved_id}/probe")
    assert probed.status_code == 200
    drain_notify()
    assert "probe_dead" in seen

    seen.clear()
    probed_again = client.post(f"/api/admin/saved-accounts/{saved_id}/probe")
    assert probed_again.status_code == 200
    drain_notify()
    assert "probe_dead" not in seen

    store.mark_login_failed(
        "dead@example.com",
        "job-banned",
        "OpenAI account has been deleted or deactivated",
    )
    seen.clear()
    banned = client.post(f"/api/admin/saved-accounts/{saved_id}/probe")
    assert banned.status_code == 200
    drain_notify()
    assert "probe_dead" not in seen

    spawned = []
    monkeypatch.setattr(api, "_spawn_login_job", lambda *args: spawned.append(args))
    record = store.get(saved_id)
    job_id = api._enqueue_saved_relogin(record)
    assert job_id
    assert spawned
    deadline = time.time() + 2.0
    while time.time() < deadline and "auto_relogin" not in seen:
        drain_notify()
        time.sleep(0.02)
    assert "auto_relogin" in seen


def test_notify_probe_uses_unsaved_draft_without_persisting(client, notify_store, monkeypatch):
    posts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(url)
        return FakeResponse()

    monkeypatch.setattr("notify.requests.post", fake_post)

    unsaved = client.post(
        "/api/admin/notify/test",
        json={
            "channel": "wecom",
            "wecom": {
                "enabled": True,
                "webhook_url": "draft-wecom-key-123456",
            },
        },
    )
    assert unsaved.status_code == 200
    assert unsaved.json()["results"]["wecom"]["ok"] is True
    assert posts[-1].endswith("key=draft-wecom-key-123456")
    assert notify_store.snapshot()["wecom"]["webhook_url"] == ""
    assert "draft-wecom-key-123456" not in unsaved.text


def test_wecom_93000_is_explained(client, notify_store, monkeypatch):
    def fake_post(url, json=None, headers=None, timeout=None):
        return FakeResponse(payload={"errcode": 93000, "errmsg": "invalid webhook url"})

    monkeypatch.setattr("notify.requests.post", fake_post)
    notify_store.apply_patch(
        {
            "wecom": {
                "enabled": True,
                "webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-secret-key",
            }
        }
    )
    response = client.post("/api/admin/notify/test", json={"channel": "wecom"})
    assert response.status_code == 200
    error = response.json()["results"]["wecom"]["error"]
    assert "invalid" in error or "removed" in error
    assert "wecom-secret-key" not in response.text
