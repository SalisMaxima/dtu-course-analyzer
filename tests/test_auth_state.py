import base64
import os
import stat
from unittest.mock import MagicMock

import pytest

from dtu_analyzer.auth import authenticator
from dtu_analyzer.auth.session import (
    AuthStateError,
    cookie_dict,
    host_scoped_aiohttp_cookie_jar,
    load_auth_state,
    parse_auth_state_value,
    playwright_cookies,
    session_cookie,
    session_user_agent,
    write_auth_state,
    write_private_text,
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


def _logged_in_page():
    page = MagicMock()
    page.url = "https://kurser.dtu.dk/course/01001/info"
    page.title.return_value = "Course"
    page.evaluate.return_value = "Mozilla/5.0 Test"
    page.content.return_value = "<html>01001 Matematik 1a <a>Log ud</a></html>"

    def locator(selector, **kwargs):
        item = MagicMock()
        text = kwargs.get("has_text")
        if text == "Log ud":
            item.count.return_value = 1
        else:
            item.count.return_value = 0
        item.or_.return_value = item
        return item

    page.locator.side_effect = locator
    page.goto.return_value = MagicMock(ok=True)
    return page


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
    page = _logged_in_page()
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
    callback = MagicMock()

    assert authenticator._restore_auth_state(state, callback) is True
    saved = load_auth_state(tmp_path / "secret.txt")
    assert session_cookie(saved) == "aspnet"
    context.add_cookies.assert_called_once()
    callback.assert_called_once()
    assert callback.call_args.args[0] is browser
    assert callback.call_args.args[2] == "aspnet"


def test_restore_auth_state_rejects_login_page(monkeypatch, tmp_path):
    state = {
        "cookies": [
            {
                "name": "ASP.NET_SessionId",
                "value": "aspnet",
                "domain": "kurser.dtu.dk",
                "path": "/",
            }
        ],
    }
    page = _logged_in_page()
    page.content.return_value = "<html><a>Log på</a> 01001</html>"

    def locator(selector, **kwargs):
        item = MagicMock()
        item.count.return_value = 1 if kwargs.get("has_text") == "Log på" else 0
        item.or_.return_value = item
        return item

    page.locator.side_effect = locator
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


def test_rejects_invalid_cookie_entries_and_non_json_base64(tmp_path):
    path = tmp_path / "secret.txt"
    path.write_text(
        '{"cookies": [{"name": "bad"}, {"name": "x", "value": 5}, '
        '{"name": "ASP.NET_SessionId", "value": "ok"}]}'
    )
    state = load_auth_state(path)
    assert cookie_dict(state) == {"ASP.NET_SessionId": "ok"}

    with pytest.raises(AuthStateError):
        parse_auth_state_value(base64.b64encode(b"not-json").decode("ascii"))


@pytest.mark.asyncio
async def test_host_scoped_aiohttp_jar_keeps_secure_course_scope():
    from yarl import URL

    state = {
        "cookies": [
            {
                "name": "ASP.NET_SessionId",
                "value": "aspnet",
                "domain": "kurser.dtu.dk",
                "path": "/",
            }
        ]
    }
    jar = host_scoped_aiohttp_cookie_jar(state)
    assert jar.filter_cookies(URL("https://kurser.dtu.dk/course/01001"))
    assert not jar.filter_cookies(URL("http://kurser.dtu.dk/course/01001"))
    assert not jar.filter_cookies(URL("https://karakterer.dtu.dk/Histogram/1/01001/X"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_write_private_text_restricts_new_and_existing_files(monkeypatch, tmp_path):
    new_file = tmp_path / "new.b64"
    write_private_text(new_file, "secret-payload", encoding="ascii")
    assert stat.S_IMODE(new_file.stat().st_mode) == 0o600
    assert new_file.read_text(encoding="ascii") == "secret-payload"

    existing = tmp_path / "existing.json"
    existing.write_text("old", encoding="utf-8")
    os.chmod(existing, 0o644)
    write_auth_state(existing, {"cookies": [{"name": "ASP.NET_SessionId", "value": "ok"}]})
    assert stat.S_IMODE(existing.stat().st_mode) == 0o600

    failing = tmp_path / "cannot-chmod.txt"
    failing.write_text("previous", encoding="utf-8")
    os.chmod(failing, 0o644)

    def fail_fchmod(fd, mode):
        raise PermissionError("chmod denied")

    monkeypatch.setattr(os, "fchmod", fail_fchmod)
    with pytest.raises(PermissionError):
        write_private_text(failing, "new-secret")
    assert failing.read_text(encoding="utf-8") == "previous"
