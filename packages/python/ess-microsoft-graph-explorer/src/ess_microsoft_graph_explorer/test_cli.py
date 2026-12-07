"""Tests for the ess-microsoft-graph-explorer CLI."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from ess_microsoft_graph_explorer.cli import cli
from ess_microsoft_graph_explorer.exceptions import (
    GraphExplorerError,
    SignInRequiredError,
)
from ess_microsoft_graph_explorer.token import GraphExplorerToken

_TOKEN = GraphExplorerToken(
    "header.payload.sig", datetime(2026, 12, 2, tzinfo=timezone.utc)
)
_EXIT_FAILURE = 1
_EXIT_AUTH = 4


def _invoke(*args: str, result: object = _TOKEN):
    side_effect = result if isinstance(result, Exception) else None
    with patch(
        "ess_microsoft_graph_explorer.cli.get_token",
        return_value=None if side_effect else result,
        side_effect=side_effect,
    ) as get_token:
        outcome = CliRunner().invoke(cli, list(args))
    return outcome, get_token


def test_piped_output_is_one_json_object():
    result, _ = _invoke("token")

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "access_token": "header.payload.sig",
        "expires_at": "2026-12-02T00:00:00Z",
    }
    assert "Getting a token" in result.stderr
    assert "Getting a token" not in result.stdout


def test_plain_prints_only_the_token():
    result, _ = _invoke("--plain", "token")

    assert result.exit_code == 0
    assert result.stdout == "header.payload.sig\n"


def test_headed_and_profile_dir_are_passed_through(tmp_path):
    _, get_token = _invoke("token", "--headed", "--profile-dir", str(tmp_path))
    get_token.assert_called_once_with(headed=True, profile_dir=tmp_path)


def test_signed_out_exits_4_with_headed_hint():
    result, _ = _invoke("token", result=SignInRequiredError("signed out"))

    assert result.exit_code == _EXIT_AUTH
    assert result.stdout == ""
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["code"] == "sign_in_required"
    assert error["hint"] == "ess-microsoft-graph-explorer token --headed"


def test_signed_out_hint_keeps_quoted_profile_dir(tmp_path):
    profile = tmp_path / "my profile"
    result, _ = _invoke(
        "token",
        "--profile-dir",
        str(profile),
        result=SignInRequiredError("signed out"),
    )

    assert result.exit_code == _EXIT_AUTH
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["hint"] == (
        f"ess-microsoft-graph-explorer token --headed --profile-dir '{profile}'"
    )


def test_other_failures_exit_1():
    result, _ = _invoke("token", result=GraphExplorerError("browser stopped"))

    assert result.exit_code == _EXIT_FAILURE
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["code"] == "token_unavailable"


@pytest.mark.parametrize("args", [[], ["token"]])
def test_help_has_examples(args):
    result = CliRunner().invoke(cli, [*args, "--help"])
    assert result.exit_code == 0
    assert "Examples:" in result.stdout
