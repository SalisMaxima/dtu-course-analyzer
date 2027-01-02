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
from datetime import datetime, timezone
from pathlib import Path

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
_PLAYWRIGHT_FIELDS = (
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
        parsed = {**storage_state, "user_agent": outer_ua or parsed.get("user_agent"),
                  "saved_at": outer_saved_at or parsed.get("saved_at")}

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
        if not isinstance(cookie, dict) or not cookie.get("name"):
            continue
        item = {key: cookie[key] for key in _COOKIE_FIELDS if key in cookie}
        item.setdefault("domain", COURSE_HOST)
        item.setdefault("path", "/")
        cookies.append(item)

    if not cookies:
        raise AuthStateError("Auth state contains no usable cookies")

    return {
        "version": parsed.get("version", 1),
        "saved_at": parsed.get("saved_at") or outer_saved_at,
        "user_agent": parsed.get("user_agent") or outer_ua,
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


def write_auth_state(path, state: dict) -> None:
    """Persist a normalized auth state bundle to ``path``."""
    Path(path).write_text(
        json.dumps(normalize_auth_state(state), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def cookie_dict(state: dict, host: str = COURSE_HOST) -> dict[str, str]:
    """Return simple name->value cookies applicable to ``host``."""
    return {
        cookie["name"]: cookie["value"]
        for cookie in state.get("cookies", [])
        if cookie_applies_to_host(cookie, host)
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
        item = {key: cookie[key] for key in _PLAYWRIGHT_FIELDS if key in cookie}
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
