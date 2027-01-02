from unittest.mock import MagicMock

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from dtu_analyzer.auth import authenticator
from dtu_analyzer.auth.session import load_auth_state, session_cookie


@pytest.mark.parametrize(
    "prompt_at,redirect_at,prompt_redirects,expected",
    [
        (8, None, True, True),
        (59, None, True, True),
        (8, None, False, False),
        (None, 8, False, True),
        (None, None, False, False),
    ],
)
def test_login_waits_for_redirect_or_delayed_prompt(
    monkeypatch, tmp_path, prompt_at, redirect_at, prompt_redirects, expected
):
    clock = [0.0]
    idp_url = (
        "https://sts.ait.dtu.dk/adfs/ls/"
        "?wa=wsignin1.0&wtrealm=https%3A%2F%2Fkurser.dtu.dk%2F"
    )
    page = MagicMock()
    page.url = idp_url
    page.title.return_value = "Sign in"
    prompt = MagicMock()
    prompt.is_visible.side_effect = lambda: prompt_at is not None and clock[0] >= prompt_at
    page.locator.side_effect = lambda selector, **kwargs: (
        prompt if selector == 'input[id="idSIButton9"]' else MagicMock(
            first=MagicMock(is_hidden=MagicMock(return_value=False)),
            count=MagicMock(return_value=1),
        )
    )

    def wait_for_url(predicate, timeout):
        if predicate(page.url):
            return
        clock[0] += timeout / 1000
        if redirect_at is not None and clock[0] >= redirect_at:
            page.url = "https://kurser.dtu.dk/"
            assert predicate(page.url)
            return
        raise PlaywrightTimeoutError("Timed out")

    def click_prompt(timeout):
        assert timeout <= (60 - clock[0]) * 1000
        if prompt_redirects:
            page.url = "https://kurser.dtu.dk/"

    page.wait_for_url.side_effect = wait_for_url
    prompt.click.side_effect = click_prompt
    context = MagicMock()
    context.new_page.return_value = page
    context.cookies.return_value = [{"name": "ASP.NET_SessionId", "value": "test-session"}]
    browser = MagicMock()
    browser.new_context.return_value = context
    playwright = MagicMock()
    playwright.chromium.launch.return_value = browser
    manager = MagicMock()
    manager.__enter__.return_value = playwright
    monkeypatch.setattr(authenticator, "sync_playwright", lambda: manager)
    monkeypatch.setattr(authenticator.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(authenticator.config.paths, "root_dir", tmp_path)
    monkeypatch.setenv("DTU_USERNAME", "test-user")
    monkeypatch.setenv("DTU_PASSWORD", "test-password")
    monkeypatch.delenv("DTU_AUTH_STATE", raising=False)
    monkeypatch.delenv("DTU_AUTH_STATE_FILE", raising=False)

    assert authenticator.authenticate() is expected
    assert page.goto.call_count == 1
    assert prompt.click.call_count == (1 if prompt_at is not None else 0)
    assert clock[0] <= 60
    if expected:
        state = load_auth_state(tmp_path / "secret.txt")
        assert session_cookie(state) == "test-session"
    else:
        assert not (tmp_path / "secret.txt").exists()
