"""CLI contract tests: output, errors, exit codes, stdin, write safety."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner

from ess_webex import auth
from ess_webex.auth import AuthState, WebexOAuthError
from ess_webex.cli import cli

_EXIT_USAGE = 2
_EXIT_NOT_FOUND = 3
_EXIT_AUTH = 4


@pytest.fixture
def client():
    mock = MagicMock()
    with (
        patch("ess_webex.cli.get_access_token", return_value="tok"),
        patch("ess_webex.cli.WebexClient", return_value=mock),
    ):
        yield mock


def _lines(output: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines()]


def _room(room_id: str) -> dict:
    return {
        "id": room_id,
        "title": f"Room {room_id}",
        "type": "group",
        "last_activity": datetime(2026, 11, 30, tzinfo=timezone.utc),
    }


class TestRooms:
    @pytest.mark.parametrize("count", [0, 1, 3])
    def test_list_is_json_lines(self, client, count):
        client.list_rooms.return_value = [_room(f"r{i}") for i in range(count)]
        result = CliRunner().invoke(cli, ["rooms", "list"])

        assert result.exit_code == 0
        records = _lines(result.stdout)
        assert len(records) == count
        if records:
            assert records[0]["last_activity"] == "2026-11-30T00:00:00Z"

    def test_show_reads_list_output(self, client):
        client.list_rooms.return_value = [_room("r1"), _room("r2")]
        client.get_room.side_effect = _room
        runner = CliRunner()
        listed = runner.invoke(cli, ["rooms", "list"])
        shown = runner.invoke(cli, ["rooms", "show", "-"], input=listed.stdout)

        assert [record["id"] for record in _lines(shown.stdout)] == ["r1", "r2"]

    def test_plain_is_tab_separated(self, client):
        client.list_rooms.return_value = [_room("r1")]
        result = CliRunner().invoke(cli, ["--plain", "rooms", "list"])

        assert result.stdout.split("\t")[0] == "Room r1"


class TestMessages:
    def test_window_passes_utc_bounds(self, client):
        client.list_messages.return_value = []
        CliRunner().invoke(
            cli,
            [
                "messages",
                "list",
                "room-1",
                "--since",
                "2026-11-18T05:00Z",
                "--until",
                "2026-11-25T05:00Z",
            ],
        )

        kwargs = client.list_messages.call_args.kwargs
        assert kwargs["since"] == datetime(2026, 11, 18, 5, tzinfo=timezone.utc)
        assert kwargs["until"] == datetime(2026, 11, 25, 5, tzinfo=timezone.utc)

    def test_since_after_until_is_usage_error(self, client):
        result = CliRunner().invoke(
            cli, ["messages", "list", "room-1", "--since", "1d", "--until", "2d"]
        )

        assert result.exit_code == _EXIT_USAGE
        client.list_messages.assert_not_called()

    def test_days_is_gone(self, client):
        result = CliRunner().invoke(cli, ["messages", "list", "room-1", "--days", "7"])

        assert result.exit_code == _EXIT_USAGE

    def test_meetings_list_window(self, client):
        client.list_meetings.return_value = []
        CliRunner().invoke(
            cli,
            [
                "meetings",
                "list",
                "--since",
                "2026-12-01T00:00:00Z",
                "--until",
                "2026-12-08T00:00:00Z",
            ],
        )

        client.list_meetings.assert_called_once_with(
            since=datetime(2026, 12, 1, tzinfo=timezone.utc),
            until=datetime(2026, 12, 8, tzinfo=timezone.utc),
            max_results=25,
        )

    def test_not_found_exits_3_with_json_error(self, client):
        client.get_message.side_effect = requests.HTTPError(
            response=MagicMock(status_code=404)
        )
        result = CliRunner().invoke(cli, ["messages", "show", "nope"])

        assert result.exit_code == _EXIT_NOT_FOUND
        assert result.stdout == ""
        assert json.loads(result.stderr)["error"]["code"] == "not_found"

    def test_send_dry_run_sends_nothing(self, client):
        result = CliRunner().invoke(
            cli, ["messages", "send", "hi", "--room", "room-1", "--dry-run"]
        )

        assert result.exit_code == 0
        client.send_message.assert_not_called()
        assert json.loads(result.stdout)["dry_run"] is True

    def test_send_yes_sends(self, client):
        client.send_message.return_value = {"id": "msg-1"}
        result = CliRunner().invoke(
            cli, ["messages", "send", "hi", "--room", "room-1", "--yes"]
        )

        assert result.exit_code == 0
        assert json.loads(result.stdout) == {"id": "msg-1"}

    def test_send_without_yes_and_no_terminal_is_usage_error(self, client):
        result = CliRunner().invoke(cli, ["messages", "send", "hi", "--room", "room-1"])

        assert result.exit_code == _EXIT_USAGE
        client.send_message.assert_not_called()

    def test_send_needs_exactly_one_target(self, client):
        result = CliRunner().invoke(cli, ["messages", "send", "hi", "--yes"])

        assert result.exit_code == _EXIT_USAGE


class TestMeetings:
    def test_create_dry_run_creates_nothing(self, client):
        result = CliRunner().invoke(
            cli,
            [
                "meetings",
                "create",
                "Sync",
                "--start",
                "2026-12-02T10:00:00Z",
                "--end",
                "2026-12-02T10:30:00Z",
                "--dry-run",
            ],
        )

        assert result.exit_code == 0
        client.create_meeting.assert_not_called()


class TestAuth:
    def test_missing_token_exits_4(self):
        with patch(
            "ess_webex.cli.get_access_token",
            side_effect=WebexOAuthError("No Webex token found"),
        ):
            result = CliRunner().invoke(cli, ["rooms", "list"])

        assert result.exit_code == _EXIT_AUTH
        assert json.loads(result.stderr)["error"]["hint"] == "ess-webex login"

    @pytest.mark.parametrize(
        ("state", "exit_code"),
        [
            (AuthState.OK, 0),
            (AuthState.SIGNED_OUT, _EXIT_AUTH),
            (AuthState.NOT_CONFIGURED, _EXIT_AUTH),
        ],
    )
    def test_auth_status_record_and_exit_code(self, state, exit_code):
        with patch("ess_webex.cli.get_auth_state", return_value=state):
            result = CliRunner().invoke(cli, ["auth-status"])

        assert result.exit_code == exit_code
        record = json.loads(result.stdout)
        assert record["source"] == "webex"
        assert record["state"] == str(state)


class TestGetAuthState:
    def test_not_configured_without_any_credentials(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(auth, "_load_cache", return_value=None),
        ):
            assert auth.get_auth_state() is AuthState.NOT_CONFIGURED

    def test_signed_out_with_oauth_app_but_no_cache(self):
        env = {"WEBEX_CLIENT_ID": "id", "WEBEX_CLIENT_SECRET": "secret"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(auth, "_load_cache", return_value=None),
        ):
            assert auth.get_auth_state() is AuthState.SIGNED_OUT

    @pytest.mark.parametrize(
        ("status", "state"), [(200, AuthState.OK), (401, AuthState.SIGNED_OUT)]
    )
    def test_verifies_token_against_webex(self, status, state):
        with (
            patch.dict("os.environ", {"WEBEX_ACCESS_TOKEN": "tok"}, clear=True),
            patch.object(
                auth.requests, "get", return_value=MagicMock(status_code=status)
            ),
        ):
            assert auth.get_auth_state() is state


class TestRefreshToken:
    _ENV = {"WEBEX_CLIENT_ID": "id", "WEBEX_CLIENT_SECRET": "secret"}
    _CACHED = {"access_token": "old", "refresh_token": "r", "expires_at": 0}

    @pytest.mark.parametrize("status", [429, 500, 503])
    def test_transient_status_raises_http_error(self, status):
        resp = MagicMock(status_code=status, text="busy")
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
        with (
            patch.dict("os.environ", self._ENV, clear=True),
            patch.object(auth.requests, "post", return_value=resp),
            pytest.raises(requests.HTTPError),
        ):
            auth._refresh_token(self._CACHED)

    @pytest.mark.parametrize("status", [400, 401])
    def test_rejected_refresh_raises_oauth_error(self, status):
        resp = MagicMock(status_code=status, text="invalid_grant")
        with (
            patch.dict("os.environ", self._ENV, clear=True),
            patch.object(auth.requests, "post", return_value=resp),
            pytest.raises(WebexOAuthError),
        ):
            auth._refresh_token(self._CACHED)

    def test_transient_refresh_failure_is_not_signed_out(self):
        resp = MagicMock(status_code=503, text="busy")
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
        with (
            patch.dict("os.environ", self._ENV, clear=True),
            patch.object(auth, "_load_cache", return_value=self._CACHED),
            patch.object(auth.requests, "post", return_value=resp),
            pytest.raises(requests.HTTPError),
        ):
            auth.get_auth_state()


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["login"],
        ["auth-status"],
        ["rooms", "list"],
        ["rooms", "show"],
        ["teams", "list"],
        ["teams", "show"],
        ["messages", "list"],
        ["messages", "show"],
        ["messages", "send"],
        ["meetings", "list"],
        ["meetings", "show"],
        ["meetings", "create"],
    ],
)
def test_help_has_examples(args):
    result = CliRunner().invoke(cli, [*args, "--help"])

    assert result.exit_code == 0
    assert "Examples:" in result.stdout
