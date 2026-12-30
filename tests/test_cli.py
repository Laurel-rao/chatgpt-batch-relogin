"""CLI tests (the async OAuth flow is mocked)."""

import sys

import pytest

import get_token


def test_cli_requires_sub2api_config(monkeypatch, capsys):
    monkeypatch.delenv("SUB2API_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("SUB2API_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("SUB2API_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(sys, "argv", ["get_token.py", "user@example.com|pw"])

    with pytest.raises(SystemExit) as exc:
        get_token.main()
    assert exc.value.code == 1
    assert "not configured" in capsys.readouterr().out


def test_cli_parses_both_delimiters(monkeypatch):
    assert get_token._parse_credentials("a@example.com----pw----TOTP") == (
        "a@example.com", "pw", "TOTP"
    )
    assert get_token._parse_credentials("a@example.com|pw") == (
        "a@example.com", "pw", ""
    )


def test_cli_awaits_async_flow_and_prints_token(monkeypatch, capsys):
    monkeypatch.setenv("SUB2API_ADMIN_TOKEN", "admin-test")
    monkeypatch.setenv("SUB2API_GROUP_NAME", "ITO")
    calls = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return "access-token-cli", {
            "email": kwargs["email"],
            "sub2api_account_id": 42,
        }

    monkeypatch.setattr(get_token, "get_chatgpt_token_oauth", fake)
    monkeypatch.setattr(
        sys, "argv", ["get_token.py", "user@example.com----pw----TOTP"]
    )
    get_token.main()

    out = capsys.readouterr().out
    assert "access-token-cli" in out
    assert "sub2api account id: 42" in out
    assert calls and calls[0]["sub2api_group_name"] == "ITO"
    assert calls[0]["totp_secret"] == "TOTP"


def test_cli_reports_flow_failure(monkeypatch, capsys):
    monkeypatch.setenv("SUB2API_ADMIN_TOKEN", "admin-test")

    async def fake(**kwargs):
        raise RuntimeError("browser exploded")

    monkeypatch.setattr(get_token, "get_chatgpt_token_oauth", fake)
    monkeypatch.setattr(sys, "argv", ["get_token.py", "user@example.com|pw"])

    with pytest.raises(SystemExit) as exc:
        get_token.main()
    assert exc.value.code == 1
    assert "browser exploded" in capsys.readouterr().out
