"""Tests for the managed-account store and sub2api-format export payloads."""

import json
import os
import stat
import time

import pytest

from account_store import SavedAccountStore, build_sub2api_export, parse_timestamp


def sample_metadata():
    return {
        "access_token": "at-1",
        "refresh_token": "rt-1",
        "id_token": "it-1",
        "expires_at": 1700000000,
        "email": "user@example.com",
        "chatgpt_account_id": "acct-1",
        "plan_type": "plus",
        "sub2api_account_id": 42,
        "sub2api_account_name": "user@example.com",
        "sub2api_group_id": 3,
        "sub2api_group_name": "ITO",
        "sub2api_account_concurrency": 5,
        "sub2api_account_priority": 1,
        "sub2api_account_rate_multiplier": 1,
        "sub2api_account_load_factor": 10,
        "model_mapping": {"gpt-6-sol": "gpt-6-sol"},
        "sub2api_account_expires_at": 1800000000,
        "sub2api_account_auto_pause_on_expired": True,
    }


def test_build_sub2api_export_shape():
    payload = build_sub2api_export(
        {
            "id": "acct-1",
            "email": "user@example.com",
            "sub2api_account_name": "user@example.com",
            "metadata": sample_metadata(),
        },
        now=1700000000,
    )

    assert payload["exported_at"] == "2023-11-14T22:13:20Z"
    assert payload["proxies"] == []
    assert len(payload["accounts"]) == 1
    account = payload["accounts"][0]
    assert account["name"] == "user@example.com"
    assert account["platform"] == "openai"
    assert account["type"] == "oauth"
    assert account["concurrency"] == 5
    assert account["priority"] == 1
    assert account["rate_multiplier"] == 1
    assert account["load_factor"] == 10
    assert account["expires_at"] == 1800000000
    assert account["auto_pause_on_expired"] is True
    assert account["extra"] == {"email": "user@example.com"}
    assert account["credentials"] == {
        "access_token": "at-1",
        "expires_at": "2023-11-14T22:13:20Z",
        "refresh_token": "rt-1",
        "id_token": "it-1",
        "email": "user@example.com",
        "chatgpt_account_id": "acct-1",
        "plan_type": "plus",
        "model_mapping": {"gpt-6-sol": "gpt-6-sol"},
    }


def test_build_sub2api_export_accepts_mapping_override():
    metadata = sample_metadata()
    metadata.pop("model_mapping")
    payload = build_sub2api_export(
        {"email": "user@example.com", "metadata": metadata},
        model_mapping={"gpt-6-luna": "gpt-6-luna"},
    )
    assert payload["accounts"][0]["credentials"]["model_mapping"] == {
        "gpt-6-luna": "gpt-6-luna"
    }


def test_build_sub2api_export_requires_access_token():
    with pytest.raises(ValueError, match="access_token"):
        build_sub2api_export({"email": "user@example.com", "metadata": {}})


def test_parse_timestamp_accepts_unix_and_iso():
    assert parse_timestamp(1700000000) == 1700000000
    assert parse_timestamp("2023-11-14T22:13:20Z") == 1700000000
    assert parse_timestamp("2023-11-14T22:13:20+00:00") == 1700000000
    assert parse_timestamp("not-a-date") is None
    assert parse_timestamp(None) is None
    assert parse_timestamp(True) is None


