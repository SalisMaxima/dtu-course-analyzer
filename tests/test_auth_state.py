import base64
import json
from unittest.mock import MagicMock

from dtu_analyzer.auth import authenticator
from dtu_analyzer.auth.session import (
    cookie_dict,
    load_auth_state,
    parse_auth_state_value,
    playwright_cookies,
    session_cookie,
    session_user_agent,
    write_auth_state,
)


def test_legacy_plain_secret_is_supported(tmp_path):
    path = tmp_path / "secret.txt"
    path.write_text("legacy-session", encoding="utf-8")

    state = load_auth_state(path)

    assert session_cookie(state) == "legacy-session"
    assert cookie_dict(state) == {"ASP.NET_SessionId": "legacy-session"}


def test_base64_bundle_roundtrip_preserves_clearance_cookie(tmp_path):
    state = {
        "version": 1,
        "user_agent": "Mozilla/5.0 Test",
        "cookies": [
            {
                "name": "ASP.NET_SessionId",
                "value": "aspnet",
                "domain": "kurser.dtu.dk",
                "path": "/",
                "secure": True,
                "httpOnly": True,
            },
            {
                "name": "cf_clearance",
                "value": "clearance",
                "domain": ".kurser.dtu.dk",
                "path": "/",
                "secure": True,
            },
            {
                "name": "other",
                "value": "ignore-me",
                "domain": "example.com",
                "path": "/",
            },
        ],
    }
    path = tmp_path / "auth.json"
    write_auth_state(path, state)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")

    parsed = parse_auth_state_value(encoded)

    assert session_cookie(parsed) == "aspnet"
    assert cookie_dict(parsed) == {
        "ASP.NET_SessionId": "aspnet",
        "cf_clearance": "clearance",
    }
    assert session_user_agent(parsed) == "Mozilla/5.0 Test"
    converted = playwright_cookies(parsed)
    assert [c["name"] for c in converted] == ["ASP.NET_SessionId", "cf_clearance"]
    assert all(c["domain"].endswith("kurser.dtu.dk") for c in converted)


def test_restore_auth_state_rejects_cloudflare_challenge(monkeypatch, tmp_path):
    state = {
        "user_agent": "Mozilla/5.0 Test",
        "cookies": [
            {
                "name": "ASP.NET_SessionId",
                "value": "aspnet",
                "domain": "kurser.dtu.dk",
                "path": "/",
            }
        ],
    }
    page = MagicMock()
    page.url = "https://kurser.dtu.dk/_verify/?returnTo=%2F"
    page.title.return_value = "Bekræft, at du er et menneske"
    context = MagicMock()
    context.new_page.return_value = page
    browser = MagicMock()
    browser.new_context.return_value = context
    playwright = MagicMock()
    playwright.chromium.launch.return_value = browser
    manager = MagicMock()
    manager.__enter__.return_value = playwright
    monkeypatch.setattr(authenticator, "sync_playwright", lambda: manager)
    monkeypatch.setattr(authenticator.config.paths, "root_dir", tmp_path)

    assert authenticator._restore_auth_state(state) is False
    assert not (tmp_path / "secret.txt").exists()


def test_restore_auth_state_accepts_valid_session(monkeypatch, tmp_path):
    state = {
        "user_agent": "Mozilla/5.0 Test",
        "cookies": [
            {
                "name": "ASP.NET_SessionId",
                "value": "aspnet",
                "domain": "kurser.dtu.dk",
                "path": "/",
            }
        ],
    }
    page = MagicMock()
    page.url = "https://kurser.dtu.dk/course/01001/info"
    page.title.return_value = "Course"
    page.evaluate.return_value = "Mozilla/5.0 Test"
    page.locator.return_value.count.return_value = 0
    context = MagicMock()
    context.new_page.return_value = page
    context.cookies.return_value = state["cookies"]
    browser = MagicMock()
    browser.new_context.return_value = context
    playwright = MagicMock()
    playwright.chromium.launch.return_value = browser
    manager = MagicMock()
    manager.__enter__.return_value = playwright
    monkeypatch.setattr(authenticator, "sync_playwright", lambda: manager)
    monkeypatch.setattr(authenticator.config.paths, "root_dir", tmp_path)

    assert authenticator._restore_auth_state(state) is True
    saved = load_auth_state(tmp_path / "secret.txt")
    assert session_cookie(saved) == "aspnet"
    context.add_cookies.assert_called_once()
