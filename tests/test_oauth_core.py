"""Tests for the sub2api HTTP client and OAuth helpers (no browser needed)."""

import pytest

from oauth_core import (
    CallbackWatcher,
    Sub2APIClient,
    Sub2APIError,
    build_account_credentials,
    chrome_user_agent_without_headless,
    cloudflare_challenge_text,
    choose_workspace_label,
    identity_model_mapping,
    is_workspace_picker,
    login_block_reason,
    normalize_account_write_mode,
    parse_callback,
    sanitize_page_url,
    summarize_openai_page,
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

    def request(self, method, url, json=None, timeout=None, params=None):
        self.calls.append({
            "method": method,
            "url": url,
            "json": json,
            "timeout": timeout,
            "params": params,
        })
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
        FakeResponse(envelope({"id": 42, "name": "user@example.com", "platform": "openai", "concurrency": 10, "priority": 1})),
        FakeResponse(envelope([
            {"id": "gpt-6-sol", "object": "model"},
            {"id": "gpt-image-1"},
            {"id": "gpt-*"},
            " ",
        ])),
        FakeResponse(envelope({"id": 42, "name": "user@example.com", "concurrency": 10, "priority": 1, "load_factor": 10, "rate_multiplier": 1})),
    ])
    account = client.create_account(
        {"access_token": "at", "email": "user@example.com", "expires_at": 1700000000},
        group_id=3,
    )

    assert account["id"] == 42
    create_call, models_call, update_call = client.session.calls
    assert create_call["method"] == "POST"
    assert create_call["url"] == "https://sub2api.example/api/v1/admin/accounts"
    assert create_call["json"]["name"] == "user@example.com"
    assert create_call["json"]["platform"] == "openai"
    assert create_call["json"]["type"] == "oauth"
    assert create_call["json"]["group_ids"] == [3]
    assert create_call["json"]["concurrency"] == 10
    assert create_call["json"]["priority"] == 1
    assert create_call["json"]["rate_multiplier"] == 1
    assert create_call["json"]["load_factor"] == 10
    assert create_call["json"]["credentials"]["access_token"] == "at"
    assert create_call["json"]["credentials"]["expires_at"] == "2023-11-14T22:13:20Z"
    assert models_call["method"] == "GET"
    assert models_call["url"] == "https://sub2api.example/api/v1/admin/accounts/42/models"
    assert update_call["method"] == "PUT"
    assert update_call["json"]["credentials"]["model_mapping"] == {
        "gpt-6-sol": "gpt-6-sol",
        "gpt-image-1": "gpt-image-1",
    }
    assert account["credentials"]["model_mapping"]["gpt-6-sol"] == "gpt-6-sol"


def test_identity_model_mapping_keeps_exact_ids():
    assert identity_model_mapping([
        {"id": "gpt-6-sol"},
        {"id": "gpt-*"},
        {"name": "ignored"},
        "codex-auto-review",
    ]) == {"gpt-6-sol": "gpt-6-sol", "codex-auto-review": "codex-auto-review"}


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


def test_chrome_user_agent_without_headless_matches_headed_chrome():
    headed = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    )
    headless = headed.replace("Chrome/159.0.0.0", "HeadlessChrome/159.0.0.0")
    assert chrome_user_agent_without_headless(headless) == headed
    assert chrome_user_agent_without_headless(headed) == headed


def test_cloudflare_challenge_text_matches_current_interstitial():
    assert cloudflare_challenge_text(
        "Just a moment...",
        "auth.openai.com Performing security verification "
        "This website uses a security service to protect against malicious bots.",
    )
    assert cloudflare_challenge_text("", "Checking your browser before accessing")
    assert not cloudflare_challenge_text(
        "Welcome back - OpenAI",
        "Welcome back Email address Continue",
    )


def test_login_block_reason_detects_deleted_or_deactivated_account():
    reason = login_block_reason(
        "Authentication Error - OpenAI",
        "Authentication Error\n"
        "You do not have an account because it has been deleted or deactivated. "
        "If you believe this was an error, please contact us through our help "
        "center at help.openai.com.\n"
        "Try again",
    )
    assert reason == "OpenAI account has been deleted or deactivated"


def test_login_block_reason_surfaces_other_authentication_errors():
    reason = login_block_reason(
        "Authentication Error - OpenAI",
        "Authentication Error\nSomething went wrong while signing you in.\nTry again",
    )
    assert reason == "OpenAI authentication error: Something went wrong while signing you in."


def test_login_block_reason_ignores_normal_mfa_page():
    assert (
        login_block_reason(
            "Check your authenticator app - OpenAI",
            "Enter the code from your authenticator app",
        )
        is None
    )


def test_login_block_reason_detects_email_verification_page():
    reason = login_block_reason(
        "Check your inbox - OpenAI",
        "Check your inbox\n"
        "Enter the verification code we just sent to user@example.com\n"
        "Code\nIncorrect code\nResend email",
        "https://auth.openai.com/email-verification",
    )
    assert reason == "OpenAI requires an email verification code"


def test_workspace_picker_is_not_a_terminal_login_error():
    title = "Sign in to Codex with ChatGPT - OpenAI"
    body = (
        "user@example.com\n"
        "Select a workspace\n"
        "Business Workspace\n"
        "Personal account\n"
        "Cancel\n"
        "Continue\n"
    )
    url = "https://auth.openai.com/sign-in-with-chatgpt/codex/consent"
    assert is_workspace_picker(title, body, url)
    assert login_block_reason(title, body, url) is None
    assert choose_workspace_label(
        ["Business Workspace", "Personal account", "Continue", "Cancel"],
        prefer_business=True,
    ) == "Business Workspace"
    assert choose_workspace_label(
        ["Business Workspace", "Personal account"],
        prefer_business=False,
    ) == "Personal account"


