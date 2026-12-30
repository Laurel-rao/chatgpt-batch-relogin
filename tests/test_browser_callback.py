"""Browser regression test: localhost callback gets intercepted instead of chrome-error."""

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from oauth_core import _attach_callback_interception


def _chrome_available() -> bool:
    mac_chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    windows_candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
    ]
    return bool(
        mac_chrome.exists()
        or any(path.is_file() for path in windows_candidates if str(path).strip())
        or shutil.which("google-chrome")
        or shutil.which("google-chrome-stable")
        or shutil.which("chrome")
        or shutil.which("chrome.exe")
        or shutil.which("chromium")
    )


@pytest.mark.skipif(not _chrome_available(), reason="Google Chrome is not installed")
def test_callback_is_intercepted_and_captured():
    async def scenario():
        from patchright.async_api import async_playwright

        user_data_dir = tempfile.mkdtemp(prefix="c2t-callback-test-")
        try:
            async with async_playwright() as p:
                args = ["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir,
                    channel="chrome",
                    headless=True,
                    args=args,
                )
                try:
                    watcher = await _attach_callback_interception(
                        context, "http://localhost:1455/auth/callback"
                    )
                    page = context.pages[0] if context.pages else await context.new_page()
                    target = (
                        "http://localhost:1455/auth/callback"
                        "?code=test-code&state=test-state"
                    )
                    await page.goto(target, wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(0.2)

                    assert watcher.url == target
                    assert page.url == target
                    assert "Login complete" in await page.content()
                finally:
                    await context.close()
        finally:
            shutil.rmtree(user_data_dir, ignore_errors=True)

    asyncio.run(scenario())