def test_account_id_is_stable_and_case_insensitive(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    a = store.account_id("User@Example.com")
    assert a == store.account_id("  user@example.com ")
    assert a.startswith("acct-")
    assert a != store.account_id("other@example.com")


def test_upsert_credentials_persists_secrets_without_leaking_in_list(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    summary = store.upsert_credentials(
        "User@Example.com", "s3cret-pass", "TOTP-SECRET", job_id="job-1"
    )

    assert summary["email"] == "User@Example.com"
    assert summary["has_password"] is True
    assert summary["has_totp"] is True
    assert summary["login_status"] == "pending"
    assert summary["has_login"] is False

    listing_text = json.dumps(store.list())
    assert "s3cret-pass" not in listing_text
    assert "TOTP-SECRET" not in listing_text

    record_path = tmp_path / "saved" / f"{store.account_id('user@example.com')}.json"
    assert record_path.is_file()
    assert stat.S_IMODE(os.stat(record_path).st_mode) == 0o600
    record = json.loads(record_path.read_text())
    assert record["password"] == "s3cret-pass"
    assert record["totp_secret"] == "TOTP-SECRET"

    creds = store.credentials(summary["id"])
    assert creds["email"] == "User@Example.com"
    assert creds["password"] == "s3cret-pass"
    assert creds["totp_secret"] == "TOTP-SECRET"
    assert creds["credentials_line"] == "User@Example.com----s3cret-pass----TOTP-SECRET"


def test_credentials_line_without_totp_and_missing_account(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    summary = store.upsert_credentials("user@example.com", "pw", "")
    creds = store.credentials(summary["id"])
    assert creds["credentials_line"] == "user@example.com----pw"
    assert creds["totp_secret"] == ""
    assert store.credentials("acct-does-not-exist") is None


def test_mark_login_success_updates_profile_and_resets_probe(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    created = store.upsert_credentials("user@example.com", "pw", "TOTP", job_id="job-1")
    store.update_probe(created["id"], {"status": "dead", "message": "old probe"})

    summary = store.mark_login_success("user@example.com", "job-1", sample_metadata())

    assert summary["id"] == created["id"]
    assert summary["login_status"] == "success"
    assert summary["login_error"] is None
    assert summary["auto_relogin_attempts"] == 0
    assert summary["has_login"] is True
    assert summary["has_password"] is True
    assert summary["has_totp"] is True
    assert summary["sub2api_account_id"] == 42
    assert summary["sub2api_group_id"] == 3
    assert summary["sub2api_group_name"] == "ITO"
    assert summary["expires_at"] == 1700000000
    assert summary["plan_type"] == "plus"
    assert summary["last_login_at"].endswith("Z")
    assert summary["probe"]["status"] == "unknown"

    export = store.export_payload(created["id"])
    assert export["accounts"][0]["credentials"]["access_token"] == "at-1"
    record = store.get(created["id"])
    assert record["password"] == "pw"
    assert record["totp_secret"] == "TOTP"
    assert record["metadata"]["refresh_token"] == "rt-1"


def test_mark_login_failed_keeps_credentials_and_last_login_info(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    created = store.upsert_credentials("user@example.com", "pw", "TOTP", job_id="job-1")
    store.mark_login_success("user@example.com", "job-1", sample_metadata())

    store.upsert_credentials("user@example.com", "pw", "TOTP", job_id="job-2")
    summary = store.mark_login_failed(
        "user@example.com", "job-2", "TOTP was rejected"
    )

    assert summary["login_status"] == "failed"
    assert summary["login_error"] == "TOTP was rejected"
    assert summary["has_login"] is True  # last successful token is kept
    assert summary["has_password"] is True
    assert store.credentials(created["id"])["password"] == "pw"
    assert store.export_payload(created["id"])["accounts"][0]["credentials"]["access_token"] == "at-1"


def test_auto_relogin_counters_and_probe_schedule(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    created = store.upsert_credentials("user@example.com", "pw")
    store.mark_login_success("user@example.com", "job-1", sample_metadata())

    assert store.bump_auto_relogin(created["id"]) == 1
    assert store.bump_auto_relogin(created["id"]) == 2
    scheduled = store.set_next_probe_at(created["id"], 1798600123.0)
    assert scheduled["auto_relogin_attempts"] == 2
    assert scheduled["next_probe_at_ts"] == 1798600123.0

    reset = store.mark_login_success("user@example.com", "job-2", sample_metadata())
    assert reset["auto_relogin_attempts"] == 0
    listing = json.dumps(store.list())
    assert "pw" not in listing


def test_update_probe_and_summary(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    created = store.upsert_credentials("user@example.com", "pw")
    probe = {
        "status": "alive",
        "message": "Token is valid",
        "http_status": 200,
        "latency_ms": 321,
        "checked_at": "2026-12-30T05:00:00Z",
        "checked_at_ts": 1798600000.0,
        "token_expired": False,
        "email": "user@example.com",
    }
    summary = store.update_probe(created["id"], probe)

    assert summary["probe"]["status"] == "alive"
    assert summary["probe"]["http_status"] == 200
    assert summary["probe"]["latency_ms"] == 321
    assert summary["probe"]["checked_at"] == "2026-12-30T05:00:00Z"
    assert store.update_probe("acct-missing", probe) is None


def test_store_lists_newest_first_and_skips_corrupt_files(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    store.upsert_credentials("old@example.com", "pw")
    time.sleep(0.01)
    store.upsert_credentials("new@example.com", "pw")
    (tmp_path / "saved" / "broken.json").write_text("{not json")
    (tmp_path / "saved" / ".hidden.json.tmp").write_text("{}")

    emails = [item["email"] for item in store.list()]
    assert emails == ["new@example.com", "old@example.com"]


def test_store_rejects_unsafe_ids_and_empty_email(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    assert store.get("../../etc/passwd") is None
    assert store.delete("../job-1") is False
    assert store.export_payload("job/1") is None
    assert store.credentials("../x") is None
    with pytest.raises(ValueError, match="email is required"):
        store.upsert_credentials("   ", "pw")


def test_delete_removes_account_profile(tmp_path):
    store = SavedAccountStore(tmp_path / "saved")
    created = store.upsert_credentials("user@example.com", "pw")
    store.mark_login_success("user@example.com", "job-1", sample_metadata())

    assert store.delete(created["id"]) is True
    assert store.list() == []
    assert store.get(created["id"]) is None
    assert store.export_payload(created["id"]) is None
    assert store.delete(created["id"]) is False
