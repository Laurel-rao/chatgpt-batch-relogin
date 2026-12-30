"""Tests for the OpenAI token liveness probe (HTTP mocked)."""

from unittest.mock import Mock

import requests

import account_probe


class FakeResponse:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_probe_alive(monkeypatch):
    captured = {}

    def fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["timeout"] = timeout
        return FakeResponse(200, {"email": "user@example.com"})

    monkeypatch.setattr(account_probe.requests, "get", fake_get)
    result = account_probe.probe_access_token("access-123", expires_at=1900000000)

    assert result["status"] == "alive"
    assert result["http_status"] == 200
    assert result["email"] == "user@example.com"
    assert result["token_expired"] is False
    assert result["latency_ms"] >= 0
    assert result["checked_at"].endswith("Z")
    assert captured["url"] == "https://chatgpt.com/backend-api/me"
    assert captured["headers"]["authorization"] == "Bearer access-123"
    assert captured["headers"]["X-OpenAI-Target-Path"] == "/backend-api/me"


def test_probe_dead_on_401_or_403(monkeypatch):
    for status in (401, 403):
        monkeypatch.setattr(
            account_probe.requests,
            "get",
            lambda url, headers=None, timeout=None, s=status: FakeResponse(s),
        )
        result = account_probe.probe_access_token("bad-token", expires_at=1700000000)
        assert result["status"] == "dead"
        assert result["http_status"] == status
        assert "401" in result["message"] or "403" in result["message"]
        assert result["token_expired"] is True


def test_probe_other_http_status_is_error(monkeypatch):
    monkeypatch.setattr(
        account_probe.requests,
        "get",
        lambda url, headers=None, timeout=None: FakeResponse(500),
    )
    result = account_probe.probe_access_token("token")
    assert result["status"] == "error"
    assert result["http_status"] == 500
    assert "500" in result["message"]


def test_probe_accepts_iso_expiry(monkeypatch):
    monkeypatch.setattr(
        account_probe.requests,
        "get",
        lambda url, headers=None, timeout=None: FakeResponse(200, {}),
    )
    result = account_probe.probe_access_token(
        "token", expires_at="2020-01-01T00:00:00Z"
    )
    assert result["status"] == "alive"
    assert result["token_expired"] is True


def test_probe_network_error(monkeypatch):
    def raise_error(*args, **kwargs):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(account_probe.requests, "get", raise_error)
    result = account_probe.probe_access_token("token")
    assert result["status"] == "error"
    assert result["http_status"] is None
    assert "Network error" in result["message"]


def test_probe_empty_token_makes_no_request(monkeypatch):
    called = Mock()
    monkeypatch.setattr(account_probe.requests, "get", called)
    result = account_probe.probe_access_token("")
    assert result["status"] == "error"
    assert "No access token" in result["message"]
    assert called.call_count == 0
