"""Interactively capture a DTU/Cloudflare auth state for GitHub Actions.

Run this on a machine with a real display where you can complete DTU's
Cloudflare Turnstile check and log in.  It saves all cookies for
kurser.dtu.dk (including cf_clearance and ASP.NET_SessionId) together with the
browser User-Agent.  Upload that bundle as the ``DTU_AUTH_STATE`` repository
secret (base64) and the workflow can restore it instead of logging in from a
GitHub-hosted runner.
"""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from ..auth.session import (
    bundle_from_playwright_cookies,
    page_shows_authenticated_course,
    session_cookie,
    write_auth_state,
)
from ..config import config

LOGIN_URL = "https://kurser.dtu.dk/?forceLogin=true"
VERIFY_URL = "https://kurser.dtu.dk/course/01001/info"
DEFAULT_REPO = "SalisMaxima/dtu-course-analyzer"
SECRET_NAME = "DTU_AUTH_STATE"


def _is_challenge(page) -> bool:
    title = ''
    try:
        title = page.title().lower()
    except Exception:
        pass
    return (
        '/_verify' in page.url
        or 'verify you are human' in title
        or 'bekræft, at du er et menneske' in title
    )


def capture(timeout: int) -> dict:
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=['--disable-blink-features=AutomationControlled'],
        )
        context = browser.new_context(
            locale='da-DK',
            timezone_id='Europe/Copenhagen',
            viewport=None,
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()
        try:
            print(f'Opening {LOGIN_URL} ...')
            page.goto(LOGIN_URL, wait_until='domcontentloaded', timeout=60000)
            print('In the browser window:')
            print('  1. Complete the "Bekræft, at du er et menneske" check.')
            print('  2. Log in with your DTU credentials.')
            print(f'Waiting up to {timeout}s for login to complete...')
            deadline = time.monotonic() + timeout
            last_status = ''
            while time.monotonic() < deadline:
                cookies = context.cookies()
                has_session = any(c['name'] == 'ASP.NET_SessionId' for c in cookies)
                host = urlsplit(page.url).hostname
                if has_session and host == 'kurser.dtu.dk' and not _is_challenge(page):
                    try:
                        if page.locator('input[type="password"]').count() == 0:
                            login_links = page.locator('a', has_text='Log på').or_(
                                page.locator('a', has_text='Log in')
                            )
                            logout_links = page.locator('a', has_text='Log ud').or_(
                                page.locator('a', has_text='Log out')
                            )
                            if login_links.count() == 0 and logout_links.count() > 0:
                                status = f'logged in at {page.url}'
                                if status != last_status:
                                    print(status)
                                    last_status = status
                                response = page.goto(
                                    VERIFY_URL, wait_until='domcontentloaded', timeout=60000
                                )
                                page.wait_for_timeout(2000)
                                if page_shows_authenticated_course(page, response, '01001'):
                                    break
                    except Exception:
                        pass
                page.wait_for_timeout(2000)
            else:
                raise TimeoutError('Timed out waiting for DTU login/challenge completion')

            cookies = context.cookies()
            user_agent = page.evaluate('navigator.userAgent')
            state = bundle_from_playwright_cookies(cookies, user_agent)
            if not session_cookie(state):
                raise RuntimeError('No ASP.NET_SessionId cookie found after login')
            return state
        finally:
            browser.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output', default=None,
        help='Where to save the JSON auth state (default: ~/dtu-auth-state.json)',
    )
    parser.add_argument(
        '--keep-files', action='store_true',
        help='Keep local auth-state files even after --set-secret succeeds',
    )
    parser.add_argument(
        '--timeout', type=int, default=600,
        help='Seconds to wait for manual browser login (default: %(default)s)',
    )
    parser.add_argument(
        '--set-secret', action='store_true',
        help=f'Upload the base64 state as the {SECRET_NAME} GitHub secret via gh',
    )
    parser.add_argument(
        '--repo', default=DEFAULT_REPO,
        help=f'GitHub repo for --set-secret (default: {DEFAULT_REPO})',
    )
    parser.add_argument(
        '--write-local-secret', action='store_true',
        help='Also write the bundle to local secret.txt for local scraper runs',
    )
    args = parser.parse_args(argv)

    try:
        state = capture(args.timeout)
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1

    output = Path(args.output) if args.output else Path.home() / 'dtu-auth-state.json'
    write_auth_state(output, state)
    encoded = base64.b64encode(output.read_bytes()).decode('ascii')
    b64_path = output.with_name(output.name + '.b64')
    b64_path.write_text(encoded, encoding='ascii')
    try:
        os.chmod(b64_path, 0o600)
    except OSError:
        pass
    print(f'Saved auth state to {output}')
    print(f'Saved base64 secret payload to {b64_path}')

    if args.write_local_secret:
        write_auth_state(config.paths.secret_file, state)
        print(f'Wrote local scraper session bundle to {config.paths.secret_file}')

    if args.set_secret:
        try:
            subprocess.run(
                ['gh', 'secret', 'set', SECRET_NAME, '--repo', args.repo],
                input=encoded,
                text=True,
                check=True,
            )
            print(f'Updated GitHub secret {SECRET_NAME} in {args.repo}')
            if not args.keep_files:
                for path in (output, b64_path):
                    try:
                        path.unlink()
                    except OSError:
                        pass
                print('Removed local auth-state files (use --keep-files to keep them)')
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f'ERROR: failed to set GitHub secret: {exc}', file=sys.stderr)
            print(
                f'Run manually: gh secret set {SECRET_NAME} --repo {args.repo} < {b64_path}',
                file=sys.stderr,
            )
            return 1
    else:
        print(
            f'Upload with: gh secret set {SECRET_NAME} --repo {args.repo} < {b64_path}'
        )
    return 0


if __name__ == '__main__':
    sys.exit(main())
