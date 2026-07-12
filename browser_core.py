"""
browser_core.py — Shared browser automation logic.

Exports:
    get_chatgpt_token(email, password, totp_secret) -> str
        Launches a browser, logs into chatgpt.com, and returns the access token.
        Raises RuntimeError on any failure.
"""

import os
import asyncio
import pyotp
import json
from playwright.async_api import async_playwright


def _get_display_context():
    """Start Xvfb if no real display is available (server/Docker mode)."""
    if os.environ.get('DISPLAY'):
        return None, False
    try:
        from pyvirtualdisplay import Display
        display = Display(visible=False, size=(1920, 1080))
        return display, False
    except ImportError:
        return None, True  # fall back to headless


async def get_chatgpt_token(email: str, password: str, totp_secret: str) -> str:
    """
    Log into chatgpt.com and return the access token string.

    Supports both native OpenAI password flow and Google SSO flow.
    Raises RuntimeError if login fails or the token cannot be extracted.
    """
    display_ctx, force_headless = _get_display_context()

    if display_ctx:
        display_ctx.start()

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=force_headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ]
            )
            context = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            )
            page = await context.new_page()

            try:
                # ── Navigate ─────────────────────────────────────────────
                await page.goto("https://chatgpt.com")

                # Click "Log in"
                try:
                    await page.wait_for_selector('button[data-testid="login-button"]', timeout=15000)
                    await page.click('button[data-testid="login-button"]')
                except Exception:
                    pass  # may already be on auth page

                # ── Email ─────────────────────────────────────────────────
                await page.wait_for_selector(
                    'input[name="username"], input[type="email"], #email-input',
                    timeout=15000
                )
                await page.fill(
                    'input[name="username"], input[type="email"], #email-input',
                    email
                )
                await page.click(
                    'button[type="submit"]:not(:has-text("Google")):not(:has-text("Apple")), '
                    'button:text-is("Continue")'
                )

                # ── Detect flow ───────────────────────────────────────────
                await page.wait_for_selector(
                    'input[name="password"], input[type="password"], '
                    'input[type="email"][id="identifierId"]',
                    timeout=15000
                )

                if "accounts.google.com" in page.url:
                    # ── Google SSO ────────────────────────────────────────
                    google_email = await page.wait_for_selector('input[type="email"]', timeout=10000)
                    val = await google_email.evaluate("el => el.value")
                    if not val:
                        await google_email.fill(email)
                    await page.click('#identifierNext, button:has-text("Next")')

                    await page.wait_for_selector(
                        'input[name="password"], input[type="password"]:not([aria-hidden="true"])',
                        timeout=15000
                    )
                    await page.fill(
                        'input[name="password"], input[type="password"]:not([aria-hidden="true"])',
                        password
                    )
                    await page.click('#passwordNext, button:has-text("Next")')

                    # Google 2FA
                    try:
                        await page.wait_for_load_state('domcontentloaded', timeout=10000)
                    except Exception:
                        pass
                    try:
                        g_otp = (
                            'input[inputmode="numeric"], input[aria-label*="code"], '
                            'input[id*="totpPin"], input[autocomplete="one-time-code"]'
                        )
                        await page.wait_for_selector(g_otp, timeout=15000)
                        code = pyotp.TOTP(totp_secret.replace(' ', '')).now()
                        await page.fill(g_otp, code)
                        btn = await page.query_selector('button[type="submit"], #totpNext')
                        if btn:
                            await btn.click()
                        else:
                            await page.keyboard.press('Enter')
                    except Exception:
                        pass  # No Google 2FA

                else:
                    # ── Native OpenAI ─────────────────────────────────────
                    await page.wait_for_selector(
                        'input[name="password"], input[type="password"]',
                        timeout=10000
                    )
                    await page.fill('input[name="password"], input[type="password"]', password)
                    await page.click(
                        'button[type="submit"]:text-is("Continue"), button[type="submit"]'
                    )

                    # OpenAI 2FA
                    try:
                        await page.wait_for_load_state('domcontentloaded', timeout=10000)
                    except Exception:
                        pass
                    try:
                        otp = (
                            'input[inputmode="numeric"], input[type="tel"], '
                            'input[autocomplete="one-time-code"]'
                        )
                        await page.wait_for_selector(otp, timeout=15000)
                        code = pyotp.TOTP(totp_secret.replace(' ', '')).now()
                        await page.fill(otp, code)
                        btn = await page.query_selector('button[type="submit"]')
                        if btn:
                            await btn.click()
                        else:
                            await page.keyboard.press('Enter')
                    except Exception:
                        pass  # No OpenAI 2FA

                # ── Wait for login redirect ───────────────────────────────
                try:
                    await page.wait_for_url('https://chatgpt.com/**', timeout=40000)
                    await page.wait_for_selector('#prompt-textarea', timeout=15000)
                except Exception:
                    raise RuntimeError(
                        f"Login redirect timed out. Possible Cloudflare block or bad credentials. "
                        f"Last URL: {page.url}"
                    )

                # ── Extract token ─────────────────────────────────────────
                session_page = await context.new_page()
                await session_page.goto("https://chatgpt.com/api/auth/session")
                inner_text = await session_page.evaluate("document.body.innerText")
                session_data = json.loads(inner_text)
                token = session_data.get('accessToken')

                if not token:
                    raise RuntimeError(
                        f"Login succeeded but no accessToken in session. "
                        f"Session data: {session_data}"
                    )

                return token

            finally:
                await browser.close()

    finally:
        if display_ctx:
            display_ctx.stop()
