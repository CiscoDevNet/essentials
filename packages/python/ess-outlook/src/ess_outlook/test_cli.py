"""CLI contract tests: output, errors, exit codes, stdin, write safety."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner
from ess_cli import OutputMode

from ess_outlook.cli import _emit_event_row, cli
from ess_outlook.graph import AuthState, GraphAuthError

_EXIT_USAGE = 2
_EXIT_NOT_FOUND = 3
_EXIT_AUTH = 4
_EXPLORER_HINT = "ess-outlook login --graph-explorer"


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


@pytest.fixture(autouse=True)
def explorer_installed():
    """Report the graph-explorer extra as missing unless a test turns it on."""
    with patch(
        "ess_outlook.cli.is_graph_explorer_available", return_value=False
    ) as available:
        yield available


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
        with (
            patch("ess_outlook.cli.get_auth_state", return_value=state),
            patch("ess_outlook.cli.get_sign_in_hint", return_value=None),
        ):
            result = CliRunner().invoke(cli, ["auth-status"])

        assert result.exit_code == exit_code
        record = json.loads(result.stdout)
        assert record["source"] == "outlook"
        assert record["state"] == str(state)
        assert set(record) == {"source", "state", "message", "hint"}

    @pytest.mark.parametrize(
        ("source_hint", "expected"),
        [
            (None, "ess-outlook login"),
            (_EXPLORER_HINT, _EXPLORER_HINT),
        ],
    )
    def test_signed_out_hint_follows_the_source(self, client, source_hint, expected):
        with (
            patch("ess_outlook.cli.get_auth_state", return_value=AuthState.SIGNED_OUT),
            patch("ess_outlook.cli.get_sign_in_hint", return_value=source_hint),
        ):
            result = CliRunner().invoke(cli, ["auth-status"])

        assert result.exit_code == _EXIT_AUTH
        assert json.loads(result.stdout)["hint"] == expected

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

    def test_defaults_to_graph_explorer_without_app_registration(
        self, client, explorer_installed
    ):
        explorer_installed.return_value = True
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("ess_outlook.cli.login_with_graph_explorer") as explorer_login,
            patch("ess_outlook.cli.begin_device_login") as device,
        ):
            result = CliRunner().invoke(cli, ["login"])

        assert result.exit_code == 0
        explorer_login.assert_called_once_with()
        device.assert_not_called()
        assert "Graph Explorer" in result.stderr
        assert json.loads(result.stdout)["state"] == "ok"

    def test_app_registration_keeps_device_code(self, client, explorer_installed):
        explorer_installed.return_value = True
        env = {"CLIENT_ID": "client", "TENANT_ID": "tenant"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch("ess_outlook.cli.login_with_graph_explorer") as explorer_login,
            patch(
                "ess_outlook.cli.begin_device_login", side_effect=GraphAuthError("x")
            ),
        ):
            CliRunner().invoke(cli, ["login"])

        explorer_login.assert_not_called()

    def test_flag_overrides_app_registration(self, client, explorer_installed):
        explorer_installed.return_value = True
        env = {"CLIENT_ID": "client", "TENANT_ID": "tenant"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch("ess_outlook.cli.login_with_graph_explorer") as explorer_login,
        ):
            result = CliRunner().invoke(cli, ["login", "--graph-explorer"])

        assert result.exit_code == 0
        explorer_login.assert_called_once_with()

    def test_flag_without_extra_is_usage_error(self, client):
        with patch("ess_outlook.cli.login_with_graph_explorer") as explorer_login:
            result = CliRunner().invoke(cli, ["login", "--graph-explorer"])

        assert result.exit_code == _EXIT_USAGE
        assert "ess-outlook[graph-explorer]" in result.stderr
        explorer_login.assert_not_called()

    def test_flag_with_no_browser_is_usage_error(self, client, explorer_installed):
        explorer_installed.return_value = True
        with patch("ess_outlook.cli.login_with_graph_explorer") as explorer_login:
            result = CliRunner().invoke(
                cli, ["login", "--graph-explorer", "--no-browser"]
            )

        assert result.exit_code == _EXIT_USAGE
        explorer_login.assert_not_called()

    def test_graph_explorer_sign_in_failure_exits_4(self, client, explorer_installed):
        explorer_installed.return_value = True
        hint = "ess-outlook login --graph-explorer"
        error = GraphAuthError("window closed", hint=hint)
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("ess_outlook.cli.login_with_graph_explorer", side_effect=error),
        ):
            result = CliRunner().invoke(cli, ["login"])

        assert result.exit_code == _EXIT_AUTH
        assert result.stdout == ""
        assert "Graph Explorer" in result.stderr
        error_line = result.stderr.splitlines()[-1]
        assert json.loads(error_line)["error"]["hint"] == hint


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


def _event(event_id: str, organizer: str = "ada@example.com") -> dict:
    return {
        "id": event_id,
        "subject": f"Meeting {event_id}",
        "start": datetime(2026, 12, 17, 14, tzinfo=timezone.utc),
        "end": datetime(2026, 12, 17, 15, tzinfo=timezone.utc),
        "is_all_day": False,
        "location": None,
        "organizer_name": "Ada",
        "organizer_address": organizer,
        "response": "accepted",
        "show_as": "busy",
        "web_link": None,
    }


def _schedule(address: str, *, error: str | None = None) -> dict:
    busy = [
        {
            "status": "busy",
            "start": datetime(2026, 12, 17, 15, tzinfo=timezone.utc),
            "end": datetime(2026, 12, 17, 16, tzinfo=timezone.utc),
        }
    ]
    return {
        "address": address,
        "availability_view": None if error else "0220",
        "busy": [] if error else busy,
        "working_hours": None,
        "error": error,
    }


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


_DEFAULT_SPAN = timedelta(days=7)
_CLOCK_SLACK = timedelta(seconds=30)


class TestEventsList:
    @pytest.mark.parametrize("count", [0, 1, 3])
    def test_json_lines_for_any_count(self, client, count):
        client.list_events.return_value = [_event(f"e{i}") for i in range(count)]
        result = CliRunner().invoke(cli, ["events", "list"])

        assert result.exit_code == 0
        records = _lines(result.stdout)
        assert len(records) == count
        if records:
            assert records[0]["start"] == "2026-12-17T14:00:00Z"
            assert records[0]["location"] is None

    def test_default_window_is_now_through_seven_days(self, client):
        client.list_events.return_value = []
        before = datetime.now(timezone.utc)
        CliRunner().invoke(cli, ["events", "list"])

        kwargs = client.list_events.call_args.kwargs
        assert abs(kwargs["since"] - before) < _CLOCK_SLACK
        assert kwargs["until"] - kwargs["since"] == _DEFAULT_SPAN

    def test_until_defaults_to_seven_days_after_since(self, client):
        client.list_events.return_value = []
        CliRunner().invoke(cli, ["events", "list", "--since", "2026-12-21T00:00:00Z"])

        kwargs = client.list_events.call_args.kwargs
        assert kwargs["until"] == datetime(2026, 12, 28, tzinfo=timezone.utc)

    def test_date_only_bounds_are_local_midnight(self, client):
        client.list_events.return_value = []
        CliRunner().invoke(
            cli, ["events", "list", "--since", "2026-12-21", "--until", "2026-12-24"]
        )

        kwargs = client.list_events.call_args.kwargs
        assert kwargs["since"] == _utc(datetime(2026, 12, 21).astimezone())
        assert kwargs["until"] == _utc(datetime(2026, 12, 24).astimezone())

    def test_past_until_without_since_is_usage_error(self, client):
        result = CliRunner().invoke(cli, ["events", "list", "--until", "2020-01-01"])

        assert result.exit_code == _EXIT_USAGE
        client.list_events.assert_not_called()

    def test_since_not_before_until_is_usage_error(self, client):
        result = CliRunner().invoke(
            cli, ["events", "list", "--since", "2026-12-24", "--until", "2026-12-21"]
        )

        assert result.exit_code == _EXIT_USAGE
        client.list_events.assert_not_called()

    def test_plain_is_tab_separated(self, client):
        client.list_events.return_value = [_event("e1")]
        result = CliRunner().invoke(cli, ["--plain", "events", "list"])

        fields = result.stdout.rstrip("\n").split("\t")
        assert fields[0] == "e1"
        assert fields[1] == "2026-12-17T14:00:00Z"
        assert fields[3] == "busy"

    def test_auth_error_is_json_on_stderr_with_exit_4(self, client):
        client.list_events.side_effect = GraphAuthError("Not signed in")
        result = CliRunner().invoke(cli, ["events", "list"])

        assert result.exit_code == _EXIT_AUTH
        assert result.stdout == ""
        assert json.loads(result.stderr)["error"]["code"] == "auth_required"


class TestEventsDecline:
    @pytest.fixture
    def found(self, client):
        client.get_event.side_effect = lambda event_id: {
            **_event(event_id),
            "type": "occurrence",
        }
        return client

    def test_dry_run_declines_nothing(self, found):
        result = CliRunner().invoke(cli, ["events", "decline", "e1", "--dry-run"])

        assert result.exit_code == 0
        found.decline_event.assert_not_called()
        [record] = _lines(result.stdout)
        assert record["declined"] is False
        assert record["dry_run"] is True
        assert record["subject"] == "Meeting e1"
        assert record["type"] == "occurrence"

    def test_yes_declines_silently_by_default(self, found):
        result = CliRunner().invoke(cli, ["events", "decline", "e1", "--yes"])

        assert result.exit_code == 0
        found.decline_event.assert_called_once_with(
            "e1", send_response=False, comment=None
        )
        [record] = _lines(result.stdout)
        assert record["declined"] is True
        assert record["send_response"] is False

    def test_send_response_with_comment(self, found):
        result = CliRunner().invoke(
            cli,
            [
                "events",
                "decline",
                "e1",
                "--send-response",
                "--comment",
                "Out",
                "--yes",
            ],
        )

        assert result.exit_code == 0
        found.decline_event.assert_called_once_with(
            "e1", send_response=True, comment="Out"
        )

    def test_comment_without_send_response_is_usage_error(self, found):
        result = CliRunner().invoke(
            cli, ["events", "decline", "e1", "--comment", "Out", "--yes"]
        )

        assert result.exit_code == _EXIT_USAGE
        found.decline_event.assert_not_called()

    def test_without_yes_and_no_terminal_is_usage_error(self, found):
        result = CliRunner().invoke(cli, ["events", "decline", "e1"])

        assert result.exit_code == _EXIT_USAGE
        found.decline_event.assert_not_called()

    def test_declines_ids_from_events_list(self, found):
        found.list_events.return_value = [_event("e1"), _event("e2")]
        runner = CliRunner()
        listed = runner.invoke(cli, ["events", "list"])
        declined = runner.invoke(
            cli, ["events", "decline", "-", "--yes"], input=listed.stdout
        )

        assert declined.exit_code == 0
        assert [call.args[0] for call in found.decline_event.call_args_list] == [
            "e1",
            "e2",
        ]

    def test_unreadable_id_declines_nothing(self, found):
        response = MagicMock(status_code=404)

        def get_event(event_id: str) -> dict:
            if event_id == "missing":
                raise requests.HTTPError(response=response)
            return {**_event(event_id), "type": "occurrence"}

        found.get_event.side_effect = get_event
        result = CliRunner().invoke(
            cli, ["events", "decline", "e1", "missing", "--yes"]
        )

        assert result.exit_code == _EXIT_NOT_FOUND
        assert result.stdout == ""
        assert "nothing was declined" in json.loads(result.stderr)["error"]["message"]
        found.decline_event.assert_not_called()

    def test_partial_failure_reports_results_and_exits_nonzero(self, found):
        response = MagicMock(status_code=404)
        found.decline_event.side_effect = [None, requests.HTTPError(response=response)]
        result = CliRunner().invoke(cli, ["events", "decline", "e1", "e2", "--yes"])

        assert result.exit_code == _EXIT_NOT_FOUND
        assert [record["id"] for record in _lines(result.stdout)] == ["e1"]
        assert "1 of 2 event(s) failed" in json.loads(result.stderr)["error"]["message"]

    def test_prompt_names_whole_series_and_notification(self, found):
        found.get_event.side_effect = lambda event_id: {
            **_event(event_id),
            "type": "seriesMaster",
        }
        with patch("ess_outlook.cli.confirm_write") as confirm:
            CliRunner().invoke(cli, ["events", "decline", "e1", "--send-response"])

        prompt = confirm.call_args.args[0]
        assert "1 whole series" in prompt
        assert "will be notified" in prompt


class TestAllDayEventRow:
    """Graph sends all-day events as midnight UTC with an exclusive end."""

    @pytest.fixture(autouse=True)
    def _eastern(self, monkeypatch):
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        yield
        monkeypatch.undo()
        time.tzset()

    def _row(self, capsys, start: datetime, end: datetime) -> str:
        event = {
            **_event("e1"),
            "is_all_day": True,
            "start": start,
            "end": end,
            "subject": "OOO",
        }
        _emit_event_row(event, OutputMode.HUMAN)
        return capsys.readouterr().out

    def test_one_day_keeps_its_date_west_of_utc(self, capsys):
        row = self._row(
            capsys,
            datetime(2026, 12, 17, tzinfo=timezone.utc),
            datetime(2026, 12, 18, tzinfo=timezone.utc),
        )
        assert row.startswith("2026-12-17 all day  OOO")

    def test_multi_day_shows_inclusive_range(self, capsys):
        row = self._row(
            capsys,
            datetime(2026, 12, 17, tzinfo=timezone.utc),
            datetime(2027, 1, 4, tzinfo=timezone.utc),
        )
        assert row.startswith("2026-12-17 to 2027-01-03 all day")


class TestSchedulesShow:
    def test_json_record_per_address(self, client):
        client.get_schedules.return_value = [
            _schedule("ada@example.com"),
            _schedule("bob@example.com"),
        ]
        result = CliRunner().invoke(
            cli, ["schedules", "show", "ada@example.com", "bob@example.com"]
        )

        assert result.exit_code == 0
        records = _lines(result.stdout)
        assert [record["address"] for record in records] == [
            "ada@example.com",
            "bob@example.com",
        ]
        assert records[0]["busy"][0]["start"] == "2026-12-17T15:00:00Z"
        assert client.get_schedules.call_args.kwargs["interval"] == timedelta(
            minutes=30
        )

    def test_reads_addresses_from_events_output(self, client):
        client.list_events.return_value = [
            _event("e1", "ada@example.com"),
            _event("e2", "bob@example.com"),
            _event("e3", "ada@example.com"),
        ]
        client.get_schedules.return_value = []
        runner = CliRunner()
        listed = runner.invoke(cli, ["events", "list"])
        shown = runner.invoke(
            cli,
            ["schedules", "show", "-", "--field", "organizer_address"],
            input=listed.stdout,
        )

        assert shown.exit_code == 0
        assert client.get_schedules.call_args.args[0] == [
            "ada@example.com",
            "bob@example.com",
        ]

    def test_more_than_twenty_addresses_is_usage_error(self, client):
        addresses = [f"user{i}@example.com" for i in range(21)]
        result = CliRunner().invoke(cli, ["schedules", "show", *addresses])

        assert result.exit_code == _EXIT_USAGE
        client.get_schedules.assert_not_called()

    def test_window_of_62_days_is_usage_error(self, client):
        result = CliRunner().invoke(
            cli,
            [
                "schedules",
                "show",
                "ada@example.com",
                "--since",
                "2026-12-01T00:00:00Z",
                "--until",
                "2027-02-01T00:00:00Z",
            ],
        )

        assert result.exit_code == _EXIT_USAGE
        client.get_schedules.assert_not_called()

    @pytest.mark.parametrize("interval", ["1m", "90s", "2d", "30"])
    def test_bad_interval_is_usage_error(self, client, interval):
        result = CliRunner().invoke(
            cli, ["schedules", "show", "ada@example.com", "--interval", interval]
        )

        assert result.exit_code == _EXIT_USAGE
        client.get_schedules.assert_not_called()

    def test_empty_stdin_is_usage_error(self, client):
        result = CliRunner().invoke(cli, ["schedules", "show", "-"], input="")

        assert result.exit_code == _EXIT_USAGE
        client.get_schedules.assert_not_called()

    def test_unavailable_schedule_prints_rest_and_exits_1(self, client):
        client.get_schedules.return_value = [
            _schedule("ada@example.com"),
            _schedule("nobody@example.com", error="User not found."),
        ]
        result = CliRunner().invoke(
            cli, ["schedules", "show", "ada@example.com", "nobody@example.com"]
        )

        assert result.exit_code == 1
        assert [record["address"] for record in _lines(result.stdout)] == [
            "ada@example.com"
        ]
        error = json.loads(result.stderr)["error"]
        assert error["code"] == "schedule_unavailable"
        assert "nobody@example.com: User not found." in error["message"]

    def test_plain_prints_one_line_per_busy_block(self, client):
        client.get_schedules.return_value = [_schedule("ada@example.com")]
        result = CliRunner().invoke(
            cli, ["--plain", "schedules", "show", "ada@example.com"]
        )

        assert result.stdout.rstrip("\n").split("\t") == [
            "ada@example.com",
            "busy",
            "2026-12-17T15:00:00Z",
            "2026-12-17T16:00:00Z",
        ]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["login"],
        ["auth-status"],
        ["list"],
        ["show"],
        ["mark-read"],
        ["delete"],
        ["events"],
        ["events", "list"],
        ["events", "decline"],
        ["schedules"],
        ["schedules", "show"],
    ],
)
def test_help_has_examples(args):
    result = CliRunner().invoke(cli, [*args, "--help"])

    assert result.exit_code == 0
    assert "Examples:" in result.stdout
