"""Auth and path-prefix tests for the admin API."""

import pytest
from fastapi.testclient import TestClient

import api
from account_store import SavedAccountStore
from auth import AdminAuth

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
    from job_store import JobStore

    monkeypatch.setattr(api, "JOB_STORE", JobStore(tmp_path / "jobs.json"))
    install_test_auth(monkeypatch, tmp_path)
    with TestClient(api.app) as test_client:
        yield test_client


def login(client, username=TEST_ADMIN_USERNAME, password=TEST_ADMIN_PASSWORD):
    return client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )


def test_unauthenticated_protected_routes_return_401(client):
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/admin/config").status_code == 401
    assert client.get("/api/admin/logs/abc/screenshot").status_code == 401


def test_health_is_public(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_admin_ui_is_public(client):
    response = client.get("/admin")
    assert response.status_code == 200


def test_bad_login_returns_401(client):
    response = login(client, password="wrong-password")
    assert response.status_code == 401
    assert client.get("/api/jobs").status_code == 401


def test_good_login_then_jobs_ok(client):
    response = login(client)
    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["username"] == TEST_ADMIN_USERNAME
    assert body["csrf_token"]
    assert "c2t_session" in response.cookies

    session = client.get("/api/auth/session")
    assert session.status_code == 200
    session_body = session.json()
    assert session_body["authenticated"] is True
    assert session_body["username"] == TEST_ADMIN_USERNAME
    assert session_body["csrf_token"]

    jobs = client.get("/api/jobs")
    assert jobs.status_code == 200


def test_cookie_post_without_csrf_is_403(client):
    login_response = login(client)
    assert login_response.status_code == 200
    response = client.post(
        "/api/token",
        json={"email": "u@example.com", "password": "pw"},
    )
    assert response.status_code == 403


def test_api_token_can_post_without_csrf(client):
    bearer = client.post(
        "/api/token",
        json={"email": "u@example.com"},
        headers={"Authorization": f"Bearer {TEST_API_TOKEN}"},
    )
    assert bearer.status_code not in (401, 403)
    assert bearer.status_code == 422

    api_key = client.post(
        "/api/token",
        json={"email": "u@example.com"},
        headers={"X-API-Key": TEST_API_TOKEN},
    )
    assert api_key.status_code not in (401, 403)
    assert api_key.status_code == 422


def test_logout_then_protected_route_401(client):
    login_response = login(client)
    assert login_response.status_code == 200
    csrf_token = login_response.json()["csrf_token"]
    assert client.get("/api/jobs").status_code == 200

    logout = client.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": csrf_token},
    )
    assert logout.status_code == 200
    assert client.get("/api/jobs").status_code == 401


def test_legacy_jobs_and_config_paths_are_404(client):
    assert client.get("/jobs").status_code == 404
    assert client.get("/admin/config").status_code == 404


def test_fresh_install_requires_setup(monkeypatch, tmp_path):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.setattr(api, "AUTO_PROBE_ENABLED", False)
    monkeypatch.setattr(
        api,
        "AUTH",
        AdminAuth(
            store_path=tmp_path / "admin_auth.json",
            username="admin",
            announce=False,
        ),
    )
    with TestClient(api.app) as fresh:
        session = fresh.get("/api/auth/session")
        assert session.status_code == 200
        assert session.json()["setup_required"] is True
        assert session.json()["authenticated"] is False

        blocked = fresh.post(
            "/api/auth/login",
            json={"username": "admin", "password": "whatever1"},
        )
        assert blocked.status_code == 409

        mismatch = fresh.post(
            "/api/auth/setup",
            json={
                "username": "admin",
                "password": "setup-pass-1",
                "confirm_password": "setup-pass-2",
            },
        )
        assert mismatch.status_code == 422

        setup = fresh.post(
            "/api/auth/setup",
            json={
                "username": "admin",
                "password": "setup-pass-1",
                "confirm_password": "setup-pass-1",
            },
        )
        assert setup.status_code == 200
        body = setup.json()
        assert body["authenticated"] is True
        assert body["setup_required"] is False
        assert "c2t_session" in setup.cookies
        assert fresh.get("/api/jobs").status_code == 200

        again = fresh.post(
            "/api/auth/setup",
            json={
                "username": "admin",
                "password": "another-pass",
                "confirm_password": "another-pass",
            },
        )
        assert again.status_code == 409

        stored = (tmp_path / "admin_auth.json").read_text()
        assert "setup-pass-1" not in stored
        assert "api_token" in stored
