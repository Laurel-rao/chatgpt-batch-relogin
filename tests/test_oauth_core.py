"""Tests for the sub2api HTTP client and OAuth helpers (no browser needed)."""

import pytest

from oauth_core import (
    CallbackWatcher,
    Sub2APIClient,
    Sub2APIError,
    build_account_credentials,
    parse_callback,
)


class FakeResponse:
    def __init__(self, payload, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = text or ""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "json": json, "timeout": timeout})
        return self.responses.pop(0)


def client_with(responses, token=""):
    client = Sub2APIClient("https://sub2api.example/", token)
    client.session = FakeSession(responses)
    return client


def envelope(data):
    return {"code": 0, "message": "success", "data": data}


def test_admin_api_key_uses_x_api_key_header():
    client = Sub2APIClient("https://sub2api.example", "admin-abc123")
    assert client.base == "https://sub2api.example"
    assert client.session.headers["x-api-key"] == "admin-abc123"
    assert "Authorization" not in client.session.headers


def test_scoped_admin_key_uses_x_api_key_header():
    client = Sub2APIClient("https://sub2api.example", "adm_sc_xyz")
    assert client.session.headers["x-api-key"] == "adm_sc_xyz"


def test_jwt_uses_bearer_header():
    client = Sub2APIClient("https://sub2api.example", "eyJhbGciOi.jwt.token")
    assert client.session.headers["Authorization"] == "Bearer eyJhbGciOi.jwt.token"
    assert "x-api-key" not in client.session.headers


def test_set_token_clears_previous_header():
    client = Sub2APIClient("https://sub2api.example", "admin-abc123")
    client.set_token("jwt-token")
    assert "Authorization" in client.session.headers
    assert "x-api-key" not in client.session.headers
    client.set_token("admin-again")
    assert "x-api-key" in client.session.headers
    assert "Authorization" not in client.session.headers


def test_unwrap_returns_data_and_raises_on_error_code():
    assert Sub2APIClient._unwrap(envelope({"x": 1})) == {"x": 1}
    with pytest.raises(Sub2APIError, match="bad request"):
        Sub2APIClient._unwrap({"code": 400, "message": "bad request"})


def test_plain_payload_passes_through():
    assert Sub2APIClient._unwrap({"auth_url": "x"}) == {"auth_url": "x"}


def test_generate_auth_url_payload_and_session_id():
    client = client_with([
        FakeResponse(envelope({
            "auth_url": "https://auth.openai.com/oauth/authorize?state=abc&x=1",
            "session_id": "sess-1",
        }))
    ])
    gen = client.generate_auth_url("http://localhost:1455/auth/callback")

    assert gen["auth_url"].startswith("https://auth.openai.com/oauth/authorize")
    assert gen["session_id"] == "sess-1"
    call = client.session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://sub2api.example/api/v1/admin/openai/generate-auth-url"
    assert call["json"] == {"redirect_uri": "http://localhost:1455/auth/callback"}


def test_generate_auth_url_requires_session_id():
    client = client_with([
        FakeResponse(envelope({"auth_url": "https://auth.openai.com/oauth/authorize?x=1"}))
    ])
    with pytest.raises(Sub2APIError, match="session_id"):
        client.generate_auth_url("http://localhost:1455/auth/callback")


def test_exchange_code_sends_session_id_and_parses_tokens():
    client = client_with([
        FakeResponse(envelope({
            "access_token": "at-1",
            "refresh_token": "rt-1",
            "id_token": "it-1",
            "expires_at": 1700000000,
            "email": "user@example.com",
            "chatgpt_account_id": "acct-1",
        }))
    ])
    info = client.exchange_code(
        "sess-1", "code-1", "state-1", "http://localhost:1455/auth/callback"
    )

    assert info["access_token"] == "at-1"
    call = client.session.calls[0]
    assert call["url"] == "https://sub2api.example/api/v1/admin/openai/exchange-code"
    assert call["json"] == {
        "session_id": "sess-1",
        "code": "code-1",
        "state": "state-1",
        "redirect_uri": "http://localhost:1455/auth/callback",
    }


def test_exchange_code_requires_access_token():
    client = client_with([FakeResponse(envelope({"refresh_token": "rt"}))])
    with pytest.raises(Sub2APIError, match="no access_token"):
        client.exchange_code("s", "c", "st")


def test_http_error_includes_backend_message():
    client = client_with([
        FakeResponse({"code": 400, "message": "session not found or expired"}, status=400)
    ])
    with pytest.raises(Sub2APIError, match="session not found or expired"):
        client.exchange_code("s", "c", "st")


