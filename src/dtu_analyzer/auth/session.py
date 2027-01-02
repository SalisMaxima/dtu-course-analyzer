"""Shared loading of DTU session cookies and Cloudflare clearance state.

``secret.txt`` historically held only the raw ASP.NET_SessionId value.  It may
now also hold a JSON auth-state bundle (all cookies for kurser.dtu.dk plus the
matching browser User-Agent) so requests can reuse a verified Cloudflare
session.  Plain legacy values remain supported.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

COURSE_HOST = "kurser.dtu.dk"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_COOKIE_FIELDS = (
    "name",
    "value",
    "domain",
    "path",
    "expires",
    "httpOnly",
    "secure",
    "sameSite",
)


class AuthStateError(ValueError):
    """Raised when a stored auth state cannot be parsed."""


def cookie_applies_to_host(cookie: dict, host: str = COURSE_HOST) -> bool:
    """Return True when a Playwright-style cookie is sent to ``host``."""
    domain = str(cookie.get("domain") or host).lstrip(".").lower()
    host = host.lower()
    return host == domain or host.endswith("." + domain)


def normalize_auth_state(data) -> dict:
    """Normalize a JSON bundle or legacy raw session id into a state dict."""
    if isinstance(data, str):
        raw = data.strip()
        if not raw:
            raise AuthStateError("Auth state is empty")
        if not raw.startswith("{"):
            return {
                "version": 1,
                "saved_at": None,
                "user_agent": None,
                "cookies": [
                    {
                        "name": "ASP.NET_SessionId",
                        "value": raw,
                        "domain": COURSE_HOST,
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    }
                ],
            }
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AuthStateError(f"Auth state is not valid JSON: {exc}") from exc
    elif isinstance(data, dict):
        parsed = data
    else:
        raise AuthStateError("Auth state must be a JSON string or object")

    if not isinstance(parsed, dict):
        raise AuthStateError("Auth state JSON must be an object")

    # Accept a wrapper that nests a Playwright storage_state object.
    outer_ua = parsed.get("user_agent")
    outer_saved_at = parsed.get("saved_at")
    storage_state = parsed.get("storage_state")
    if isinstance(storage_state, dict):
        parsed = {
            **storage_state,
            "user_agent": storage_state.get("user_agent") or outer_ua,
            "saved_at": storage_state.get("saved_at") or outer_saved_at,
        }

    raw_cookies = parsed.get("cookies")
    if raw_cookies is None and isinstance(parsed.get("cookie_dict"), dict):
        raw_cookies = [
            {"name": name, "value": value, "domain": COURSE_HOST, "path": "/"}
            for name, value in parsed["cookie_dict"].items()
        ]
    if raw_cookies is None and parsed.get("session_cookie"):
        raw_cookies = [
            {
                "name": "ASP.NET_SessionId",
                "value": str(parsed["session_cookie"]),
                "domain": COURSE_HOST,
                "path": "/",
            }
        ]
    if not isinstance(raw_cookies, list):
        raise AuthStateError("Auth state must contain a 'cookies' list")

    cookies = []
    for cookie in raw_cookies:
        if (
            not isinstance(cookie, dict)
            or not cookie.get("name")
            or "value" not in cookie
            or not isinstance(cookie["value"], str)
        ):
            continue
        item = {key: cookie[key] for key in _COOKIE_FIELDS if key in cookie}
        item.setdefault("domain", COURSE_HOST)
        item.setdefault("path", "/")
        cookies.append(item)

    if not cookies:
        raise AuthStateError("Auth state contains no usable cookies")

    return {
        "version": parsed.get("version", 1),
        "saved_at": parsed.get("saved_at"),
        "user_agent": parsed.get("user_agent"),
        "cookies": cookies,
    }


def parse_auth_state_value(value: str) -> dict:
    """Parse raw JSON or base64-encoded JSON auth state from an env secret."""
    raw = (value or "").strip()
    if not raw:
        raise AuthStateError("Auth state value is empty")
    if raw.startswith("{"):
        return normalize_auth_state(raw)
    compact = "".join(raw.split())
    padded = compact + "=" * ((4 - len(compact) % 4) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise AuthStateError(f"Auth state is not valid base64 JSON: {exc}") from exc
    if not decoded.lstrip().startswith("{"):
        raise AuthStateError("Base64 auth state does not decode to a JSON object")
    return normalize_auth_state(decoded)


def load_auth_state(path) -> dict:
    """Load auth state from a file, supporting legacy plain session ids."""
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise
    if not raw:
        raise AuthStateError(f"{path} is empty")
    return normalize_auth_state(raw)


def write_private_text(path, content: str, encoding: str = "utf-8") -> None:
    """Write sensitive text to ``path`` with 0600 permissions before writing."""
    path = Path(path)
    if os.name == "posix":
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.ftruncate(fd, 0)
            with os.fdopen(fd, "w", encoding=encoding) as handle:
                fd = -1
                handle.write(content)
        finally:
            if fd >= 0:
                os.close(fd)
    else:
        path.write_text(content, encoding=encoding)


def write_auth_state(path, state: dict) -> None:
    """Persist a normalized auth state bundle to ``path`` with 0600 perms."""
    payload = json.dumps(normalize_auth_state(state), indent=2, sort_keys=True) + "\n"
    write_private_text(path, payload, encoding="utf-8")


def cookie_dict(state: dict, host: str = COURSE_HOST) -> dict[str, str]:
    """Return simple name->value cookies applicable to ``host``."""
    return {
        cookie["name"]: cookie["value"]
        for cookie in state.get("cookies", [])
        if cookie_applies_to_host(cookie, host) and cookie.get("name") and "value" in cookie
    }


def session_cookie(state: dict) -> str | None:
    """Return the ASP.NET_SessionId value from an auth state, if present."""
    return cookie_dict(state).get("ASP.NET_SessionId")


def session_user_agent(state: dict, default: str = DEFAULT_USER_AGENT) -> str:
    """Return the User-Agent that matches the stored clearance cookie."""
    return state.get("user_agent") or default


def playwright_cookies(state: dict, host: str = COURSE_HOST) -> list[dict]:
    """Convert stored cookies into the shape accepted by context.add_cookies."""
    result = []
    for cookie in state.get("cookies", []):
        if not cookie_applies_to_host(cookie, host):
            continue
        item = {key: cookie[key] for key in _COOKIE_FIELDS if key in cookie}
        item["domain"] = cookie.get("domain") or host
        item["path"] = cookie.get("path") or "/"
        expires = item.get("expires")
        if expires is not None:
            try:
                expires = float(expires)
            except (TypeError, ValueError):
                expires = None
            if expires is not None and expires > 0:
                item["expires"] = expires
            else:
                item.pop("expires", None)
        if "httpOnly" in item:
            item["httpOnly"] = bool(item["httpOnly"])
        if "secure" in item:
            item["secure"] = bool(item["secure"])
        if item.get("sameSite") not in ("Strict", "Lax", "None"):
            item.pop("sameSite", None)
        result.append(item)
    return result


def host_scoped_aiohttp_cookie_jar(state: dict, url: str = f"https://{COURSE_HOST}"):
    """Return an aiohttp CookieJar with secure, host-only course cookies."""
    import aiohttp
    from http.cookies import SimpleCookie
    from yarl import URL

    host = urlsplit(url).hostname or COURSE_HOST
    jar = aiohttp.CookieJar()
    scoped = SimpleCookie()
    for name, value in cookie_dict(state, host).items():
        scoped[name] = value
        scoped[name]["secure"] = True
    jar.update_cookies(scoped, response_url=URL(url))
    return jar


def page_shows_authenticated_course(page, response=None, course: str = "01001") -> bool:
    """Return True only for a real, logged-in course page (no challenge/wrapper)."""
    if response is not None and not getattr(response, "ok", False):
        return False
    try:
        url = page.url
        title = page.title().lower()
    except Exception:
        return False
    if urlsplit(url).hostname != COURSE_HOST or "/_verify" in url:
        return False
    if "verify you are human" in title or "bekræft, at du er et menneske" in title:
        return False
    try:
        if page.locator('input[type="password"], input[id="userNameInput"]').count() > 0:
            return False
        if page.locator('iframe[src*="forceLogin"]').count() > 0:
            return False
        login_links = page.locator('a', has_text="Log på").or_(
            page.locator('a', has_text="Log in")
        )
        if login_links.count() > 0:
            return False
        logout_links = page.locator('a', has_text="Log ud").or_(
            page.locator('a', has_text="Log out")
        )
        if logout_links.count() == 0:
            return False
        content = page.content()
    except Exception:
        return False
    return isinstance(content, str) and course in content


def bundle_from_playwright_cookies(cookies: list[dict], user_agent: str | None = None,
                                   host: str = COURSE_HOST) -> dict:
    """Build a normalized auth-state bundle from Playwright context cookies."""
    filtered = [
        {key: cookie[key] for key in _COOKIE_FIELDS if key in cookie}
        for cookie in cookies
        if cookie_applies_to_host(cookie, host)
    ]
    return normalize_auth_state({
        "version": 1,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "user_agent": user_agent,
        "cookies": filtered,
    })
