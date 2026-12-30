"""Isolate admin auth from the real data/ directory during tests."""

import os
import tempfile
from pathlib import Path

_AUTH_DIR = Path(tempfile.mkdtemp(prefix="c2t-pytest-auth-"))
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "test-password"
os.environ["ADMIN_API_TOKEN"] = "test-api-token"
os.environ["ADMIN_AUTH_PATH"] = str(_AUTH_DIR / "admin_auth.json")
os.environ["LOGIN_LOG_PATH"] = str(_AUTH_DIR / "login_logs.jsonl")
os.environ["NOTIFY_CONFIG_PATH"] = str(_AUTH_DIR / "notify_config.json")
os.environ["JOBS_PATH"] = str(_AUTH_DIR / "jobs.json")
os.environ["AUTO_PROBE_ENABLED"] = "false"
