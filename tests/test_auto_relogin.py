"""Decision helpers for background probe and auto re-login."""

from auto_relogin import (
    auto_relogin_block_reason,
    is_banned_login_error,
    is_email_code_login_error,
    probe_needs_relogin,
)


def test_banned_login_errors_are_detected():
    assert is_banned_login_error("OpenAI account has been deleted or deactivated")
    assert is_banned_login_error("Your account has been deactivated")
    assert is_banned_login_error("account has been banned")
    assert not is_banned_login_error("OpenAI requires an email verification code")
    assert not is_banned_login_error("Login timed out")


def test_email_code_login_errors_are_detected():
    assert is_email_code_login_error("OpenAI requires an email verification code")
    assert is_email_code_login_error(
        "TOTP verification failed — still on the verification page. Page: Check your inbox"
    )
    assert is_email_code_login_error("OpenAI 要求填写邮箱验证码，当前无法读取邮箱，登录失败")
    assert not is_email_code_login_error("Login timed out")
    assert not is_email_code_login_error("OpenAI account has been deleted or deactivated")


def test_probe_needs_relogin_only_for_dead_or_missing_token():
    assert probe_needs_relogin({"status": "dead", "message": "HTTP 401"})
    assert probe_needs_relogin(
        {"status": "error", "message": "No access token available — log in first"}
    )
    assert not probe_needs_relogin({"status": "alive", "message": "ok"})
    assert not probe_needs_relogin({"status": "error", "message": "network timeout"})
    assert not probe_needs_relogin({"status": "unknown"})


def test_auto_relogin_stops_for_banned_or_too_many_retries():
    assert (
        auto_relogin_block_reason(
            login_error="OpenAI account has been deleted or deactivated",
            attempts=0,
            max_retries=3,
        )
        == "banned"
    )
    assert (
        auto_relogin_block_reason(login_error="timeout", attempts=3, max_retries=3)
        == "retries"
    )
    assert (
        auto_relogin_block_reason(
            login_error="timeout", attempts=1, max_retries=3, has_password=False
        )
        == "no_password"
    )
    assert auto_relogin_block_reason(login_error="timeout", attempts=2, max_retries=3) == ""
    assert (
        auto_relogin_block_reason(
            login_error="OpenAI requires an email verification code",
            attempts=0,
            max_retries=3,
        )
        == "email_code"
    )
