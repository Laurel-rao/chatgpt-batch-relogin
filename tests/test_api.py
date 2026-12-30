"""API-level tests with the OAuth browser flow mocked out."""

import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

import api
from account_store import SavedAccountStore


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "admin-test")
    monkeypatch.setattr(api, "SUB2API_ADMIN_EMAIL", "")
    monkeypatch.setattr(api, "SUB2API_ADMIN_PASSWORD", "")
    monkeypatch.setattr(
        api,
        "SAVED_ACCOUNTS_STORE",
        SavedAccountStore(tmp_path / "saved_accounts"),
    )
    return TestClient(api.app)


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


def test_health_reports_sub2api_config(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["sub2api_configured"] is True


def test_submit_token_runs_oauth_and_returns_metadata(client, fake_oauth):
    response = client.post(
        "/token",
        json={
            "credentials": "user@example.com----pw----TOTP",
            "save_to_proxy": False,
            "sub2api_group": "ITO",
        },
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]

    job = client.get(f"/job/{job_id}").json()
    assert job["status"] == "done"
    assert job["token"] == "access-token-1"
    assert job["metadata"]["sub2api_account_id"] == 42

    assert len(fake_oauth) == 1
    kwargs = fake_oauth[0]
    assert kwargs["email"] == "user@example.com"
    assert kwargs["password"] == "pw"
    assert kwargs["totp_secret"] == "TOTP"
    assert kwargs["sub2api_group_name"] == "ITO"


def test_submit_token_without_2fa_works(client, fake_oauth):
    response = client.post("/token", json={"email": "u@example.com", "password": "pw"})
    assert response.status_code == 202
    job = client.get(response.json()["poll_url"]).json()
    assert job["status"] == "done"
    assert fake_oauth[0]["totp_secret"] is None


def test_submit_token_rejects_missing_password(client):
    response = client.post("/token", json={"credentials": "user@example.com----"})
    assert response.status_code == 422
    response = client.post("/token", json={"credentials": "no-delimiter"})
    assert response.status_code == 422


def test_missing_sub2api_config_fails_job(client, monkeypatch, fake_oauth):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "")
    response = client.post("/token", json={"credentials": "a@example.com|pw"})
    assert response.status_code == 202
    job = client.get(response.json()["poll_url"]).json()
    assert job["status"] == "failed"
    assert "not configured" in job["error"]
    assert fake_oauth == []


def test_batch_token_submits_all_lines(client, fake_oauth):
    response = client.post(
        "/token/batch",
        json={
            "credentials": "a@example.com----pw----T\nb@example.com|pw2\n\n",
            "save_to_proxy": False,
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["count"] == 2
    statuses = [client.get(j["poll_url"]).json()["status"] for j in body["jobs"]]
    assert statuses == ["done", "done"]
    assert {c["email"] for c in fake_oauth} == {"a@example.com", "b@example.com"}


def test_batch_token_reports_invalid_line(client, fake_oauth):
    response = client.post(
        "/token/batch",
        json={"credentials": "a@example.com----pw\nnot-a-credential"},
    )
    assert response.status_code == 422
    assert "Line 2" in response.json()["detail"]


def test_batch_token_accounts_list(client, fake_oauth):
    response = client.post(
        "/token/batch",
        json={"accounts": [{"email": "a@example.com", "password": "pw"}]},
    )
    assert response.status_code == 202
    assert response.json()["count"] == 1


def test_successful_job_is_saved_and_exportable(client, fake_oauth):
    response = client.post(
        "/token",
        json={"credentials": "user@example.com|pw"},
    )
    job = client.get(response.json()["poll_url"]).json()
    assert job["status"] == "done"
    saved_id = job["saved_id"]
    assert saved_id == SavedAccountStore.account_id("user@example.com")
    assert job["metadata"]["saved_id"] == saved_id

    listing = client.get("/admin/saved-accounts").json()["accounts"]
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

    export = client.get(f"/admin/saved-accounts/{saved_id}/export").json()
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
    assert "exported_at" in export

    saved_creds = client.get(f"/admin/saved-accounts/{saved_id}/credentials").json()
    assert saved_creds["email"] == "user@example.com"
    assert saved_creds["password"] == "pw"
    assert saved_creds["totp_secret"] == ""
    assert saved_creds["credentials_line"] == "user@example.com----pw"

    assert client.delete(f"/admin/saved-accounts/{saved_id}").status_code == 200
    assert client.get("/admin/saved-accounts").json()["accounts"] == []
    assert client.get(f"/admin/saved-accounts/{saved_id}/export").status_code == 404


def test_missing_saved_account_returns_404(client):
    assert client.get("/admin/saved-accounts/nope/export").status_code == 404
    assert client.delete("/admin/saved-accounts/nope").status_code == 404
    assert client.get("/admin/saved-accounts/nope/credentials").status_code == 404
    assert client.post("/admin/saved-accounts/nope/probe").status_code == 404


def test_failed_login_still_saves_original_credentials(client, monkeypatch):
    async def failing(**kwargs):
        raise RuntimeError("TOTP was rejected")

    monkeypatch.setattr(api, "get_chatgpt_token_oauth", failing)
    response = client.post(
        "/token",
        json={"credentials": "bad@example.com----pw----SECRET"},
    )
    assert response.status_code == 202
    job = client.get(response.json()["poll_url"]).json()
    assert job["status"] == "failed"
    assert job["error"] == "TOTP was rejected"

    listing = client.get("/admin/saved-accounts").json()["accounts"]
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
        f"/admin/saved-accounts/{account['id']}/credentials"
    ).json()
    assert creds["credentials_line"] == "bad@example.com----pw----SECRET"


def test_probe_endpoint_and_summary(client, fake_oauth, monkeypatch):
    response = client.post("/token", json={"credentials": "user@example.com|pw"})
    saved_id = client.get(response.json()["poll_url"]).json()["saved_id"]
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
    probed = client.post(f"/admin/saved-accounts/{saved_id}/probe")
    assert probed.status_code == 200
    assert probed.json()["probe"]["status"] == "alive"
    assert seen == {"token": "access-token-1", "expires_at": 1700000000}

    listing = client.get("/admin/saved-accounts").json()["accounts"][0]
    assert listing["probe"]["status"] == "alive"
    assert listing["probe"]["latency_ms"] == 123
    assert listing["probe"]["checked_at"] == "2026-12-30T05:00:00Z"


def test_probe_all_endpoint(client, fake_oauth, monkeypatch):
    response = client.post(
        "/token/batch",
        json={"credentials": "a@example.com|pw\nb@example.com|pw"},
    )
    assert response.status_code == 202
    assert len(response.json()["jobs"]) == 2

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
    result = client.post("/admin/saved-accounts/probe-all")
    assert result.status_code == 200
    results = result.json()["results"]
    assert len(results) == 2
    assert all(r["probe"]["status"] == "dead" for r in results)
    listing = client.get("/admin/saved-accounts").json()["accounts"]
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
        "/token",
        json={"credentials": "a@example.com|pw", "save_to_proxy": True},
    )
    assert response.status_code == 202
    job = client.get(response.json()["poll_url"]).json()

    assert job["status"] == "done"
    assert job["token"] == "access-token-1"
    assert job["metadata"]["sub2api_account_id"] == 42
    assert "Operation not permitted" in job["metadata"]["cli_proxy_save_error"]


