"""Tests for ess_microsoft_graph_explorer.token. No real browser is launched."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from playwright.sync_api import Error as PlaywrightError

from ess_microsoft_graph_explorer import token as token_module
from ess_microsoft_graph_explorer.exceptions import (
    GraphExplorerError,
    SignInRequiredError,
)
from ess_microsoft_graph_explorer.token import (
    GRAPH_EXPLORER_URL,
    _BearerCatcher,
    get_token,
    token_expiry,
)

_EXP = 1_800_000_000


def _jwt(claims: dict | None = None) -> str:
    def encode(part: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")

    return f"{encode({'alg': 'none'})}.{encode(claims or {'exp': _EXP})}.sig"


def _request(url: str, authorization: str | None = None) -> SimpleNamespace:
    headers = {"authorization": authorization} if authorization else {}
    return SimpleNamespace(url=url, headers=headers)


class TestBearerCatcher:
    def test_keeps_bearer_token_sent_to_graph(self):
        catcher = _BearerCatcher()
        catcher(_request("https://graph.microsoft.com/v1.0/me", "Bearer abc"))
        assert catcher.token == "abc"

    def test_scheme_is_case_insensitive(self):
        catcher = _BearerCatcher()
        catcher(_request("https://graph.microsoft.com/v1.0/me", "bearer abc"))
        assert catcher.token == "abc"

    def test_keeps_the_first_token(self):
        catcher = _BearerCatcher()
        catcher(_request("https://graph.microsoft.com/v1.0/me", "Bearer first"))
        catcher(_request("https://graph.microsoft.com/v1.0/me", "Bearer second"))
        assert catcher.token == "first"

    @pytest.mark.parametrize(
        ("url", "authorization"),
        [
            ("https://login.microsoftonline.com/token", "Bearer abc"),
            ("https://graph.microsoft.com.example.com/me", "Bearer abc"),
            ("https://graph.microsoft.com/v1.0/me", None),
            ("https://graph.microsoft.com/v1.0/me", "Basic abc"),
            ("https://graph.microsoft.com/v1.0/me", "Bearer "),
        ],
    )
    def test_ignores_other_requests(self, url, authorization):
        catcher = _BearerCatcher()
        catcher(_request(url, authorization))
        assert catcher.token is None


class TestTokenExpiry:
    def test_reads_exp_as_utc(self):
        assert token_expiry(_jwt()) == datetime.fromtimestamp(_EXP, timezone.utc)

    @pytest.mark.parametrize(
        "token", ["not-a-jwt", "a.!!!.c", _jwt({"sub": "x"}), _jwt({"exp": "soon"})]
    )
    def test_unreadable_token_raises(self, token):
        with pytest.raises(GraphExplorerError, match="not a readable JWT"):
            token_expiry(token)


class _FakeBrowser:
    """Stands in for BrowserSession; replays requests the page would send."""

    def __init__(
        self,
        *,
        on_load: list[SimpleNamespace] = (),
        on_sign_in: list[SimpleNamespace] = (),
    ) -> None:
        self.listeners: list[Callable] = []
        self.on_load = list(on_load)
        self.on_sign_in = list(on_sign_in)
        self.context = SimpleNamespace(on=self._on)
        self.page = MagicMock()
        self.page.goto.side_effect = lambda *args, **kwargs: self._send(self.on_load)
        sign_in = MagicMock()
        sign_in.count.return_value = 1
        sign_in.first.click.side_effect = lambda: self._send(self.on_sign_in)
        self.page.get_by_role.return_value = sign_in
        self.headed: bool | None = None

    def _on(self, event: str, listener: Callable) -> None:
        assert event == "request"
        self.listeners.append(listener)

    def _send(self, requests: list[SimpleNamespace]) -> None:
        for request in requests:
            for listener in self.listeners:
                listener(request)

    def __call__(self, *, headed: bool, profile_dir: object) -> _FakeBrowser:
        self.headed = headed
        return self

    def __enter__(self) -> _FakeBrowser:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def new_page(self) -> MagicMock:
        return self.page


@pytest.fixture(autouse=True)
def _no_waiting():
    with (
        patch.object(token_module, "_SIGNED_IN_WAIT_MS", 0),
        patch.object(token_module, "_POLL_MS", 0),
    ):
        yield


def _graph_request() -> SimpleNamespace:
    return _request("https://graph.microsoft.com/v1.0/me", f"Bearer {_jwt()}")


class TestGetToken:
    def test_signed_in_session_returns_token_headless(self):
        browser = _FakeBrowser(on_load=[_graph_request()])
        with patch.object(token_module, "BrowserSession", browser):
            result = get_token()

        assert result.access_token == _jwt()
        assert result.expires_at == datetime.fromtimestamp(_EXP, timezone.utc)
        assert browser.headed is False
        assert browser.page.goto.call_args.args[0] == GRAPH_EXPLORER_URL
        browser.page.get_by_role.assert_not_called()

    def test_signed_out_headless_raises_sign_in_required(self):
        browser = _FakeBrowser()
        with (
            patch.object(token_module, "BrowserSession", browser),
            pytest.raises(SignInRequiredError, match="signed out"),
        ):
            get_token()
        browser.page.get_by_role.assert_not_called()

    def test_signed_out_headed_clicks_sign_in_and_waits(self):
        browser = _FakeBrowser(on_sign_in=[_graph_request()])
        with patch.object(token_module, "BrowserSession", browser):
            result = get_token(headed=True)

        assert result.access_token == _jwt()
        browser.page.get_by_role.assert_called_once_with("button", name="Sign in")

    def test_headed_sign_in_timeout(self):
        browser = _FakeBrowser()
        with (
            patch.object(token_module, "BrowserSession", browser),
            pytest.raises(GraphExplorerError, match="did not finish"),
        ):
            get_token(headed=True, login_timeout_ms=0)

    def test_closed_browser_is_a_domain_error(self):
        browser = _FakeBrowser()
        browser.page.goto.side_effect = PlaywrightError("Target closed")
        with (
            patch.object(token_module, "BrowserSession", browser),
            pytest.raises(GraphExplorerError, match="browser stopped"),
        ):
            get_token()
