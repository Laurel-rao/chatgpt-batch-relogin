"""
get_token.py — CLI wrapper for ChatGPT auth retrieval via sub2api OAuth.

Usage:
    python3 get_token.py "email|password|2fa_secret"
    python3 get_token.py "email----password----2fa_secret"

Environment variables for the sub2api backend (required):
    SUB2API_BASE              sub2api backend URL (default: http://127.0.0.1:8080)
    SUB2API_ADMIN_TOKEN       admin API key (admin-.../adm_sc_...) or admin JWT
    SUB2API_ADMIN_EMAIL       admin email (used if token not set)
    SUB2API_ADMIN_PASSWORD    admin password (used if token not set)

Optional environment variables:
    SUB2API_GROUP_NAME        target group name (default: codex)
    SUB2API_REDIRECT_URI      OAuth callback URI (default: http://localhost:1455/auth/callback)
    SUB2API_SELECT_BUSINESS   choose Business/Team workspace (default: true)
    SUB2API_PROFILE_DIR       base dir for per-run browser profiles (default: data/sub2api_profiles)
    SUB2API_HEADLESS          run browser headless (default: false)
    SUB2API_ACCOUNT_WRITE_MODE  create / update / replace (default: update)
"""

import argparse
import asyncio
import os
import sys

from credential_parse import parse_credential_line
from oauth_core import get_chatgpt_token_oauth


def _parse_credentials(raw: str) -> tuple[str, str, str]:
    email, password, totp_secret = parse_credential_line(raw)
    if not email or not password:
        print(
            "Error: Credentials must include an email and password. "
            "Accepted forms: email----password----2fa, email|password|2fa, "
            "or 账号email 密码password 密钥2fa"
        )
        sys.exit(1)
    return email, password, totp_secret


def main():
    parser = argparse.ArgumentParser(description="ChatGPT Auth Retrieval via sub2api OAuth")
    parser.add_argument(
        "credentials",
        help="Format: email----password----2fa_secret or email|password|2fa_secret (2FA optional)",
    )
    args = parser.parse_args()

    email, password, totp_secret = _parse_credentials(args.credentials)

    sub2api_base = os.environ.get("SUB2API_BASE", "http://127.0.0.1:8080")
    sub2api_admin_token = os.environ.get("SUB2API_ADMIN_TOKEN", "")
    sub2api_admin_email = os.environ.get("SUB2API_ADMIN_EMAIL", "")
    sub2api_admin_password = os.environ.get("SUB2API_ADMIN_PASSWORD", "")

    if not sub2api_admin_token and not (sub2api_admin_email and sub2api_admin_password):
        print(
            "Error: sub2api backend not configured. Set SUB2API_ADMIN_TOKEN "
            "or both SUB2API_ADMIN_EMAIL and SUB2API_ADMIN_PASSWORD."
        )
        sys.exit(1)

    print("[*] Starting sub2api OAuth login flow...")
    try:
        access_token, metadata = asyncio.run(
            get_chatgpt_token_oauth(
                email=email,
                password=password,
                totp_secret=totp_secret,
                sub2api_base=sub2api_base,
                sub2api_admin_token=sub2api_admin_token,
                sub2api_admin_email=sub2api_admin_email,
                sub2api_admin_password=sub2api_admin_password,
                sub2api_group_name=os.environ.get("SUB2API_GROUP_NAME", "codex"),
                sub2api_redirect_uri=os.environ.get(
                    "SUB2API_REDIRECT_URI", "http://localhost:1455/auth/callback"
                ),
                select_business=os.environ.get("SUB2API_SELECT_BUSINESS", "true").lower()
                in ("1", "true", "yes", "on"),
                profile_dir=os.environ.get("SUB2API_PROFILE_DIR"),
                headless=os.environ.get("SUB2API_HEADLESS", "false").lower()
                in ("1", "true", "yes", "on"),
                account_concurrency=int(os.environ.get("SUB2API_ACCOUNT_CONCURRENCY", "10")),
                account_priority=int(os.environ.get("SUB2API_ACCOUNT_PRIORITY", "1")),
                account_write_mode=os.environ.get("SUB2API_ACCOUNT_WRITE_MODE", "update"),
            ),
        )
        print("\n" + "=" * 50)
        print("ACCESS TOKEN:")
        print(access_token)
        print("=" * 50 + "\n")
        account_id = (
            metadata.get("sub2api_account_id")
            or metadata.get("account_id")
            or metadata.get("id")
        )
        if account_id:
            print(f"[*] sub2api account id: {account_id}")
    except Exception as e:
        print(f"[!] Failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