def test_summarize_openai_page_keeps_visible_copy_without_query_secrets():
    info = summarize_openai_page(
        "Check your authenticator app - OpenAI",
        "Check your authenticator app\n"
        "Enter the code from your authenticator app\n"
        "Incorrect code. Try again.\n"
        "Continue\n",
        "https://auth.openai.com/mfa-challenge/abc?code=secret&state=xyz",
    )
    assert info["page_url"] == "https://auth.openai.com/mfa-challenge/abc"
    assert "secret" not in info["page_url"]
    assert "Check your authenticator app" in info["page_title"]
    assert "Incorrect code" in info["page_text"]
    assert "Continue" not in info["page_text"]
    assert sanitize_page_url("chrome-error://chromewebdata/") == "chrome-error://chromewebdata/"


def test_normalize_account_write_mode_defaults_to_update():
    assert normalize_account_write_mode(None) == "update"
    assert normalize_account_write_mode("CREATE") == "create"
    assert normalize_account_write_mode("replace") == "replace"
    assert normalize_account_write_mode("unknown") == "update"


def test_update_mode_refreshes_existing_account_tokens():
    client = client_with([
        FakeResponse(envelope({
            "id": 42,
            "name": "user@example.com",
            "platform": "openai",
            "type": "oauth",
            "group_ids": [3],
            "credentials": {"email": "user@example.com"},
            "concurrency": 7,
            "priority": 2,
        })),
        FakeResponse(envelope({"items": [], "pages": 1})),
        FakeResponse(envelope({"id": 42, "name": "user@example.com", "concurrency": 7, "priority": 2})),
        FakeResponse(envelope([{"id": "gpt-6-sol"}])),
        FakeResponse(envelope({"id": 42, "name": "user@example.com", "concurrency": 7, "priority": 2})),
    ])
    account = client.apply_login_result(
        {"access_token": "new-at", "refresh_token": "new-rt", "email": "user@example.com"},
        email="user@example.com",
        group_id=3,
        mode="update",
        preferred_account_id=42,
    )
    assert account["id"] == 42
    assert account["_write_mode"] == "update"
    methods = [call["method"] for call in client.session.calls]
    assert methods == ["GET", "GET", "PUT", "GET", "PUT"]
    assert client.session.calls[2]["json"]["credentials"]["access_token"] == "new-at"
    assert "concurrency" not in client.session.calls[2]["json"]
    assert client.session.calls[4]["json"]["credentials"]["model_mapping"] == {
        "gpt-6-sol": "gpt-6-sol"
    }


def test_update_mode_creates_when_no_existing_account():
    client = client_with([
        FakeResponse(envelope({"items": [], "pages": 1})),
        FakeResponse(envelope({"id": 99, "name": "user@example.com", "concurrency": 10, "priority": 1})),
        FakeResponse(envelope([{"id": "gpt-6-sol"}])),
        FakeResponse(envelope({"id": 99, "name": "user@example.com", "concurrency": 10, "priority": 1})),
    ])
    account = client.apply_login_result(
        {"access_token": "at", "email": "user@example.com"},
        email="user@example.com",
        group_id=3,
        mode="update",
    )
    assert account["id"] == 99
    assert account["_write_mode"] == "create"
    assert client.session.calls[1]["method"] == "POST"


def test_replace_mode_creates_then_deletes_old_accounts():
    client = client_with([
        FakeResponse(envelope({
            "items": [{
                "id": 42,
                "name": "user@example.com",
                "platform": "openai",
                "type": "oauth",
                "group_ids": [3],
                "credentials": {"email": "user@example.com"},
            }],
            "pages": 1,
        })),
        FakeResponse(envelope({"id": 77, "name": "user@example.com", "concurrency": 10, "priority": 1})),
        FakeResponse(envelope([{"id": "gpt-6-sol"}])),
        FakeResponse(envelope({"id": 77, "name": "user@example.com"})),
        FakeResponse(envelope({"message": "Account deleted successfully"})),
    ])
    account = client.apply_login_result(
        {"access_token": "at", "email": "user@example.com"},
        email="user@example.com",
        group_id=3,
        mode="replace",
    )
    assert account["id"] == 77
    assert account["_write_mode"] == "replace"
    assert account["_replaced_account_ids"] == [42]
    assert client.session.calls[-1]["method"] == "DELETE"
    assert client.session.calls[-1]["url"].endswith("/api/v1/admin/accounts/42")


def test_create_mode_always_posts_a_new_account():
    client = client_with([
        FakeResponse(envelope({"id": 5, "name": "user@example.com", "concurrency": 10, "priority": 1})),
        FakeResponse(envelope([{"id": "gpt-6-sol"}])),
        FakeResponse(envelope({"id": 5, "name": "user@example.com"})),
    ])
    account = client.apply_login_result(
        {"access_token": "at", "email": "user@example.com"},
        email="user@example.com",
        group_id=3,
        mode="create",
        preferred_account_id=42,
    )
    assert account["id"] == 5
    assert account["_write_mode"] == "create"
    assert client.session.calls[0]["method"] == "POST"


def test_network_error_is_wrapped():
    client = Sub2APIClient("https://sub2api.example", "admin-abc")

    class Boom:
        def request(self, *a, **k):
            raise __import__("requests").RequestException("connection refused")

    client.session = Boom()
    with pytest.raises(Sub2APIError, match="connection refused"):
        client.get_group_id("ito")
