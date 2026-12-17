"""Tests for ``browser login``, with Chrome stubbed out."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner, Result
from ess_load_test.auth import BrowserAuthError
from ess_load_test.cli import _helpers
from ess_load_test.cli._helpers import browser_login_command_factory

URL = "https://app.example.com"
EXIT_USAGE = 2


@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record each login attempt's window state; a hidden one needs SSO."""
    calls: list[bool] = []

    def fake_login(_url: str, *, headed: bool, **_: object) -> None:
        calls.append(headed)
        if not headed:
            raise BrowserAuthError("SSO login is required but the browser is headless.")

    monkeypatch.setattr(_helpers, "establish_browser_session", fake_login)
    return calls


def _login(tmp_path: Path, *args: str) -> Result:
    config = SimpleNamespace(browser_profile_dir=tmp_path, extra_auth_domains=())
    command = browser_login_command_factory(config)
    return CliRunner().invoke(command, ["--url", URL, *args])


def test_without_headed_it_opens_chrome_only_when_sso_is_required(
    tmp_path: Path, shown: list[bool]
) -> None:
    result = _login(tmp_path)
    assert result.exit_code == 0, result.output
    assert shown == [False, True]


def test_headed_opens_chrome_at_once_and_does_not_retry(
    tmp_path: Path, shown: list[bool]
) -> None:
    result = _login(tmp_path, "--headed")
    assert result.exit_code == 0, result.output
    assert shown == [True]


def test_headless_is_not_an_option(tmp_path: Path, shown: list[bool]) -> None:
    result = _login(tmp_path, "--headless")
    assert result.exit_code == EXIT_USAGE
    assert not shown
