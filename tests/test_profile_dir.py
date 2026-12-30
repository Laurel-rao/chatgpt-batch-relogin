"""Portable Chrome profile directory defaults and fallbacks."""

from __future__ import annotations

import os
from pathlib import Path

from oauth_core import (
    DEFAULT_PROFILE_DIR,
    foreign_absolute_profile_dir,
    is_legacy_profile_dir,
    normalize_profile_dir_setting,
    resolve_profile_dir,
)


def test_default_profile_dir_is_relative():
    assert DEFAULT_PROFILE_DIR == str(Path("data") / "sub2api_profiles")
    assert not Path(DEFAULT_PROFILE_DIR).is_absolute()


def test_legacy_and_empty_profile_dirs_fall_back():
    assert is_legacy_profile_dir("")
    assert is_legacy_profile_dir("~/.sub2api_profiles")
    assert is_legacy_profile_dir("/tmp/sub2api_profiles")
    assert is_legacy_profile_dir("/Users/example/.sub2api_profiles")
    assert is_legacy_profile_dir("/opt/app/.tmp_sub2api_profiles")
    assert normalize_profile_dir_setting(None) == DEFAULT_PROFILE_DIR
    assert normalize_profile_dir_setting("/tmp/sub2api_profiles") == DEFAULT_PROFILE_DIR


def test_custom_profile_dir_is_kept():
    custom = "/var/lib/chatgpt/chrome-profiles"
    if os.name == "nt":
        custom = r"D:\chatgpt\chrome-profiles"
    assert normalize_profile_dir_setting(custom) == custom
    assert normalize_profile_dir_setting("data/custom-profiles") == "data/custom-profiles"


def test_foreign_absolute_profile_dir_falls_back():
    foreign = r"C:\Users\example\chrome-profiles" if os.name != "nt" else "/Users/example/chrome-profiles"
    assert foreign_absolute_profile_dir(foreign)
    assert normalize_profile_dir_setting(foreign) == DEFAULT_PROFILE_DIR


def test_resolve_profile_dir_creates_relative_default(tmp_path):
    resolved = resolve_profile_dir("", base=tmp_path)
    assert resolved == tmp_path / DEFAULT_PROFILE_DIR
    assert resolved.is_dir()
