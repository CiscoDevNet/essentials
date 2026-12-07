"""CLI contract tests: output, errors, exit codes, stdin, write safety."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner

from ess_outlook.cli import cli
from ess_outlook.graph import AuthState, GraphAuthError

_EXIT_USAGE = 2
_EXIT_NOT_FOUND = 3
_EXIT_AUTH = 4


def _message(message_id: str, *, is_read: bool = False) -> dict:
    return {
        "id": message_id,
        "conversation_id": "c1",
        "subject": f"Subject {message_id}",
        "sender_name": "Ada",
        "sender_address": "ada@example.com",
        "date": datetime(2026, 11, 30, 18, 15, tzinfo=timezone.utc),
        "is_read": is_read,
        "preview": "Hello",
    }


@pytest.fixture
def client():
    mock = MagicMock()
    with patch("ess_outlook.cli.GraphClient", return_value=mock):
        yield mock


def _lines(output: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines()]


class TestList:
    @pytest.mark.parametrize("count", [0, 1, 3])
    def test_json_lines_for_any_count(self, client, count):
        client.list_messages.return_value = [_message(f"m{i}") for i in range(count)]
        result = CliRunner().invoke(cli, ["list"])

        assert result.exit_code == 0
        records = _lines(result.stdout)
        assert len(records) == count
        if records:
            assert records[0]["date"] == "2026-11-30T18:15:00Z"

    def test_window_passes_utc_bounds(self, client):
        client.list_messages.return_value = []
        CliRunner().invoke(
            cli,
            [
                "list",
                "--since",
                "2026-11-24T05:00:00Z",
                "--until",
                "2026-11-25T05:00:00Z",
            ],
        )

        kwargs = client.list_messages.call_args.kwargs
        assert kwargs["since"] == datetime(2026, 11, 24, 5, tzinfo=timezone.utc)
        assert kwargs["until"] == datetime(2026, 11, 25, 5, tzinfo=timezone.utc)

    def test_duration_since_counts_back_from_now(self, client):
        client.list_messages.return_value = []
        CliRunner().invoke(cli, ["list", "--since", "7d"])

        assert client.list_messages.call_args.kwargs["since"] is not None
        assert client.list_messages.call_args.kwargs["until"] is None

    @pytest.mark.parametrize("value", ["7", "P1M", "yesterday"])
    def test_bad_since_is_usage_error(self, client, value):
        result = CliRunner().invoke(cli, ["list", "--since", value])

        assert result.exit_code == _EXIT_USAGE
        client.list_messages.assert_not_called()

    def test_days_is_gone(self, client):
        result = CliRunner().invoke(cli, ["list", "--days", "7"])

        assert result.exit_code == _EXIT_USAGE

    def test_plain_is_tab_separated(self, client):
        client.list_messages.return_value = [_message("m1")]
        result = CliRunner().invoke(cli, ["--plain", "list"])

        fields = result.stdout.rstrip("\n").split("\t")
        assert fields[0] == "m1"
        assert fields[2] == "unread"

    def test_auth_error_is_json_on_stderr_with_exit_4(self, client):
        client.list_messages.side_effect = GraphAuthError("Not signed in")
        result = CliRunner().invoke(cli, ["list"])

        assert result.exit_code == _EXIT_AUTH
        assert result.stdout == ""
        error = json.loads(result.stderr)["error"]
        assert error["code"] == "auth_required"
        assert error["hint"] == "ess-outlook login"

    def test_auth_error_passes_helper_hint_through(self, client):
        client.list_messages.side_effect = GraphAuthError(
            "GRAPH_TOKEN_COMMAND exited 4: signed out", hint="helper token --headed"
        )
        result = CliRunner().invoke(cli, ["list"])

        assert result.exit_code == _EXIT_AUTH
        assert json.loads(result.stderr)["error"]["hint"] == "helper token --headed"


class TestShow:
    def test_reads_ids_from_list_output(self, client):
        client.list_messages.return_value = [_message("m1"), _message("m2")]
        client.get_message.side_effect = lambda message_id: {
            **_message(message_id),
            "body": "b",
        }
        runner = CliRunner()
        listed = runner.invoke(cli, ["list"])
        shown = runner.invoke(cli, ["show", "-"], input=listed.stdout)

        assert [record["id"] for record in _lines(shown.stdout)] == ["m1", "m2"]

    def test_not_found_exits_3(self, client):
        response = MagicMock(status_code=404)
        client.get_message.side_effect = requests.HTTPError(response=response)
        result = CliRunner().invoke(cli, ["show", "nope"])

        assert result.exit_code == _EXIT_NOT_FOUND
        assert json.loads(result.stderr)["error"]["code"] == "not_found"


class TestAuthStatus:
    @pytest.mark.parametrize(
        ("state", "exit_code"),
        [
            (AuthState.OK, 0),
            (AuthState.SIGNED_OUT, _EXIT_AUTH),
            (AuthState.NOT_CONFIGURED, _EXIT_AUTH),
        ],
    )
    def test_record_and_exit_code(self, client, state, exit_code):
        with patch("ess_outlook.cli.get_auth_state", return_value=state):
            result = CliRunner().invoke(cli, ["auth-status"])

        assert result.exit_code == exit_code
        record = json.loads(result.stdout)
        assert record["source"] == "outlook"
        assert record["state"] == str(state)
        assert set(record) == {"source", "state", "message", "hint"}

    def test_token_command_failure_reports_its_hint(self, client):
        error = GraphAuthError("signed out", hint="helper token --headed")
        with patch("ess_outlook.cli.get_auth_state", side_effect=error):
            result = CliRunner().invoke(cli, ["auth-status"])

        assert result.exit_code == _EXIT_AUTH
        assert result.stdout == ""
        assert json.loads(result.stderr)["error"]["hint"] == "helper token --headed"


class TestLogin:
    def test_code_goes_to_stderr_and_status_to_stdout(self, client):
        flow = {
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://microsoft.com/devicelogin",
            "expires_at": 1_800_000_000,
        }
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("ess_outlook.cli.begin_device_login", return_value=flow),
            patch(
                "ess_outlook.cli.complete_device_login", return_value="tok"
            ) as complete,
            patch("ess_outlook.cli.click.launch") as launch,
        ):
            result = CliRunner().invoke(cli, ["login", "--no-browser"])

        assert result.exit_code == 0
        assert "ABCD-EFGH" in result.stderr
        assert "ABCD-EFGH" not in result.stdout
        assert json.loads(result.stdout)["state"] == "ok"
        complete.assert_called_once_with(flow)
        launch.assert_not_called()


class TestMarkRead:
    def test_dry_run_writes_nothing(self, client):
        result = CliRunner().invoke(cli, ["mark-read", "m1", "--dry-run"])

        assert result.exit_code == 0
        client.mark_as_read.assert_not_called()
        assert _lines(result.stdout) == [{"id": "m1", "is_read": True, "dry_run": True}]

    def test_yes_skips_prompt(self, client):
        result = CliRunner().invoke(cli, ["mark-read", "m1", "--yes"])

        assert result.exit_code == 0
        client.mark_as_read.assert_called_once_with("m1")

    def test_without_yes_and_no_terminal_is_usage_error(self, client):
        result = CliRunner().invoke(cli, ["mark-read", "m1"])

        assert result.exit_code == _EXIT_USAGE
        client.mark_as_read.assert_not_called()

    def test_ids_and_all_together_is_usage_error(self, client):
        result = CliRunner().invoke(cli, ["mark-read", "m1", "--all", "--yes"])

        assert result.exit_code == _EXIT_USAGE

    def test_partial_failure_reports_results_and_exits_nonzero(self, client):
        response = MagicMock(status_code=404)
        client.mark_as_read.side_effect = [None, requests.HTTPError(response=response)]
        result = CliRunner().invoke(cli, ["mark-read", "m1", "m2", "--yes"])

        assert result.exit_code == _EXIT_NOT_FOUND
        assert [record["id"] for record in _lines(result.stdout)] == ["m1"]

    def test_json_mode_failures_leave_stderr_as_one_json_object(self, client):
        response = MagicMock(status_code=404)
        client.mark_as_read.side_effect = [
            requests.HTTPError(response=response),
            None,
            requests.HTTPError(response=response),
        ]
        result = CliRunner().invoke(
            cli, ["--json", "mark-read", "m1", "m2", "m3", "--yes"]
        )

        assert result.exit_code == _EXIT_NOT_FOUND
        error = json.loads(result.stderr)["error"]
        assert "2 of 3 message(s) failed" in error["message"]
        assert "m1:" in error["message"]
        assert "m3:" in error["message"]
        assert "m2:" not in error["message"]
        assert [record["id"] for record in _lines(result.stdout)] == ["m2"]

    def test_all_dry_run_counts_without_writing(self, client):
        client.count_unread.return_value = 12
        result = CliRunner().invoke(cli, ["mark-read", "--all", "--dry-run"])

        assert json.loads(result.stdout) == {
            "folder": "inbox",
            "count": 12,
            "dry_run": True,
        }
        client.mark_all_as_read.assert_not_called()


class TestDelete:
    def test_dry_run_writes_nothing(self, client):
        client.get_message.return_value = {**_message("m1"), "body": ""}
        result = CliRunner().invoke(cli, ["delete", "m1", "--dry-run"])

        assert result.exit_code == 0
        client.delete_message.assert_not_called()
        assert json.loads(result.stdout)["deleted"] is False

    def test_yes_deletes(self, client):
        client.get_message.return_value = {**_message("m1"), "body": ""}
        result = CliRunner().invoke(cli, ["delete", "m1", "--yes"])

        assert result.exit_code == 0
        client.delete_message.assert_called_once_with("m1")


@pytest.mark.parametrize(
    "args",
    [[], ["login"], ["auth-status"], ["list"], ["show"], ["mark-read"], ["delete"]],
)
def test_help_has_examples(args):
    result = CliRunner().invoke(cli, [*args, "--help"])

    assert result.exit_code == 0
    assert "Examples:" in result.stdout
