"""
browser_core.py — Shared browser automation logic (SeleniumBase CDP/UC Mode).

Exports:
    get_chatgpt_token(email, password, totp_secret) -> str
        Launches a stealthy UC+CDP browser session, logs into chatgpt.com,
        and returns the access token.
        Raises RuntimeError on any failure.

Anti-detection strategy:
    - UC Mode patches the chromedriver binary (renames $cdc_* vars, changes
      launch order) so the browser doesn't advertise automation.
    - CDP Mode disconnects WebDriver during sensitive page loads and
      communicates directly via the Chrome DevTools Protocol — no
      navigator.webdriver signal.
    - sb.press_keys() types at human speed rather than bulk-filling.
    - sb.solve_captcha() handles Cloudflare Turnstile / reCAPTCHA automatically.
    - SB(uc=True) includes a built-in virtual display on headless Linux;
      no manual pyvirtualdisplay required.
    - incognito=True removes stored browser profile fingerprints.
"""

import json
import threading
import pyotp
from seleniumbase import SB


def _solve_captcha_with_timeout(sb, timeout: int = 30) -> None:
    """Run sb.solve_captcha() in a daemon thread; give up after `timeout` s.

    solve_captcha() has no built-in deadline and can loop indefinitely when
    a hard Cloudflare challenge refreshes repeatedly. The thread is a daemon
    so it won’t prevent process exit, and we just move on if it exceeds the
    timeout (the login may still succeed without it).
    """
    t = threading.Thread(target=sb.solve_captcha, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        print(f"[!] solve_captcha() exceeded {timeout}s — moving on")


def get_chatgpt_token(email: str, password: str, totp_secret: str) -> str:
    """
    Log into chatgpt.com via SeleniumBase CDP/UC Mode and return the access token.

    Supports both native OpenAI password flow and Google SSO flow.
    Raises RuntimeError if login fails or the token cannot be extracted.
    """
    token_holder: list[str] = []

    # SB(uc=True) activates Undetected-Chromedriver Mode:
    #   - Patches ChromeDriver to remove automation fingerprints.
    #   - On headless Linux, auto-starts a virtual display (Xvfb) so
    #     PyAutoGUI and headed Chrome both work without a real X server.
    # incognito=True removes stored profile data that bots could fingerprint.
    # test=True enables SB's enhanced error reporting / screenshot-on-failure.
    # Do NOT override user_agent here — SB docs warn it's a red flag to bots.
    with SB(uc=True, test=True, incognito=True, locale="en") as sb:

        # ── Activate CDP Mode and navigate to ChatGPT ────────────────────
        # Passing the URL to activate_cdp_mode() is required in SB v4.50+:
        # it initialises the SbCdp object AND navigates in one step.
        # Calling activate_cdp_mode() without a URL is a no-op when CDP is
        # already active, leaving sb.cdp as a SimpleNamespace stub.
        # Navigation and interaction via CDP are far harder for anti-bot
        # systems to detect than standard WebDriver commands.
        print("[*] Navigating to chatgpt.com via CDP...")
        sb.activate_cdp_mode("https://chatgpt.com")
        sb.sleep(2)
        print("[*] Checking for CAPTCHA on landing page...")
        _solve_captcha_with_timeout(sb)  # no-op if no CAPTCHA; 30s ceiling
        sb.sleep(1)

        # ── Click "Log in" button ──────────────────────────────────────────
        print("[*] Clicking Log in button...")
        try:
            sb.cdp.click('button[data-testid="login-button"]')
            sb.sleep(1.5)
        except Exception:
            pass  # Already on auth page or button not present

        # ── Solve any CAPTCHA on the auth redirect ─────────────────────────
        print("[*] Checking for CAPTCHA on auth redirect...")
        _solve_captcha_with_timeout(sb)
        sb.sleep(1)

        # ── Enter email ────────────────────────────────────────────────────
        # press_keys() types at human speed (key-by-key with natural delays).
        print("[*] Entering email...")
        email_sel = 'input[name="username"], input[type="email"], #email-input'
        sb.cdp.select(email_sel, timeout=15)  # polls until present
        sb.press_keys(email_sel, email)
        sb.sleep(0.8)

        # Click "Continue" — use an exact-text or type=submit filter to avoid
        # accidentally clicking "Continue with Google" / "Continue with Apple".
        print("[*] Clicking Continue (after email)...")
        _click_continue_button(sb)
        sb.sleep(2)

        # Allow navigation to settle; solve any CAPTCHA that may appear mid-flow.
        print("[*] Checking for CAPTCHA after email submit...")
        _solve_captcha_with_timeout(sb)
        sb.sleep(1)

        # ── Detect login flow (Google SSO vs. native OpenAI) ───────────────
        current_url = sb.get_current_url()
        print(f"[*] Current URL after email step: {current_url}")

        if "accounts.google.com" in current_url:
            _handle_google_sso(sb, email, password, totp_secret)
        else:
            _handle_openai_native(sb, password, totp_secret)

        # ── Wait for successful ChatGPT redirect ───────────────────────────
        # Reconnect WebDriver briefly to wait for the chat page to appear.
        # Note: BaseCase has no wait_for_url_to_contain; instead wait for the
        # prompt textarea that only exists on the authenticated chat page.
        print("[*] Waiting for chatgpt.com chat page (up to 60s)...")
        sb.reconnect(0.5)
        try:
            sb.wait_for_element_present("#prompt-textarea", timeout=60)
            print("[*] Chat page loaded.")
        except Exception as exc:
            try:
                final_url = sb.get_current_url()
            except Exception:
                final_url = "unknown"
            raise RuntimeError(
                f"Login redirect timed out or blocked. "
                f"Possible Cloudflare block, bad credentials, or MFA not handled. "
                f"Last URL: {final_url}"
            ) from exc

        # ── Extract access token ───────────────────────────────────────────────────
        # Navigate to the session endpoint in the same authenticated context.
        print("[*] Fetching /api/auth/session...")
        sb.open("https://chatgpt.com/api/auth/session")
        sb.sleep(1)
        try:
            inner_text = sb.get_text("body")
            # Chrome's built-in JSON viewer injects extra UI text around the
            # raw response body. Slice to the outermost JSON object to strip it.
            start = inner_text.find("{")
            end = inner_text.rfind("}") + 1
            if start == -1 or end == 0:
                raise ValueError("No JSON object found in page body")
            session_data = json.loads(inner_text[start:end])
        except Exception as exc:
            raise RuntimeError(
                f"Could not parse session JSON from /api/auth/session: {exc}"
            ) from exc

        token = session_data.get("accessToken")
        if not token:
            raise RuntimeError(
                f"Login succeeded but no accessToken in session. "
                f"Session data: {session_data}"
            )

        token_holder.append(token)

    return token_holder[0]


# ── Private helpers ────────────────────────────────────────────────────────────

def _click_continue_button(sb) -> None:
    """
    Click the "Continue" submit button while avoiding SSO buttons like
    "Continue with Google" / "Continue with Apple".
    """
    # Try exact-text CDP click first (most reliable).
    selectors = [
        'button[type="submit"]:not([data-provider]):not([class*="google"]):not([class*="apple"])',
        'button[type="submit"]',
    ]
    for sel in selectors:
        try:
            sb.cdp.click(sel)
            return
        except Exception:
            continue
    # Fallback: press Enter in the focused field.
    sb.cdp.press_key("Return")


def _handle_google_sso(sb, email: str, password: str, totp_secret: str) -> None:
    """Navigate the Google SSO flow: identifier → password → optional 2FA."""
    # Google sometimes pre-fills the email; only fill if empty.
    google_email_sel = 'input[type="email"]'
    sb.cdp.select(google_email_sel, timeout=15)  # polls until present
    current_val = sb.cdp.get_value(google_email_sel)
    if not current_val:
        sb.press_keys(google_email_sel, email)
    sb.sleep(0.6)

    # Click "Next" after email.
    for sel in ['#identifierNext', 'button:contains("Next")', 'button[type="submit"]']:
        try:
            sb.cdp.click(sel)
            break
        except Exception:
            continue
    sb.sleep(2)

    # Password — select only the visible field (Google keeps a hidden one).
    pwd_sel = 'input[type="password"]:not([aria-hidden="true"])'
    sb.cdp.select(pwd_sel, timeout=15)  # polls until present
    sb.press_keys(pwd_sel, password)
    sb.sleep(0.6)

    # Click "Next" after password.
    for sel in ['#passwordNext', 'button:contains("Next")', 'button[type="submit"]']:
        try:
            sb.cdp.click(sel)
            break
        except Exception:
            continue
    sb.sleep(2)

    # Optional Google 2FA.
    if totp_secret:
        try:
            g_otp_sel = (
                'input[inputmode="numeric"], '
                'input[aria-label*="code"], '
                'input[id*="totpPin"], '
                'input[autocomplete="one-time-code"]'
            )
            sb.cdp.select(g_otp_sel, timeout=12)  # polls until present
            code = pyotp.TOTP(totp_secret.replace(" ", "")).now()
            sb.press_keys(g_otp_sel, code)
            sb.sleep(0.5)
            for sel in ['button[type="submit"]', '#totpNext']:
                try:
                    sb.cdp.click(sel)
                    break
                except Exception:
                    continue
        except Exception:
            pass  # No 2FA step required


def _handle_openai_native(sb, password: str, totp_secret: str) -> None:
    """Navigate the native OpenAI password + optional 2FA flow."""
    print("[*] OpenAI native flow: entering password...")
    pwd_sel = 'input[name="password"], input[type="password"]'
    sb.cdp.select(pwd_sel, timeout=15)  # polls until present
    sb.press_keys(pwd_sel, password)
    sb.sleep(0.6)

    # Click “Continue” / submit.
    print("[*] Clicking Continue (after password)...")
    for sel in [
        'button[type="submit"]:contains("Continue")',
        'button[type="submit"]',
    ]:
        try:
            sb.cdp.click(sel)
            break
        except Exception:
            continue
    sb.sleep(3)  # allow time for navigation to MFA-challenge page if needed

    # Optional OpenAI 2FA.
    # auth.openai.com/mfa-challenge uses various input attributes depending on
    # the account type — cast a wide net of selectors.
    if totp_secret:
        print("[*] Looking for OTP/MFA field (up to 20s)...")
        try:
            otp_sel = (
                'input[autocomplete="one-time-code"], '
                'input[name="code"], '
                'input[inputmode="numeric"], '
                'input[type="tel"], '
                'input[data-action="otp"]'
            )
            sb.cdp.select(otp_sel, timeout=20)  # polls until present
            code = pyotp.TOTP(totp_secret.replace(" ", "")).now()
            print(f"[*] Entering TOTP code {code}...")
            sb.press_keys(otp_sel, code)
            sb.sleep(0.8)
            try:
                sb.cdp.click('button[type="submit"]')
            except Exception:
                sb.cdp.press_key("Return")
            print("[*] OTP submitted, waiting for redirect...")
            sb.sleep(3)  # allow redirect after MFA submission
        except Exception:
            pass  # No 2FA step required
