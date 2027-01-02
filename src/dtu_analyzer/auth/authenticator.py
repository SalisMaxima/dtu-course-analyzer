"""
DTU authentication module using Playwright.

Automates the DTU ADFS login flow to obtain a session cookie
for accessing authenticated course pages.
"""

import os
import sys
import time
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

# Import from our modules
from ..config import config
from ..utils.logger import setup_logger
from .session import (
    AuthStateError,
    bundle_from_playwright_cookies,
    load_auth_state,
    page_shows_authenticated_course,
    parse_auth_state_value,
    playwright_cookies,
    session_cookie,
    session_user_agent,
    write_auth_state,
)

logger = setup_logger('auth', 'auth.log')


def _load_provided_auth_state():
    """Load a clearance auth bundle from an env secret or file, if configured."""
    state_file = os.environ.get('DTU_AUTH_STATE_FILE')
    if state_file:
        try:
            return load_auth_state(state_file)
        except (OSError, AuthStateError) as exc:
            logger.warning(f"Could not load DTU_AUTH_STATE_FILE={state_file}: {exc}")
    value = os.environ.get('DTU_AUTH_STATE')
    if value:
        try:
            return parse_auth_state_value(value)
        except AuthStateError as exc:
            logger.warning(f"Could not parse DTU_AUTH_STATE: {exc}")
    return None


def _restore_auth_state(state, after_login=None) -> bool:
    """Validate a stored auth bundle against kurser.dtu.dk and save it."""
    user_agent = session_user_agent(state)
    cookies = playwright_cookies(state)
    if not cookies:
        logger.error('Stored auth state contains no cookies for kurser.dtu.dk')
        return False
    if not session_cookie(state):
        logger.error('Stored auth state has no ASP.NET_SessionId cookie')
        return False

    logger.info('Restoring session from stored DTU auth state...')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=['--no-sandbox'])
        context = browser.new_context(
            user_agent=user_agent,
            locale='da-DK',
            timezone_id='Europe/Copenhagen',
        )
        try:
            context.add_cookies(cookies)
            page = context.new_page()
            response = page.goto(
                'https://kurser.dtu.dk/course/01001/info',
                wait_until='domcontentloaded',
                timeout=60000,
            )
            page.wait_for_timeout(2000)
            current_url = page.url
            title = page.title()
            lowered_title = title.lower()
            if ('/_verify' in current_url
                    or 'verify you are human' in lowered_title
                    or 'bekræft, at du er et menneske' in lowered_title):
                logger.error(
                    'Stored auth state was rejected by the Cloudflare human check '
                    f'(url={current_url}, title={title!r}). The clearance cookie is '
                    'probably expired or bound to a different IP/User-Agent.'
                )
                return False
            if not page_shows_authenticated_course(page, response):
                logger.error(
                    'Stored auth state did not reach an authenticated course page '
                    f'(url={current_url}, title={title!r})'
                )
                return False

            refreshed_ua = None
            try:
                refreshed_ua = page.evaluate('navigator.userAgent')
            except Exception:
                pass
            if not isinstance(refreshed_ua, str) or not refreshed_ua:
                refreshed_ua = user_agent
            refreshed = bundle_from_playwright_cookies(context.cookies(), refreshed_ua)
            if not session_cookie(refreshed):
                logger.error('Stored auth state validation lost the ASP.NET_SessionId cookie')
                return False
            write_auth_state(config.paths.secret_file, refreshed)
            logger.info(f'SUCCESS: Stored auth state accepted; saved to {config.paths.secret_file}')
            if after_login is not None:
                after_login(browser, context, session_cookie(refreshed))
            return True
        except Exception as exc:
            logger.error(f'CRITICAL ERROR validating stored auth state: {exc}')
            return False
        finally:
            browser.close()