def test_sub2api_config_endpoint(client):
    body = client.get("/admin/sub2api/config").json()
    assert body["base"].startswith("http")
    assert body["has_admin_token"] is True
    assert "secret" not in json.dumps(body).lower()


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

    before = client.get("/admin/sub2api/config")
    assert before.status_code == 200
    assert before.json()["has_admin_token"] is True
    assert "admin-old" not in before.text

    updated = client.patch(
        "/admin/sub2api/config",
        json={
            "base": "https://new.example:8443/",
            "group_name": "统一分组",
            "admin_token": "admin-new",
            "admin_email": "admin@example.com",
            "admin_password": "super-secret-password",
            "redirect_uri": "http://localhost:1455/auth/callback",
            "select_business": False,
            "headless": True,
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
    assert body["profile_dir"] == "/tmp/c2t-profiles"
    assert "admin-new" not in updated.text
    assert "super-secret-password" not in updated.text
    assert api.SUB2API_BASE == "https://new.example:8443"
    assert client.get("/health").json()["sub2api_base"] == "https://new.example:8443"

    saved = json.loads(cfg_path.read_text())
    assert saved["base"] == "https://new.example:8443"
    assert saved["admin_token"] == "admin-new"
    assert saved["admin_password"] == "super-secret-password"
    assert saved["group_name"] == "统一分组"
    assert stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o600

    # Blank secrets keep the previously saved values.
    kept = client.put(
        "/admin/sub2api/config",
        json={"admin_token": "", "admin_password": "", "group_name": "统一分组"},
    )
    assert kept.status_code == 200
    assert kept.json()["has_admin_token"] is True
    assert kept.json()["has_admin_password"] is True
    assert api.SUB2API_ADMIN_TOKEN == "admin-new"
    assert api.SUB2API_ADMIN_PASSWORD == "super-secret-password"

    # Explicit clear flags remove them.
    cleared = client.patch(
        "/admin/sub2api/config",
        json={"clear_admin_token": True, "clear_admin_password": True},
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_admin_token"] is False
    assert cleared.json()["has_admin_password"] is False
    assert api.SUB2API_ADMIN_TOKEN == ""
    assert api.SUB2API_ADMIN_PASSWORD == ""

    # Invalid values are rejected without changing the current config.
    bad = client.patch(
        "/admin/sub2api/config",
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

    body = client.get("/admin/sub2api/groups").json()
    assert body["default_group"] == "codex"
    assert body["default_available"] is False
    assert [g["name"] for g in body["groups"]] == ["ITO", "其他", "1", "gone"]

    monkeypatch.setattr(api, "SUB2API_GROUP_NAME", "ito")
    body = client.get("/admin/sub2api/groups").json()
    assert body["default_available"] is True


def test_sub2api_groups_endpoint_requires_configuration(client, monkeypatch):
    monkeypatch.setattr(api, "SUB2API_ADMIN_TOKEN", "")
    response = client.get("/admin/sub2api/groups")
    assert response.status_code == 503
