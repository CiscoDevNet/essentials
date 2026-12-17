"""CLI contract tests: per-source status, partial failure, window, sentiment."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from ess_outlook.graph import AuthState as OutlookAuthState
from ess_outlook.graph import GraphAuthError
from ess_webex.auth import AuthState as WebexAuthState

from ess_messages.cli import cli

_EXIT_USAGE = 2
_EXIT_AUTH = 4


def _email(minute: int, subject: str = "Hello") -> dict:
    return {
        "id": f"e{minute}",
        "conversation_id": "c1",
        "subject": subject,
        "sender_name": "Ada",
        "sender_address": "ada@example.com",
        "date": datetime(2026, 11, 30, 12, minute, tzinfo=timezone.utc),
        "is_read": False,
        "preview": "",
    }


def _webex(minute: int, text: str = "Hi") -> dict:
    return {
        "id": f"w{minute}",
        "room_id": "r1",
        "parent_id": None,
        "person_id": "p1",
        "person_email": "bob@example.com",
        "text": text,
        "markdown": None,
        "created": datetime(2026, 11, 30, 12, minute, tzinfo=timezone.utc),
    }


@pytest.fixture
def sources():
    outlook = MagicMock()
    outlook.list_messages.return_value = [_email(1)]
    webex = MagicMock()
    webex.list_rooms.return_value = [{"id": "r1", "title": "General"}]
    webex.list_messages.return_value = [_webex(2)]
    states = {"outlook": OutlookAuthState.OK, "webex": WebexAuthState.OK}
    with (
        patch(
            "ess_messages.cli.get_outlook_auth_state",
            side_effect=lambda: states["outlook"],
        ),
        patch(
            "ess_messages.cli.get_webex_auth_state", side_effect=lambda: states["webex"]
        ),
        patch("ess_messages.cli.GraphClient", return_value=outlook),
        patch("ess_messages.cli.WebexClient", return_value=webex),
        patch("ess_messages.cli.get_access_token", return_value="tok"),
        patch(
            "ess_messages.cli.get_outlook_sign_in_hint", return_value=None
        ) as outlook_hint,
    ):
        yield {
            "outlook": outlook,
            "webex": webex,
            "states": states,
            "outlook_hint": outlook_hint,
        }


def _lines(output: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines()]


def test_merges_sources_as_json_lines(sources):
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == 0
    records = _lines(result.stdout)
    assert [record["source"] for record in records] == ["webex", "email"]
    assert all(record["sentiment"] is None for record in records)
    assert "outlook: ok" in result.stderr


def test_signed_out_source_prints_others_then_exits_4(sources):
    sources["states"]["outlook"] = OutlookAuthState.SIGNED_OUT
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == _EXIT_AUTH
    assert [record["source"] for record in _lines(result.stdout)] == ["webex"]
    assert "ess-outlook login" in result.stderr
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["code"] == "partial_failure"


def test_token_command_failure_reports_its_hint(sources):
    error = GraphAuthError("signed out", hint="helper token --headed")
    with patch("ess_messages.cli.get_outlook_auth_state", side_effect=error):
        result = CliRunner().invoke(cli, ["--json", "--auth-status"])

    assert result.exit_code == _EXIT_AUTH
    outlook = next(r for r in _lines(result.stdout) if r["source"] == "outlook")
    assert outlook["state"] == "auth_required"
    assert outlook["hint"] == "helper token --headed"


def test_unconfigured_source_is_skipped_without_failing(sources):
    sources["states"]["webex"] = WebexAuthState.NOT_CONFIGURED
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == 0
    assert [record["source"] for record in _lines(result.stdout)] == ["email"]


def test_unconfigured_source_requested_explicitly_fails(sources):
    sources["states"]["webex"] = WebexAuthState.NOT_CONFIGURED
    result = CliRunner().invoke(cli, ["--webex-only"])

    assert result.exit_code == _EXIT_AUTH
    assert result.stdout == ""


def test_no_usable_source_is_auth_error(sources):
    sources["states"]["outlook"] = OutlookAuthState.SIGNED_OUT
    sources["states"]["webex"] = WebexAuthState.SIGNED_OUT
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == _EXIT_AUTH
    assert result.stdout == ""
    assert (
        json.loads(result.stderr.splitlines()[-1])["error"]["code"] == "auth_required"
    )


def test_since_sets_window_and_raises_default_limit(sources):
    CliRunner().invoke(cli, ["--since", "7d"])

    kwargs = sources["outlook"].list_messages.call_args.kwargs
    assert kwargs["since"] is not None
    assert kwargs["until"] is None
    assert kwargs["limit"] == 500  # noqa: PLR2004 -- documented windowed default


def test_until_is_passed_as_utc(sources):
    CliRunner().invoke(
        cli, ["--since", "2026-11-24T05:00:00Z", "--until", "2026-11-25T05:00:00Z"]
    )

    kwargs = sources["webex"].list_messages.call_args.kwargs
    assert kwargs["since"] == datetime(2026, 11, 24, 5, tzinfo=timezone.utc)
    assert kwargs["until"] == datetime(2026, 11, 25, 5, tzinfo=timezone.utc)


def test_verbose_reports_window_on_stderr(sources):
    result = CliRunner().invoke(cli, ["--since", "2026-11-24T05:00:00Z", "--verbose"])

    assert "Window: since 2026-11-24T05:00:00Z, until now" in result.stderr
    assert "Window" not in result.stdout


def test_conflicting_flags_are_usage_errors(sources):
    runner = CliRunner()

    assert runner.invoke(cli, ["--email-only", "--webex-only"]).exit_code == _EXIT_USAGE
    assert (
        runner.invoke(cli, ["--since", "1d", "--until", "2d"]).exit_code == _EXIT_USAGE
    )
    assert runner.invoke(cli, ["--since", "7"]).exit_code == _EXIT_USAGE
    assert runner.invoke(cli, ["--days", "7"]).exit_code == _EXIT_USAGE


def test_sentiment_attaches_label(sources):
    sources["webex"].list_messages.return_value = [
        _webex(2, text="This is broken and awful")
    ]
    result = CliRunner().invoke(cli, ["--sentiment", "--webex-only"])

    [record] = _lines(result.stdout)
    assert record["sentiment"]["label"] == "negative"


def test_quiet_hides_ok_status(sources):
    result = CliRunner().invoke(cli, ["--quiet"])

    assert "outlook: ok" not in result.stderr


def test_auth_status_reports_each_source_without_fetching(sources):
    sources["states"]["outlook"] = OutlookAuthState.SIGNED_OUT
    result = CliRunner().invoke(cli, ["--auth-status"])

    assert result.exit_code == _EXIT_AUTH
    records = _lines(result.stdout)
    assert [(r["source"], r["state"]) for r in records] == [
        ("outlook", "signed_out"),
        ("webex", "ok"),
    ]
    assert records[0]["hint"] == "ess-outlook login"
    sources["outlook"].list_messages.assert_not_called()
    sources["webex"].list_messages.assert_not_called()


def test_auth_status_keeps_the_graph_explorer_hint(sources):
    sources["states"]["outlook"] = OutlookAuthState.SIGNED_OUT
    sources["outlook_hint"].return_value = "ess-outlook login --graph-explorer"
    result = CliRunner().invoke(cli, ["--auth-status"])

    assert result.exit_code == _EXIT_AUTH
    outlook = next(r for r in _lines(result.stdout) if r["source"] == "outlook")
    assert outlook["hint"] == "ess-outlook login --graph-explorer"


def test_auth_status_ok_exits_0(sources):
    result = CliRunner().invoke(cli, ["--auth-status", "--webex-only"])

    assert result.exit_code == 0
    assert [r["source"] for r in _lines(result.stdout)] == ["webex"]


def test_auth_status_skips_unconfigured_unless_requested(sources):
    sources["states"]["webex"] = WebexAuthState.NOT_CONFIGURED

    assert CliRunner().invoke(cli, ["--auth-status"]).exit_code == 0
    explicit = CliRunner().invoke(cli, ["--auth-status", "--webex-only"])
    assert explicit.exit_code == _EXIT_AUTH


def test_auth_status_with_fetch_option_is_usage_error(sources):
    result = CliRunner().invoke(cli, ["--auth-status", "--since", "7d"])

    assert result.exit_code == _EXIT_USAGE
    assert "--since" in result.stderr


def test_help_has_examples():
    result = CliRunner().invoke(cli, ["--help"])

    assert "Examples:" in result.stdout
