"""Login log store: sanitize secrets and filter by account."""

from login_log import LoginLogStore, sanitize_log_message


def test_sanitize_log_message_strips_secrets():
    raw = (
        "No email input found (url=https://auth.openai.com/oauth/authorize?code=abc&state=xyz) "
        "token=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaa.bbb password=hunter2"
    )
    cleaned = sanitize_log_message(raw)
    assert "auth.openai.com/oauth/authorize?…" in cleaned
    assert "code=abc" not in cleaned
    assert "hunter2" not in cleaned
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in cleaned


def test_login_log_filters_by_account(tmp_path):
    store = LoginLogStore(tmp_path / "login_logs.jsonl")
    store.append(
        email="a@example.com",
        account_id="acct-aaa",
        job_id="job-1",
        step="email",
        message="Submitting email",
    )
    store.append(
        email="b@example.com",
        account_id="acct-bbb",
        job_id="job-2",
        step="result",
        message="Login failed",
        level="error",
    )
    all_rows = store.list()
    assert [row["account_id"] for row in all_rows] == ["acct-bbb", "acct-aaa"]
    only_a = store.list(account_id="acct-aaa")
    assert len(only_a) == 1
    assert only_a[0]["email"] == "a@example.com"
    assert store.list(email="B@example.com")[0]["job_id"] == "job-2"


def test_seed_from_accounts_only_when_empty(tmp_path):
    store = LoginLogStore(tmp_path / "login_logs.jsonl")
    written = store.seed_from_accounts(
        [
            {
                "id": "acct-aaa",
                "email": "a@example.com",
                "login_status": "failed",
                "login_error": "Cloudflare verification blocked the login page",
                "job_id": "job-1",
            }
        ]
    )
    assert written == 1
    assert store.seed_from_accounts([{"id": "acct-aaa", "login_status": "failed"}]) == 0
    assert store.list()[0]["level"] == "error"


def test_login_log_stores_page_info_and_screenshot(tmp_path):
    store = LoginLogStore(tmp_path / "login_logs.jsonl")
    png = b"\x89PNG\r\n\x1a\npage"
    entry = store.append(
        email="a@example.com",
        account_id="acct-aaa",
        job_id="job-1",
        step="page",
        message="Check your authenticator app: Incorrect code",
        level="error",
        page_url="https://auth.openai.com/mfa-challenge/abc?code=secret",
        page_title="Check your authenticator app",
        page_text="Incorrect code password=hunter2",
        screenshot_png=png,
    )
    saved = store.list()[0]
    assert saved["id"] == entry["id"]
    assert saved["screenshot"] == entry["id"]
    assert "secret" not in saved["page_url"]
    assert "hunter2" not in saved["page_text"]
    assert "screenshot_png" not in saved
    path = store.screenshot_path(entry["id"])
    assert path is not None and path.read_bytes() == png
    assert store.get(entry["id"])["page_title"] == "Check your authenticator app"
    assert store.get("../etc/passwd") is None