def test_build_account_credentials_mirrors_backend():
    creds = build_account_credentials({
        "access_token": "at",
        "OAUTH_ONLY": "ignored",
        "expires_at": 1700000000,
        "refresh_token": "rt",
        "id_token": "it",
        "email": "user@example.com",
        "chatgpt_account_id": "acct",
        "chatgpt_user_id": "uid",
        "organization_id": "org",
        "plan_type": "plus",
        "subscription_expires_at": "2027-01-01T00:00:00Z",
        "client_id": "client",
    })
    assert creds == {
        "access_token": "at",
        "expires_at": "2023-11-14T22:13:20Z",
        "refresh_token": "rt",
        "id_token": "it",
        "email": "user@example.com",
        "chatgpt_account_id": "acct",
        "chatgpt_user_id": "uid",
        "organization_id": "org",
        "plan_type": "plus",
        "subscription_expires_at": "2027-01-01T00:00:00Z",
        "client_id": "client",
    }


def test_build_account_credentials_skips_empty_values():
    creds = build_account_credentials({"access_token": "at", "refresh_token": "", "id_token": None})
    assert creds == {"access_token": "at"}


def test_create_account_payload_and_group_binding():
    client = client_with([
        FakeResponse(envelope({"id": 42, "name": "user@example.com", "platform": "openai"}))
    ])
    account = client.create_account(
        {"access_token": "at", "email": "user@example.com", "expires_at": 1700000000},
        group_id=3,
    )

    assert account["id"] == 42
    call = client.session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://sub2api.example/api/v1/admin/accounts"
    assert call["json"]["name"] == "user@example.com"
    assert call["json"]["platform"] == "openai"
    assert call["json"]["type"] == "oauth"
    assert call["json"]["group_ids"] == [3]
    assert call["json"]["credentials"]["access_token"] == "at"
    assert call["json"]["credentials"]["expires_at"] == "2023-11-14T22:13:20Z"


def test_get_group_id_is_case_insensitive_and_lists_groups_on_error():
    groups = [{"id": 3, "name": "ITO"}, {"id": 5, "name": "其他"}]
    client = client_with([
        FakeResponse(envelope(groups)),
        FakeResponse(envelope(groups)),
    ])
    assert client.get_group_id("ito") == 3
    with pytest.raises(Sub2APIError, match="ITO, 其他"):
        client.get_group_id("codex")


def test_login_sets_jwt_and_returns_token():
    client = client_with([
        FakeResponse(envelope({"access_token": "jwt-login-token", "expires_in": 3600}))
    ])
    token = client.login("admin@example.com", "secret")

    assert token == "jwt-login-token"
    assert client.session.headers.get("Authorization") == "Bearer jwt-login-token"
    call = client.session.calls[0]
    assert call["url"] == "https://sub2api.example/api/v1/auth/login"
    assert call["json"] == {"email": "admin@example.com", "password": "secret"}


def test_parse_callback():
    parsed = parse_callback(
        "http://localhost:1455/auth/callback?code=abc%2F123&state=st-1"
    )
    assert parsed == {"code": "abc/123", "state": "st-1", "error": None}
    assert parse_callback("http://localhost:1455/auth/callback?error=access_denied")["error"] == "access_denied"


def test_callback_watcher_captures_only_matching_callbacks():
    watcher = CallbackWatcher("http://localhost:1455/auth/callback")
    watcher.capture("http://localhost:1455/other?code=x")
    watcher.capture("http://localhost:1455/auth/callback")
    watcher.capture("https://evil.example/?code=x")
    assert watcher.url is None

    callback = "http://localhost:1455/auth/callback?code=abc&state=st-1"
    watcher.capture(callback)
    assert watcher.url == callback
    # First callback wins.
    watcher.capture("http://localhost:1455/auth/callback?code=second&state=st-1")
    assert watcher.url == callback

    error_watcher = CallbackWatcher("http://localhost:1455/auth/callback")
    error_watcher.capture("http://localhost:1455/auth/callback?error=access_denied")
    assert error_watcher.url.endswith("error=access_denied")


def test_network_error_is_wrapped():
    client = Sub2APIClient("https://sub2api.example", "admin-abc")

    class Boom:
        def request(self, *a, **k):
            raise __import__("requests").RequestException("connection refused")

    client.session = Boom()
    with pytest.raises(Sub2APIError, match="connection refused"):
        client.get_group_id("ito")
