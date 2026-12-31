"""API-level tests with the OAuth browser flow mocked out."""

import json
import os
import stat
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api
from account_store import SavedAccountStore
from auth import AdminAuth
from job_store import JobStore
from login_log import LoginLogStore

TEST_ADMIN_USERNAME = "admin"
TEST_ADMIN_PASSWORD = "test-password"
TEST_API_TOKEN = "test-api-token"


def install_test_auth(monkeypatch, tmp_path):
    """Replace api.AUTH with an isolated AdminAuth for this test."""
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
    body = response.json()
    assert body["authenticated"] is True
    client.headers["X-CSRF-Token"] = body["csrf_token"]
    return body


@pytest.fixture
def client(monkeypatch, tmp_path):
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
    monkeypatch.setattr(api, "JOB_STORE", JobStore(tmp_path / "jobs.json"))
    install_test_auth(monkeypatch, tmp_path)
    api._jobs.clear()
    api._limiter.limit = api.MAX_CONCURRENT
    api._limiter._in_use = 0
    api._limiter._cond = None
    with TestClient(api.app) as test_client:
        login_admin(test_client)
        yield test_client


def wait_job(client, poll_url, timeout=2.0):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(poll_url).json()
        if last.get("status") in {"done", "failed"}:
            return last
        time.sleep(0.02)
    raise AssertionError(f"job did not finish: {last}")


@pytest.fixture
def fake_oauth(monkeypatch):
    calls = []

    async def _fake(**kwargs):
        calls.append(kwargs)
        return "access-token-1", {
            "access_token": "access-token-1",
            "refresh_token": "refresh-token-1",
            "id_token": "id-token-1",
            "expires_at": 1700000000,
            "email": kwargs["email"],
            "chatgpt_account_id": "acct-1",
            "sub2api_account_id": 42,
            "sub2api_account_name": kwargs["email"],
            "sub2api_group_id": 3,
            "sub2api_group_name": "ITO",
            "sub2api_account_concurrency": 5,
            "sub2api_account_priority": 2,
            "sub2api_account_auto_pause_on_expired": True,
            "plan_type": "plus",
            "model_mapping": {"gpt-6-sol": "gpt-6-sol"},
        }

    monkeypatch.setattr(api, "get_chatgpt_token_oauth", _fake)
    return calls


def test_parse_credential_line_supports_both_delimiters():
    assert api._parse_credential_line("a@example.com----pw----TOTP") == (
        "a@example.com", "pw", "TOTP"
    )
    assert api._parse_credential_line("a@example.com|pw|TOTP") == (
        "a@example.com", "pw", "TOTP"
    )
    assert api._parse_credential_line("a@example.com|pw") == ("a@example.com", "pw", "")
    assert api._parse_credential_line("garbage") == ("", "", "")
    # A pipe-separated line can contain '----' inside the TOTP secret.
    assert api._parse_credential_line("a@example.com | pw | ABCD----EFGH") == (
        "a@example.com",
        "pw",
        "ABCD----EFGH",
    )
    assert api._parse_credential_line("a@example.com----pw----SECRET 禁用") == (
        "a@example.com",
        "pw",
        "SECRET",
    )
    assert api._parse_credential_line(
        "账号a@example.com 密码p&w& 密钥JBSWY3DPEHPK3PXP"
    ) == ("a@example.com", "p&w&", "JBSWY3DPEHPK3PXP")
    assert api._parse_credential_line(
        "a@example.com p&w& JBSWY3DPEHPK3PXP"
    ) == ("a@example.com", "p&w&", "JBSWY3DPEHPK3PXP")
    assert api._parse_credential_line("=== 卡密内容 ===") == ("", "", "")


