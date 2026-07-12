"""
get_token.py — CLI wrapper for ChatGPT auth retrieval.

Usage:
    python3 get_token.py "email|password|2fa_secret"
"""

import asyncio
import sys
import argparse
from browser_core import get_chatgpt_token


async def main():
    parser = argparse.ArgumentParser(description="ChatGPT Auth Retrieval")
    parser.add_argument("credentials", help="Format: email|password|2fa_secret")
    args = parser.parse_args()

    try:
        email, password, totp_secret = args.credentials.split('|')
    except ValueError:
        print("Error: Credentials must be in the format 'email|password|2fa_secret'")
        sys.exit(1)

    print("[*] Starting login flow...")
    try:
        token = await get_chatgpt_token(email, password, totp_secret)
        print("\n" + "=" * 50)
        print("ACCESS TOKEN:")
        print(token)
        print("=" * 50 + "\n")
    except RuntimeError as e:
        print(f"[!] Failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