def authenticate(after_login=None) -> bool:
    """
    Authenticate with DTU and save session cookie.

    Reads credentials from DTU_USERNAME and DTU_PASSWORD environment variables,
    performs automated login via Playwright, and saves the session cookie to secret.txt.

    Returns:
        True if authentication successful, False otherwise
    """
    provided_state = _load_provided_auth_state()
    if provided_state is not None and _restore_auth_state(provided_state, after_login):
        return True

    # Get credentials from environment variables
    username = os.environ.get("DTU_USERNAME")
    password = os.environ.get("DTU_PASSWORD")

    if not username or not password:
        logger.error("DTU_USERNAME and DTU_PASSWORD environment variables must be set")
        return False

    # Use forceLogin to help trigger the redirect
    url = "https://kurser.dtu.dk/?forceLogin=true"

    with sync_playwright() as p:
        logger.info("Launching browser...")
        # Add user_agent to look like a real browser
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        try:
            logger.info(f"Navigating to {url}...")
            page.goto(url, wait_until="domcontentloaded", timeout=60000)

            # Check if we are already on the login page
            if "sts.ait.dtu.dk" not in page.url and "auth.dtu.dk" not in page.url:
                logger.info("Not on login page yet. Searching for 'Log in' button...")

                # DTU often has a 'Log på' or 'Log in' link in the header
                login_button = page.locator("a", has_text="Log på").or_(
                    page.locator("a", has_text="Log in")
                )

                if login_button.count() > 0 and login_button.first.is_visible():
                    logger.info("Clicking 'Log in' button to trigger redirect...")
                    login_button.first.click()
                else:
                    logger.info("No login button found. Assuming automatic redirect...")

            # Handle ADFS Login Form
            logger.info("Waiting for login fields...")

            # ADFS usually uses 'userNameInput' or 'UserName'
            username_selector = 'input[id="userNameInput"], input[name="UserName"], input[name="username"], input[type="email"]'

            # Wait for the redirect to the identity provider (not a fixed host) to start
            try:
                page.wait_for_url(lambda u: urlsplit(u).hostname != "kurser.dtu.dk", timeout=30000)
            except Exception:
                logger.warning(f"No redirect away from course site; url={page.url}")
                # Retry by navigating directly to the login endpoint
                page.goto("https://kurser.dtu.dk/Account/Login", wait_until="domcontentloaded", timeout=60000)

            logger.info(f"Login page: {page.url} (title: {page.title()!r})")
            page.wait_for_selector(username_selector, state="visible", timeout=60000)

            logger.info(f"Found username field. Logging in as {username}...")
            page.locator(username_selector).first.fill(username)

            # Microsoft Entra style two-step flow: username first, then password
            password_selector = 'input[id="passwordInput"], input[name="Password"], input[name="password"], input[name="passwd"], input[type="password"]'
            if page.locator(password_selector).first.is_hidden():
                page.keyboard.press("Enter")
                page.wait_for_selector(password_selector, state="visible", timeout=30000)

            page.locator(password_selector).first.fill(password)

            logger.info("Submitting login form...")
            submit_selector = 'span[id="submitButton"], button[id="submitButton"], input[type="submit"], button[type="submit"]'

            # Try clicking submit button, otherwise press Enter
            if page.locator(submit_selector).count() > 0:
                page.click(submit_selector)
            else:
                page.keyboard.press("Enter")

            # Wait for the redirect or the optional "Stay signed in?" prompt
            logger.info("Waiting for redirect back to course site...")
            deadline = time.monotonic() + 60
            prompt = page.locator('input[id="idSIButton9"]')
            prompt_dismissed = False
            while True:
                remaining = max(1, (deadline - time.monotonic()) * 1000)
                try:
                    page.wait_for_url(
                        lambda u: urlsplit(u).hostname == "kurser.dtu.dk",
                        timeout=remaining if prompt_dismissed else min(1000, remaining),
                    )
                    break
                except PlaywrightTimeoutError:
                    remaining = (deadline - time.monotonic()) * 1000
                    if remaining <= 0:
                        raise
                    if not prompt_dismissed and prompt.is_visible():
                        prompt.click(timeout=max(1, remaining))
                        prompt_dismissed = True

            # Extract Cookie
            cookies = context.cookies()
            session_cookie_value = next((c["value"] for c in cookies if c["name"] == "ASP.NET_SessionId"), None)

            if session_cookie_value:
                logger.info("SUCCESS: Session cookie found!")
                try:
                    user_agent = page.evaluate("navigator.userAgent")
                except Exception:
                    user_agent = None
                if not isinstance(user_agent, str) or not user_agent:
                    user_agent = None
                bundle = bundle_from_playwright_cookies(cookies, user_agent)
                write_auth_state(config.paths.secret_file, bundle)
                logger.info(f"Cookie saved to {config.paths.secret_file}")
                if after_login is not None:
                    after_login(browser, context, session_cookie_value)
                return True
            else:
                logger.error("FAILURE: Login flow finished, but ASP.NET_SessionId cookie was not found")
                logger.debug(f"Cookies present: {[c['name'] for c in cookies]}")
                return False

        except Exception as e:
            logger.error(f"CRITICAL ERROR: {e}")
            logger.error(f"Current url: {page.url}")
            # Save screenshot for debugging
            screenshot_path = config.paths.root_dir / "login_error.png"
            page.screenshot(path=str(screenshot_path))
            logger.error(f"Screenshot saved to {screenshot_path}")
            return False

        finally:
            browser.close()


def main():
    """Main entry point for authentication."""
    success = authenticate()
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