def test_health_reports_sub2api_config(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["sub2api_configured"] is True


def test_legacy_json_paths_return_404(client):
    assert client.get("/health").status_code == 404
    assert client.post("/token", json={"credentials": "a@example.com|pw"}).status_code == 404
    assert client.get("/admin/config").status_code == 404


def test_submit_token_runs_oauth_and_returns_metadata(client, fake_oauth):
    response = client.post(
        "/api/token",
        json={
            "credentials": "user@example.com----pw----TOTP",
            "save_to_proxy": False,
            "sub2api_group": "ITO",
        },
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert response.json()["poll_url"] == f"/api/job/{job_id}"

    job = wait_job(client, f"/api/job/{job_id}")
    assert job["status"] == "done"
    assert job["token"] == "access-token-1"
    assert job["metadata"]["sub2api_account_id"] == 42

    assert len(fake_oauth) == 1
    kwargs = fake_oauth[0]
    assert kwargs["email"] == "user@example.com"
    assert kwargs["password"] == "pw"
    assert kwargs["totp_secret"] == "TOTP"
    assert kwargs["sub2api_group_name"] == "ITO"
    assert kwargs["account_concurrency"] == api.SUB2API_ACCOUNT_CONCURRENCY
    assert kwargs["account_priority"] == api.SUB2API_ACCOUNT_PRIORITY


def test_submit_token_without_2fa_works(client, fake_oauth):
    response = client.post("/api/token", json={"email": "u@example.com", "password": "pw"})
    assert response.status_code == 202
    job = wait_job(client, response.json()["poll_url"])
    assert job["status"] == "done"
    assert fake_oauth[0]["totp_secret"] is None


def test_submit_token_rejects_missing_password(client):
    response = client.post("/api/token", json={"credentials": "user@example.com----"})
    assert response.status_code == 422
    response = client.post("/api/token", json={"credentials": "no-delimiter"})
    assert response.status_code == 422


def test_missing_sub2api_config_fails_job(client, monkeypatch, fake_oauth):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "")
    response = client.post("/api/token", json={"credentials": "a@example.com|pw"})
    assert response.status_code == 202
    job = wait_job(client, response.json()["poll_url"])
    assert job["status"] == "failed"
    assert "not configured" in job["error"]
    assert fake_oauth == []


def test_batch_token_submits_all_lines(client, fake_oauth):
    response = client.post(
        "/api/token/batch",
        json={
            "credentials": "a@example.com----pw----T\nb@example.com|pw2\n\n",
            "save_to_proxy": False,
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["count"] == 2
    statuses = [wait_job(client, j["poll_url"])["status"] for j in body["jobs"]]
    assert statuses == ["done", "done"]
    assert {c["email"] for c in fake_oauth} == {"a@example.com", "b@example.com"}


def test_batch_token_skips_non_credential_lines(client, fake_oauth):
    response = client.post(
        "/api/token/batch",
        json={
            "credentials": (
                "=== notes ===\n"
                "a@example.com----pw\n"
                "not-a-credential\n"
                "b@example.com|pw2\n"
            )
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["count"] == 2
    statuses = [wait_job(client, j["poll_url"])["status"] for j in body["jobs"]]
    assert statuses == ["done", "done"]
    assert {c["email"] for c in fake_oauth} == {"a@example.com", "b@example.com"}


def test_batch_token_rejects_only_non_credential_lines(client, fake_oauth):
    response = client.post(
        "/api/token/batch",
        json={"credentials": "=== notes ===\nnot-a-credential"},
    )
    assert response.status_code == 422
    assert fake_oauth == []


def test_batch_token_accounts_list(client, fake_oauth):
    response = client.post(
        "/api/token/batch",
        json={"accounts": [{"email": "a@example.com", "password": "pw"}]},
    )
    assert response.status_code == 202
    assert response.json()["count"] == 1


def test_successful_job_is_saved_and_exportable(client, fake_oauth):
    response = client.post(
        "/api/token",
        json={"credentials": "user@example.com|pw"},
    )
    job = wait_job(client, response.json()["poll_url"])
    assert job["status"] == "done"
    saved_id = job["saved_id"]
    assert saved_id == SavedAccountStore.account_id("user@example.com")
    assert job["metadata"]["saved_id"] == saved_id

    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert len(listing) == 1
    assert listing[0]["id"] == saved_id
    assert listing[0]["email"] == "user@example.com"
    assert listing[0]["sub2api_account_id"] == 42
    assert listing[0]["sub2api_group_id"] == 3
    assert listing[0]["sub2api_group_name"] == "ITO"
    assert listing[0]["has_password"] is True
    assert listing[0]["has_totp"] is False
    assert listing[0]["login_status"] == "success"
    assert listing[0]["has_login"] is True
    assert listing[0]["probe"]["status"] == "unknown"
    # Summaries must not leak tokens.
    assert "access_token" not in json.dumps(listing[0])
    assert "refresh_token" not in json.dumps(listing[0])

    export = client.get(f"/api/admin/saved-accounts/{saved_id}/export").json()
    assert export["proxies"] == []
    assert len(export["accounts"]) == 1
    account = export["accounts"][0]
    assert account["name"] == "user@example.com"
    assert account["platform"] == "openai"
    assert account["type"] == "oauth"
    assert account["concurrency"] == 5
    assert account["priority"] == 2
    assert account["auto_pause_on_expired"] is True
    assert account["extra"] == {"email": "user@example.com"}
    credentials = account["credentials"]
    assert credentials["access_token"] == "access-token-1"
    assert credentials["refresh_token"] == "refresh-token-1"
    assert credentials["id_token"] == "id-token-1"
    assert credentials["expires_at"] == "2023-11-14T22:13:20Z"
    assert credentials["plan_type"] == "plus"
    assert credentials["chatgpt_account_id"] == "acct-1"
    assert credentials["model_mapping"] == {"gpt-6-sol": "gpt-6-sol"}
    assert "exported_at" in export

    saved_creds = client.get(f"/api/admin/saved-accounts/{saved_id}/credentials").json()
    assert saved_creds["email"] == "user@example.com"
    assert saved_creds["password"] == "pw"
    assert saved_creds["totp_secret"] == ""
    assert saved_creds["credentials_line"] == "user@example.com----pw"

    assert client.delete(f"/api/admin/saved-accounts/{saved_id}").status_code == 200
    assert client.get("/api/admin/saved-accounts").json()["accounts"] == []
    assert client.get(f"/api/admin/saved-accounts/{saved_id}/export").status_code == 404


def test_missing_saved_account_returns_404(client):
    assert client.get("/api/admin/saved-accounts/nope/export").status_code == 404
    assert client.delete("/api/admin/saved-accounts/nope").status_code == 404
    assert client.get("/api/admin/saved-accounts/nope/credentials").status_code == 404
    assert client.post("/api/admin/saved-accounts/nope/probe").status_code == 404
    assert client.post("/api/admin/saved-accounts/nope/write").status_code == 404


def test_export_rebuilds_missing_model_mapping(client, fake_oauth, monkeypatch):
    response = client.post("/api/token", json={"credentials": "user@example.com|pw"})
    job = wait_job(client, response.json()["poll_url"])
    saved_id = job["saved_id"]
    record = api.SAVED_ACCOUNTS_STORE.get(saved_id)
    record["metadata"].pop("model_mapping", None)
    api.SAVED_ACCOUNTS_STORE._write(record)

    class FakeClient:
        def resolve_model_mapping(self, **kwargs):
            return {"gpt-6-sol": "gpt-6-sol", "gpt-6-luna": "gpt-6-luna"}

    monkeypatch.setattr(api, "_sub2api_client", lambda: FakeClient())
    export = client.get(f"/api/admin/saved-accounts/{saved_id}/export").json()
    assert export["accounts"][0]["credentials"]["model_mapping"] == {
        "gpt-6-sol": "gpt-6-sol",
        "gpt-6-luna": "gpt-6-luna",
    }
    saved = api.SAVED_ACCOUNTS_STORE.get(saved_id)
    assert saved["metadata"]["model_mapping"]["gpt-6-luna"] == "gpt-6-luna"


def test_write_saved_account_pushes_tokens_and_models(client, fake_oauth, monkeypatch):
    response = client.post("/api/token", json={"credentials": "user@example.com|pw"})
    job = wait_job(client, response.json()["poll_url"])
    saved_id = job["saved_id"]
    calls = []

    class FakeClient:
        def get_group_id(self, name):
            calls.append(("group", name))
            return 3

        def apply_login_result(self, token_info, **kwargs):
            calls.append(("write", token_info.get("access_token"), kwargs.get("mode")))
            assert token_info["model_mapping"] == {"gpt-6-sol": "gpt-6-sol"}
            return {
                "id": 88,
                "name": "user@example.com",
                "credentials": {"model_mapping": token_info["model_mapping"]},
                "concurrency": 10,
                "priority": 1,
                "_write_mode": "update",
                "_replaced_account_ids": [],
            }

        def resolve_model_mapping(self, **kwargs):
            return {"gpt-6-sol": "gpt-6-sol"}

    monkeypatch.setattr(api, "_sub2api_client", lambda: FakeClient())
    written = client.post(f"/api/admin/saved-accounts/{saved_id}/write")
    assert written.status_code == 200
    body = written.json()
    assert body["sub2api_account_id"] == 88
    assert body["model_count"] == 1
    assert body["write_mode"] == "update"
    assert "access_token" not in json.dumps(body)
    listing = client.get("/api/admin/saved-accounts").json()["accounts"][0]
    assert listing["sub2api_account_id"] == 88


def test_failed_login_still_saves_original_credentials(client, monkeypatch):
    async def failing(**kwargs):
        raise RuntimeError("TOTP was rejected")

    monkeypatch.setattr(api, "get_chatgpt_token_oauth", failing)
    response = client.post(
        "/api/token",
        json={"credentials": "bad@example.com----pw----SECRET"},
    )
    assert response.status_code == 202
    job = wait_job(client, response.json()["poll_url"])
    assert job["status"] == "failed"
    assert job["error"] == "TOTP was rejected"

    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert len(listing) == 1
    account = listing[0]
    assert account["email"] == "bad@example.com"
    assert account["has_password"] is True
    assert account["has_totp"] is True
    assert account["login_status"] == "failed"
    assert account["login_error"] == "TOTP was rejected"
    assert account["has_login"] is False
    assert "pw" not in json.dumps(account)
    assert "SECRET" not in json.dumps(account)

    creds = client.get(
        f"/api/admin/saved-accounts/{account['id']}/credentials"
    ).json()
    assert creds["credentials_line"] == "bad@example.com----pw----SECRET"


def test_probe_endpoint_and_summary(client, fake_oauth, monkeypatch):
    response = client.post("/api/token", json={"credentials": "user@example.com|pw"})
    saved_id = wait_job(client, response.json()["poll_url"])["saved_id"]
    seen = {}

    def fake_probe(token, expires_at=None, timeout=None):
        seen["token"] = token
        seen["expires_at"] = expires_at
        return {
            "status": "alive",
            "message": "Token is valid",
            "http_status": 200,
            "latency_ms": 123,
            "checked_at": "2026-12-30T05:00:00Z",
            "checked_at_ts": 1798600000.0,
            "token_expired": False,
            "email": "user@example.com",
        }

    monkeypatch.setattr(api, "probe_access_token", fake_probe)
    probed = client.post(f"/api/admin/saved-accounts/{saved_id}/probe")
    assert probed.status_code == 200
    assert probed.json()["probe"]["status"] == "alive"
    assert seen == {"token": "access-token-1", "expires_at": 1700000000}

    listing = client.get("/api/admin/saved-accounts").json()["accounts"][0]
    assert listing["probe"]["status"] == "alive"
    assert listing["probe"]["latency_ms"] == 123
    assert listing["probe"]["checked_at"] == "2026-12-30T05:00:00Z"


def test_probe_all_endpoint(client, fake_oauth, monkeypatch):
    response = client.post(
        "/api/token/batch",
        json={"credentials": "a@example.com|pw\nb@example.com|pw"},
    )
    assert response.status_code == 202
    jobs = response.json()["jobs"]
    assert len(jobs) == 2
    for job in jobs:
        wait_job(client, job["poll_url"])

    monkeypatch.setattr(
        api,
        "probe_access_token",
        lambda token, expires_at=None, timeout=None: {
            "status": "dead",
            "message": "Token rejected (HTTP 401)",
            "http_status": 401,
            "latency_ms": 50,
            "checked_at": "2026-12-30T05:00:00Z",
            "checked_at_ts": 1798600000.0,
            "token_expired": False,
            "email": None,
        },
    )
    result = client.post("/api/admin/saved-accounts/probe-all")
    assert result.status_code == 200
    results = result.json()["results"]
    assert len(results) == 2
    assert all(r["probe"]["status"] == "dead" for r in results)
    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert len(listing) == 2
    assert all(a["probe"]["status"] == "dead" for a in listing)


def test_persist_token_to_auth_dir_uses_metadata(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "CLIPROXY_AUTH_DIR", tmp_path)
    api._persist_token_to_auth_dir(
        "user@example.com",
        "access-token-1",
        {
            "email": "user@example.com",
            "chatgpt_account_id": "acct-1",
            "expires_at": 1700000000,
            "id_token": "id-token-1",
            "refresh_token": "refresh-token-1",
        },
    )

    path = tmp_path / "auth_1.json"
    data = json.loads(path.read_text())
    assert data["access_token"] == "access-token-1"
    assert data["account_id"] == "acct-1"
    assert data["expired"] == "2023-11-14T22:13:20.000Z"
    assert data["id_token"] == "id-token-1"
    assert data["refresh_token"] == "refresh-token-1"
    assert data["email"] == "user@example.com"
    assert data["type"] == "codex"
    assert data["disabled"] is False
    assert data["last_refresh"].endswith("Z")

    api._persist_token_to_auth_dir("second@example.com", "access-token-2", {})
    assert (tmp_path / "auth_2.json").exists()
    second = json.loads((tmp_path / "auth_2.json").read_text())
    assert second["id_token"] == "access-token-2"
    assert second["expired"] == ""


def test_cli_proxy_save_failure_keeps_job_done(client, fake_oauth, monkeypatch):
    def boom(*args, **kwargs):
        raise PermissionError(
            "[Errno 1] Operation not permitted: '/Users/example/.cli-proxy-api'"
        )

    monkeypatch.setattr(api, "_persist_token_to_auth_dir", boom)
    response = client.post(
        "/api/token",
        json={"credentials": "a@example.com|pw", "save_to_proxy": True},
    )
    assert response.status_code == 202
    job = wait_job(client, response.json()["poll_url"])

    assert job["status"] == "done"
    assert job["token"] == "access-token-1"
    assert job["metadata"]["sub2api_account_id"] == 42
    assert "Operation not permitted" in job["metadata"]["cli_proxy_save_error"]


def test_sub2api_config_endpoint(client):
    body = client.get("/api/admin/sub2api/config").json()
    assert body["base"].startswith("http")
    assert body["has_admin_token"] is True
    assert "secret" not in json.dumps(body).lower()
    assert body["profile_dir"]
    assert not str(body["profile_dir"]).startswith(str(Path.home()))


def test_job_ttl_defaults_to_seven_days():
    if os.environ.get("JOB_TTL_SECONDS"):
        return
    assert api.JOB_TTL == 7 * 24 * 60 * 60


def test_sub2api_config_update_persists_and_hides_secrets(client, monkeypatch, tmp_path):
    cfg_path = tmp_path / "data" / "sub2api_config.json"
    monkeypatch.setattr(api, "SUB2API_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(api, "SUB2API_BASE", "https://old.example")
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "admin-old")
    monkeypatch.setattr(api, "SUB2API_ADMIN_EMAIL", "")
    monkeypatch.setattr(api, "SUB2API_ADMIN_PASSWORD", "")
    monkeypatch.setattr(api, "SUB2API_GROUP_NAME", "codex")
    monkeypatch.setattr(api, "SUB2API_REDIRECT_URI", "http://localhost:1455/auth/callback")
    monkeypatch.setattr(api, "SUB2API_SELECT_BUSINESS", True)
    monkeypatch.setattr(api, "SUB2API_PROFILE_DIR", "")
    monkeypatch.setattr(api, "SUB2API_HEADLESS", False)

    before = client.get("/api/admin/sub2api/config")
    assert before.status_code == 200
    assert before.json()["has_admin_token"] is True
    assert "admin-old" not in before.text

    updated = client.patch(
        "/api/admin/sub2api/config",
        json={
            "base": "https://new.example:8443/",
            "group_name": "统一分组",
            "admin_token": "admin-new",
            "admin_email": "admin@example.com",
            "admin_password": "super-secret-password",
            "redirect_uri": "http://localhost:1455/auth/callback",
            "select_business": False,
            "headless": True,
            "max_concurrent": 4,
            "account_concurrency": 10,
            "account_priority": 1,
            "account_write_mode": "replace",
            "profile_dir": "/tmp/c2t-profiles",
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["base"] == "https://new.example:8443"
    assert body["group_name"] == "统一分组"
    assert body["admin_email"] == "admin@example.com"
    assert body["has_admin_token"] is True
    assert body["has_admin_password"] is True
    assert body["has_admin_credentials"] is True
    assert body["select_business"] is False
    assert body["headless"] is True
    assert body["max_concurrent"] == 4
    assert body["account_concurrency"] == 10
    assert body["account_priority"] == 1
    assert body["account_write_mode"] == "replace"
    assert body["profile_dir"] == "/tmp/c2t-profiles"
    assert "admin-new" not in updated.text
    assert "super-secret-password" not in updated.text
    assert api.SUB2API_BASE == "https://new.example:8443"
    assert client.get("/api/health").json()["sub2api_base"] == "https://new.example:8443"

    saved = json.loads(cfg_path.read_text())
    assert saved["base"] == "https://new.example:8443"
    assert saved["admin_token"] == "admin-new"
    assert saved["admin_password"] == "super-secret-password"
    assert saved["group_name"] == "统一分组"
    assert stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o600

    # Blank secrets keep the previously saved values.
    kept = client.put(
        "/api/admin/sub2api/config",
        json={"admin_token": "", "admin_password": "", "group_name": "统一分组"},
    )
    assert kept.status_code == 200
    assert kept.json()["has_admin_token"] is True
    assert kept.json()["has_admin_password"] is True
    assert api.SUB2API_ADMIN_TOKEN == "admin-new"
    assert api.SUB2API_ADMIN_PASSWORD == "super-secret-password"

    # Explicit clear flags remove them.
    cleared = client.patch(
        "/api/admin/sub2api/config",
        json={"clear_admin_token": True, "clear_admin_password": True},
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_admin_token"] is False
    assert cleared.json()["has_admin_password"] is False
    assert api.SUB2API_ADMIN_TOKEN == ""
    assert api.SUB2API_ADMIN_PASSWORD == ""

    # Invalid values are rejected without changing the current config.
    bad = client.patch(
        "/api/admin/sub2api/config",
        json={"base": "ftp://wrong", "group_name": "X"},
    )
    assert bad.status_code == 422
    assert api.SUB2API_BASE == "https://new.example:8443"
    assert api.SUB2API_GROUP_NAME == "统一分组"


def test_sub2api_groups_endpoint_reports_default_availability(client, monkeypatch):
    class FakeSub2APIClient:
        def __init__(self, base, token):
            self.base = base
            self.token = token

        def list_groups(self):
            return [
                {"id": 3, "name": "ITO", "platform": "openai", "status": "active"},
                {"id": 5, "name": "其他", "platform": "openai", "status": "active"},
                {"id": 4, "name": "1", "platform": "anthropic", "status": "active"},
                {"id": 99, "name": "gone", "platform": "openai", "status": "disabled"},
            ]

    monkeypatch.setattr(api, "Sub2APIClient", FakeSub2APIClient)
    monkeypatch.setattr(api, "SUB2API_GROUP_NAME", "codex")

    body = client.get("/api/admin/sub2api/groups").json()
    assert body["default_group"] == "codex"
    assert body["default_available"] is False
    assert [g["name"] for g in body["groups"]] == ["ITO", "其他", "1", "gone"]

    monkeypatch.setattr(api, "SUB2API_GROUP_NAME", "ito")
    body = client.get("/api/admin/sub2api/groups").json()
    assert body["default_available"] is True


def test_sub2api_groups_endpoint_requires_configuration(client, monkeypatch):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "")
    response = client.get("/api/admin/sub2api/groups")
    assert response.status_code == 503


def test_sub2api_probe_reports_reachability(client, monkeypatch):
    class FakeSub2APIClient:
        def __init__(self, base, token):
            self.base = base
            self.token = token

        def list_groups(self):
            return [
                {"id": 3, "name": "ITO", "platform": "openai", "status": "active"},
            ]

    monkeypatch.setattr(api, "Sub2APIClient", FakeSub2APIClient)
    monkeypatch.setattr(api, "SUB2API_GROUP_NAME", "ITO")
    body = client.post("/api/admin/sub2api/probe").json()
    assert body["ok"] is True
    assert body["reachable"] is True
    assert body["authenticated"] is True
    assert body["group_count"] == 1
    assert body["default_available"] is True
    assert "admin_token" not in body
    assert "admin_password" not in body


def test_sub2api_probe_reports_unconfigured_and_failures(client, monkeypatch):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "")
    monkeypatch.setattr(api, "SUB2API_ADMIN_EMAIL", "")
    monkeypatch.setattr(api, "SUB2API_ADMIN_PASSWORD", "")
    body = client.post("/api/admin/sub2api/probe").json()
    assert body["ok"] is False
    assert body["configured"] is False

    class BoomClient:
        def __init__(self, base, token):
            pass

        def list_groups(self):
            raise RuntimeError("sub2api request failed (GET /api/v1/admin/groups/all): timeout")

    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "admin-test")
    monkeypatch.setattr(api, "Sub2APIClient", BoomClient)
    body = client.post("/api/admin/sub2api/probe").json()
    assert body["ok"] is False
    assert body["reachable"] is False
    assert "timeout" in (body.get("error") or "")


def test_login_logs_are_global_and_filterable(client, fake_oauth):
    first = client.post("/api/token", json={"credentials": "a@example.com|pw"})
    second = client.post("/api/token", json={"credentials": "b@example.com|pw"})
    wait_job(client, first.json()["poll_url"])
    wait_job(client, second.json()["poll_url"])

    all_logs = client.get("/api/admin/logs").json()["logs"]
    emails = {row["email"] for row in all_logs}
    assert {"a@example.com", "b@example.com"} <= emails
    assert all("password" not in json.dumps(row).lower() for row in all_logs)

    saved_id = SavedAccountStore.account_id("a@example.com")
    only_a = client.get(f"/api/admin/logs?account_id={saved_id}").json()["logs"]
    assert only_a
    assert {row["email"] for row in only_a} == {"a@example.com"}
    account_logs = client.get(f"/api/admin/saved-accounts/{saved_id}/logs").json()
    assert account_logs["id"] == saved_id
    assert {row["email"] for row in account_logs["logs"]} == {"a@example.com"}


def test_login_log_screenshot_is_served_without_page_secrets(client):
    png = b"\x89PNG\r\n\x1a\npage"
    entry = api.LOGIN_LOG_STORE.append(
        email="a@example.com",
        account_id="acct-aaa",
        job_id="job-1",
        step="page",
        message="Check your authenticator app",
        level="error",
        page_url="https://auth.openai.com/mfa-challenge/abc?code=secret",
        page_title="Check your authenticator app",
        page_text="Incorrect code",
        screenshot_png=png,
    )
    logs = client.get("/api/admin/logs").json()["logs"]
    row = next(item for item in logs if item["id"] == entry["id"])
    assert row["screenshot"] == entry["id"]
    assert "secret" not in json.dumps(row)
    assert "screenshot_png" not in row
    image = client.get(f"/api/admin/logs/{entry['id']}/screenshot")
    assert image.status_code == 200
    assert image.content == png
    assert image.headers["content-type"].startswith("image/png")
    missing = client.get("/api/admin/logs/not-an-id/screenshot")
    assert missing.status_code == 404


def test_max_concurrent_can_be_updated(client, monkeypatch, tmp_path):
    cfg_path = tmp_path / "data" / "sub2api_config.json"
    monkeypatch.setattr(api, "SUB2API_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(api, "MAX_CONCURRENT", 3)
    response = client.patch("/api/admin/sub2api/config", json={"max_concurrent": 5})
    assert response.status_code == 200
    assert response.json()["max_concurrent"] == 5
    assert api.MAX_CONCURRENT == 5
    assert api._limiter.limit == 5
    assert client.get("/api/health").json()["max_concurrent_browsers"] == 5
    too_high = client.patch("/api/admin/sub2api/config", json={"max_concurrent": 99})
    assert too_high.json()["max_concurrent"] == 10


def test_batch_jobs_run_concurrently(client, monkeypatch):
    import asyncio
    import threading

    current = 0
    peak = 0
    lock = threading.Lock()

    async def slow(**kwargs):
        nonlocal current, peak
        with lock:
            current += 1
            peak = max(peak, current)
        await asyncio.sleep(0.12)
        with lock:
            current -= 1
        return "access-token-1", {
            "access_token": "access-token-1",
            "email": kwargs["email"],
            "sub2api_account_id": 42,
            "sub2api_group_id": 3,
            "sub2api_group_name": "ITO",
        }

    monkeypatch.setattr(api, "get_chatgpt_token_oauth", slow)
    api._limiter.limit = 2
    response = client.post(
        "/api/token/batch",
        json={"credentials": "a@example.com|pw\nb@example.com|pw\nc@example.com|pw"},
    )
    assert response.status_code == 202
    for job in response.json()["jobs"]:
        wait_job(client, job["poll_url"], timeout=3.0)
    assert peak >= 2


def _dead_probe(*_args, **_kwargs):
    return {
        "status": "dead",
        "message": "HTTP 401",
        "http_status": 401,
        "latency_ms": 12,
        "checked_at": "2026-12-30T08:00:00Z",
        "checked_at_ts": time.time(),
        "token_expired": True,
        "email": None,
    }


def _seed_logged_in_account(client, fake_oauth):
    response = client.post("/api/token", json={"credentials": "user@example.com|pw"})
    job = wait_job(client, response.json()["poll_url"])
    assert job["status"] == "done"
    return job["saved_id"]


def test_auto_probe_config_can_be_updated(client, monkeypatch, tmp_path):
    cfg_path = tmp_path / "data" / "sub2api_config.json"
    monkeypatch.setattr(api, "SUB2API_CONFIG_PATH", cfg_path)
    response = client.patch(
        "/api/admin/sub2api/config",
        json={
            "auto_probe_enabled": True,
            "auto_probe_min_seconds": 120,
            "auto_probe_max_seconds": 90,
            "auto_relogin_max_retries": 4,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["auto_probe_enabled"] is True
    assert body["auto_probe_min_seconds"] == 120
    assert body["auto_probe_max_seconds"] == 120
    assert body["auto_relogin_max_retries"] == 4
    saved = json.loads(cfg_path.read_text())
    assert saved["auto_probe_enabled"] is True
    assert saved["auto_relogin_max_retries"] == 4
    monkeypatch.setattr(api, "AUTO_PROBE_ENABLED", False)


def test_auto_probe_status_and_manual_run(client, fake_oauth, monkeypatch):
    saved_id = _seed_logged_in_account(client, fake_oauth)
    api.SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() - 1)
    monkeypatch.setattr(api, "probe_access_token", _dead_probe)
    monkeypatch.setattr(api, "AUTO_PROBE_ENABLED", True)

    status = client.get("/api/admin/auto-probe")
    assert status.status_code == 200
    assert status.json()["enabled"] is True
    assert "password" not in status.text

    ran = client.post("/api/admin/auto-probe/run")
    assert ran.status_code == 200
    body = ran.json()
    assert body["probed_count"] >= 1
    jobs = client.get("/api/jobs").json()
    auto_jobs = [job for job in jobs if job.get("source") == "auto_relogin"]
    assert auto_jobs
    wait_job(client, f"/api/job/{auto_jobs[-1]['job_id']}")
    monkeypatch.setattr(api, "AUTO_PROBE_ENABLED", False)

    paused = client.post("/api/admin/auto-probe/run")
    assert paused.status_code == 409


def test_auto_probe_relogs_dead_account(client, fake_oauth, monkeypatch):
    saved_id = _seed_logged_in_account(client, fake_oauth)
    api.SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() - 1)
    monkeypatch.setattr(api, "probe_access_token", _dead_probe)
    monkeypatch.setattr(api, "AUTO_RELOGIN_MAX_RETRIES", 3)

    client.portal.call(api._auto_probe_due_accounts)

    jobs = client.get("/api/jobs").json()
    queued = [job for job in jobs if job.get("email") == "user@example.com"]
    assert len(queued) >= 2
    wait_job(client, f"/api/job/{queued[-1]['job_id']}")
    assert queued[-1]["source"] == "auto_relogin"
    assert len(fake_oauth) >= 2
    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert listing[0]["login_status"] == "success"
    assert listing[0]["auto_relogin_attempts"] == 0
    assert listing[0]["auto_relogin_blocked"] == ""


def test_auto_probe_skips_banned_and_exhausted_accounts(client, fake_oauth, monkeypatch):
    saved_id = _seed_logged_in_account(client, fake_oauth)
    api.SAVED_ACCOUNTS_STORE.mark_login_failed(
        "user@example.com",
        "job-banned",
        "OpenAI account has been deleted or deactivated",
    )
    api.SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() - 1)
    probe_calls = []

    def counting_probe(*args, **kwargs):
        probe_calls.append(1)
        return _dead_probe(*args, **kwargs)

    monkeypatch.setattr(api, "probe_access_token", counting_probe)
    before = len(fake_oauth)

    client.portal.call(api._auto_probe_due_accounts)

    assert len(fake_oauth) == before
    assert probe_calls == []
    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert listing[0]["login_banned"] is True
    assert listing[0]["auto_relogin_blocked"] == "banned"

    api.SAVED_ACCOUNTS_STORE.mark_login_failed(
        "user@example.com", "job-timeout", "Login timed out"
    )
    for _ in range(3):
        api.SAVED_ACCOUNTS_STORE.bump_auto_relogin(saved_id)
    api.SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() - 1)
    monkeypatch.setattr(api, "AUTO_RELOGIN_MAX_RETRIES", 3)

    client.portal.call(api._auto_probe_due_accounts)

    assert len(fake_oauth) == before
    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert listing[0]["auto_relogin_blocked"] == "retries"

    api.SAVED_ACCOUNTS_STORE.mark_login_failed(
        "user@example.com",
        "job-email-code",
        "OpenAI requires an email verification code",
    )
    api.SAVED_ACCOUNTS_STORE.set_next_probe_at(saved_id, time.time() - 1)

    client.portal.call(api._auto_probe_due_accounts)

    assert len(fake_oauth) == before
    listing = client.get("/api/admin/saved-accounts").json()["accounts"]
    assert listing[0]["auto_relogin_blocked"] == "email_code"


def test_jobs_survive_store_reload(client, fake_oauth):
    response = client.post("/api/token", json={"credentials": "user@example.com|pw"})
    job_id = response.json()["job_id"]
    wait_job(client, f"/api/job/{job_id}")

    api._jobs.clear()
    api._restore_jobs()
    listing = client.get("/api/jobs").json()
    assert any(item["job_id"] == job_id for item in listing)
    restored = client.get(f"/api/job/{job_id}").json()
    assert restored["status"] == "done"
