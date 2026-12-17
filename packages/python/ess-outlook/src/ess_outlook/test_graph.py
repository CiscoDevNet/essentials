"""Tests for ess_outlook.graph: non-interactive auth, auth state, filters."""

from __future__ import annotations

import base64
import json
import stat
import subprocess
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

try:
    from ess_microsoft_graph_explorer import (
        GraphExplorerError,
        GraphExplorerToken,
        SignInRequiredError,
        token_expiry,
    )
except ModuleNotFoundError:  # optional extra; the explorer fixture skips its tests
    pass

from ess_outlook import graph
from ess_outlook.graph import (
    AuthState,
    GraphAuthError,
    GraphClient,
    GraphNotConfiguredError,
    GraphSignInRequiredError,
    begin_device_login,
    complete_device_login,
    get_auth_state,
    get_sign_in_hint,
    get_token,
    is_graph_explorer_available,
    login_with_graph_explorer,
)

_CONFIGURED = {"CLIENT_ID": "client", "TENANT_ID": "tenant"}


def _app(*, silent_token: str | None = None) -> MagicMock:
    app = MagicMock()
    app.get_accounts.return_value = (
        [{"username": "ada@example.com"}] if silent_token else []
    )
    app.acquire_token_silent.return_value = (
        {"access_token": silent_token} if silent_token else None
    )
    return app


@pytest.fixture(autouse=True)
def _no_cache_writes():
    with patch.object(graph, "_save_cache"):
        yield


@pytest.fixture(autouse=True)
def command_cache(tmp_path):
    path = tmp_path / "graph_token_command.json"
    with patch.object(graph, "_command_cache_path", return_value=path):
        yield path


@pytest.fixture(autouse=True)
def explorer_cache(tmp_path):
    path = tmp_path / "graph_explorer_token.json"
    with patch.object(graph, "_graph_explorer_cache_path", return_value=path):
        yield path


@pytest.fixture(autouse=True)
def explorer_installed():
    """Report the graph-explorer extra as missing unless a test turns it on.

    The workspace installs it, so without this a test with no other token
    source would launch Chrome.
    """
    with patch.object(
        graph, "is_graph_explorer_available", return_value=False
    ) as available:
        yield available


class TestGetToken:
    def test_never_starts_a_device_flow(self):
        app = _app()
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=app),
            pytest.raises(GraphAuthError, match="Not signed in"),
        ):
            get_token()
        app.initiate_device_flow.assert_not_called()
        app.acquire_token_interactive.assert_not_called()

    def test_returns_silent_refresh(self):
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app(silent_token="tok")),
        ):
            assert get_token() == "tok"

    def test_unconfigured_raises_not_configured(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            pytest.raises(GraphNotConfiguredError),
        ):
            get_token()


class TestGetAuthState:
    def test_ok_with_cached_sign_in(self):
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app(silent_token="tok")),
        ):
            assert get_auth_state() is AuthState.OK

    def test_signed_out_without_cache(self):
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
        ):
            assert get_auth_state() is AuthState.SIGNED_OUT

    def test_not_configured(self):
        with patch.dict("os.environ", {}, clear=True):
            assert get_auth_state() is AuthState.NOT_CONFIGURED

    def test_expired_supplied_token_is_signed_out(self):
        with (
            patch.dict("os.environ", {"GRAPH_ACCESS_TOKEN": "a.b.c"}, clear=True),
            patch.object(graph, "_is_token_expired", return_value=True),
        ):
            assert get_auth_state() is AuthState.SIGNED_OUT


class TestDeviceLogin:
    def test_begin_returns_flow_without_waiting(self):
        app = _app()
        app.initiate_device_flow.return_value = {
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://microsoft.com/devicelogin",
            "expires_at": 0,
        }
        with patch.object(graph, "_get_app", return_value=app):
            flow = begin_device_login()

        assert flow["user_code"] == "ABCD-EFGH"
        app.acquire_token_by_device_flow.assert_not_called()

    def test_begin_raises_when_flow_refused(self):
        app = _app()
        app.initiate_device_flow.return_value = {"error_description": "blocked"}
        with (
            patch.object(graph, "_get_app", return_value=app),
            pytest.raises(GraphAuthError, match="blocked"),
        ):
            begin_device_login()

    def test_complete_returns_token(self):
        app = _app()
        app.acquire_token_by_device_flow.return_value = {"access_token": "tok"}
        with patch.object(graph, "_get_app", return_value=app):
            assert complete_device_login({"user_code": "X"}) == "tok"

    def test_complete_raises_on_failure(self):
        app = _app()
        app.acquire_token_by_device_flow.return_value = {"error_description": "expired"}
        with (
            patch.object(graph, "_get_app", return_value=app),
            pytest.raises(GraphAuthError, match="expired"),
        ):
            complete_device_login({"user_code": "X"})


def _graph_message(index: int) -> dict:
    return {
        "id": f"m{index}",
        "conversationId": "c1",
        "subject": f"Subject {index}",
        "from": {"emailAddress": {"name": "Ada", "address": "ada@example.com"}},
        "receivedDateTime": "2026-11-30T18:15:00Z",
        "isRead": False,
        "bodyPreview": "Preview",
    }


def _response(payload: dict) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    return resp


class TestListMessages:
    def test_since_and_unread_build_ordered_filter(self):
        since = datetime(2026, 11, 24, 7, 0, tzinfo=timezone(timedelta(hours=-5)))
        with patch.object(
            graph.requests, "request", return_value=_response({"value": []})
        ) as get:
            GraphClient(access_token="tok").list_messages(since=since, unread_only=True)

        params = get.call_args.kwargs["params"]
        assert params["$filter"] == (
            "receivedDateTime ge 2026-11-24T12:00:00Z and isRead eq false"
        )

    def test_until_is_an_exclusive_upper_bound(self):
        since = datetime(2026, 11, 24, tzinfo=timezone.utc)
        until = datetime(2026, 11, 25, tzinfo=timezone.utc)
        with patch.object(
            graph.requests, "request", return_value=_response({"value": []})
        ) as get:
            GraphClient(access_token="tok").list_messages(since=since, until=until)

        assert get.call_args.kwargs["params"]["$filter"] == (
            "receivedDateTime ge 2026-11-24T00:00:00Z "
            "and receivedDateTime lt 2026-11-25T00:00:00Z"
        )

    def test_until_keeps_sub_second_precision(self):
        until = datetime(2026, 11, 25, 0, 0, 0, 500000, tzinfo=timezone.utc)
        with patch.object(
            graph.requests, "request", return_value=_response({"value": []})
        ) as get:
            GraphClient(access_token="tok").list_messages(until=until)

        assert get.call_args.kwargs["params"]["$filter"] == (
            "receivedDateTime lt 2026-11-25T00:00:00.500000Z"
        )

    def test_returns_conversation_and_preview(self):
        with patch.object(
            graph.requests,
            "request",
            return_value=_response({"value": [_graph_message(1)]}),
        ):
            [msg] = GraphClient(access_token="tok").list_messages()

        assert msg["conversation_id"] == "c1"
        assert msg["preview"] == "Preview"
        assert msg["date"] == datetime(2026, 11, 30, 18, 15, tzinfo=timezone.utc)

    def test_follows_next_link_until_limit(self):
        pages = [
            _response(
                {
                    "value": [_graph_message(1), _graph_message(2)],
                    "@odata.nextLink": "next",
                }
            ),
            _response({"value": [_graph_message(3), _graph_message(4)]}),
        ]
        with patch.object(graph.requests, "request", side_effect=pages) as get:
            messages = GraphClient(access_token="tok").list_messages(limit=3)

        assert [msg["id"] for msg in messages] == ["m1", "m2", "m3"]
        assert get.call_args_list[1].args == ("GET", "next")
        assert get.call_args_list[1].kwargs["params"] is None


def test_scopes_include_calendar_write():
    assert "Calendars.ReadWrite" in graph.SCOPES


def _graph_event(index: int, **overrides: object) -> dict:
    return {
        "id": f"e{index}",
        "subject": f"Meeting {index}",
        "start": {"dateTime": "2026-12-17T14:00:00.0000000", "timeZone": "UTC"},
        "end": {"dateTime": "2026-12-17T15:00:00.0000000", "timeZone": "UTC"},
        "isAllDay": False,
        "location": {"displayName": ""},
        "organizer": {"emailAddress": {"name": "Ada", "address": "ada@example.com"}},
        "responseStatus": {"response": "accepted"},
        "showAs": "busy",
        "webLink": "https://outlook.office.com/e",
        **overrides,
    }


_WINDOW_START = datetime(2026, 12, 17, 7, 0, tzinfo=timezone(timedelta(hours=-5)))
_WINDOW_END = datetime(2026, 12, 24, tzinfo=timezone.utc)


class TestListEvents:
    def test_sends_utc_window_select_and_order(self):
        with patch.object(
            graph.requests, "request", return_value=_response({"value": []})
        ) as get:
            GraphClient(access_token="tok").list_events(
                since=_WINDOW_START, until=_WINDOW_END
            )

        assert get.call_args.args == ("GET", f"{graph.GRAPH_BASE}/calendarView")
        params = get.call_args.kwargs["params"]
        assert params["startDateTime"] == "2026-12-17T12:00:00Z"
        assert params["endDateTime"] == "2026-12-24T00:00:00Z"
        assert params["$orderby"] == "start/dateTime"
        assert "showAs" in params["$select"]

    def test_flattens_event_with_aware_utc_times_and_nulls(self):
        with patch.object(
            graph.requests,
            "request",
            return_value=_response({"value": [_graph_event(1)]}),
        ):
            [event] = GraphClient(access_token="tok").list_events(
                since=_WINDOW_START, until=_WINDOW_END
            )

        assert event["start"] == datetime(2026, 12, 17, 14, tzinfo=timezone.utc)
        assert event["end"] == datetime(2026, 12, 17, 15, tzinfo=timezone.utc)
        assert event["location"] is None
        assert event["organizer_address"] == "ada@example.com"
        assert event["response"] == "accepted"
        assert event["show_as"] == "busy"

    def test_follows_next_link_until_limit(self):
        pages = [
            _response(
                {
                    "value": [_graph_event(1), _graph_event(2)],
                    "@odata.nextLink": "next",
                }
            ),
            _response({"value": [_graph_event(3)]}),
        ]
        with patch.object(graph.requests, "request", side_effect=pages) as get:
            found = GraphClient(access_token="tok").list_events(
                since=_WINDOW_START, until=_WINDOW_END, limit=3
            )

        assert [event["id"] for event in found] == ["e1", "e2", "e3"]
        assert get.call_args_list[1].args == ("GET", "next")
        assert get.call_args_list[1].kwargs["params"] is None

    def test_supplied_token_401_names_calendar_permission(self):
        with (
            patch.dict("os.environ", {"GRAPH_ACCESS_TOKEN": _jwt()}, clear=True),
            patch.object(
                graph.requests, "request", return_value=MagicMock(status_code=401)
            ),
            pytest.raises(GraphAuthError, match="Calendars.ReadBasic"),
        ):
            GraphClient().list_events(since=_WINDOW_START, until=_WINDOW_END)


class TestGetEvent:
    def test_flattens_event_with_type(self):
        payload = _graph_event(1, type="occurrence")
        with patch.object(
            graph.requests, "request", return_value=_response(payload)
        ) as get:
            event = GraphClient(access_token="tok").get_event("e1")

        assert get.call_args.args == ("GET", f"{graph.GRAPH_BASE}/events/e1")
        assert "type" in get.call_args.kwargs["params"]["$select"]
        assert event["type"] == "occurrence"
        assert event["subject"] == "Meeting 1"


class TestDeclineEvent:
    def _accepted(self) -> MagicMock:
        return MagicMock(status_code=202)

    def test_silent_by_default(self):
        with patch.object(
            graph.requests, "request", return_value=self._accepted()
        ) as post:
            GraphClient(access_token="tok").decline_event("e1")

        assert post.call_args.args == ("POST", f"{graph.GRAPH_BASE}/events/e1/decline")
        assert post.call_args.kwargs["json"] == {"sendResponse": False}

    def test_send_response_with_comment(self):
        with patch.object(
            graph.requests, "request", return_value=self._accepted()
        ) as post:
            GraphClient(access_token="tok").decline_event(
                "e1", send_response=True, comment="Out until January 4"
            )

        assert post.call_args.kwargs["json"] == {
            "sendResponse": True,
            "comment": "Out until January 4",
        }

    def test_graph_explorer_403_names_calendar_write(self, explorer, explorer_cache):
        explorer_cache.write_text(json.dumps({"access_token": _jwt()}))
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(
                graph.requests, "request", return_value=MagicMock(status_code=403)
            ),
            pytest.raises(GraphAuthError, match=r"Calendars\.ReadWrite"),
        ):
            GraphClient().decline_event("e1")

    def test_other_errors_raise(self):
        resp = MagicMock(status_code=404)
        resp.raise_for_status.side_effect = graph.requests.HTTPError(response=resp)
        with (
            patch.object(graph.requests, "request", return_value=resp),
            pytest.raises(graph.requests.HTTPError),
        ):
            GraphClient(access_token="tok").decline_event("missing")


class TestParseGraphDatetime:
    def test_utc_with_seven_fraction_digits(self):
        value = {"dateTime": "2026-12-17T14:00:00.1234567", "timeZone": "UTC"}

        assert graph._parse_graph_datetime(value) == datetime(
            2026, 12, 17, 14, 0, 0, 123456, tzinfo=timezone.utc
        )

    def test_iana_zone_converts_to_utc(self):
        value = {"dateTime": "2026-12-17T09:00:00", "timeZone": "America/New_York"}

        assert graph._parse_graph_datetime(value) == datetime(
            2026, 12, 17, 14, tzinfo=timezone.utc
        )

    def test_missing_is_none(self):
        assert graph._parse_graph_datetime(None) is None
        assert graph._parse_graph_datetime({}) is None


def _schedule_info(address: str, **overrides: object) -> dict:
    return {
        "scheduleId": address,
        "availabilityView": "0220",
        "scheduleItems": [
            {
                "isPrivate": False,
                "status": "busy",
                "subject": "Sync",
                "start": {"dateTime": "2026-12-17T15:00:00.0000000", "timeZone": "UTC"},
                "end": {"dateTime": "2026-12-17T16:00:00.0000000", "timeZone": "UTC"},
            }
        ],
        "workingHours": {
            "daysOfWeek": ["monday", "tuesday"],
            "startTime": "08:00:00.0000000",
            "endTime": "17:00:00.0000000",
            "timeZone": {"name": "Pacific Standard Time"},
        },
        **overrides,
    }


class TestGetSchedules:
    def test_posts_utc_body_with_interval(self):
        with patch.object(
            graph.requests, "request", return_value=_response({"value": []})
        ) as post:
            GraphClient(access_token="tok").get_schedules(
                ["ada@example.com", "bob@example.com"],
                since=_WINDOW_START,
                until=_WINDOW_END,
                interval=timedelta(hours=1),
            )

        assert post.call_args.args == (
            "POST",
            f"{graph.GRAPH_BASE}/calendar/getSchedule",
        )
        assert post.call_args.kwargs["json"] == {
            "schedules": ["ada@example.com", "bob@example.com"],
            "startTime": {"dateTime": "2026-12-17T12:00:00", "timeZone": "UTC"},
            "endTime": {"dateTime": "2026-12-24T00:00:00", "timeZone": "UTC"},
            "availabilityViewInterval": 60,
        }

    def test_flattens_schedule(self):
        with patch.object(
            graph.requests,
            "request",
            return_value=_response({"value": [_schedule_info("ada@example.com")]}),
        ):
            [schedule] = GraphClient(access_token="tok").get_schedules(
                ["ada@example.com"], since=_WINDOW_START, until=_WINDOW_END
            )

        assert schedule == {
            "address": "ada@example.com",
            "availability_view": "0220",
            "busy": [
                {
                    "status": "busy",
                    "start": datetime(2026, 12, 17, 15, tzinfo=timezone.utc),
                    "end": datetime(2026, 12, 17, 16, tzinfo=timezone.utc),
                }
            ],
            "working_hours": {
                "days": ["monday", "tuesday"],
                "start": "08:00:00",
                "end": "17:00:00",
                "time_zone": "Pacific Standard Time",
            },
            "error": None,
        }

    def test_per_schedule_error_passes_through(self):
        info = {
            "scheduleId": "nobody@example.com",
            "availabilityView": "",
            "scheduleItems": [],
            "error": {
                "message": "The specified user could not be found.",
                "responseCode": "ErrorMailRecipientNotFound",
            },
        }
        with patch.object(
            graph.requests, "request", return_value=_response({"value": [info]})
        ):
            [schedule] = GraphClient(access_token="tok").get_schedules(
                ["nobody@example.com"], since=_WINDOW_START, until=_WINDOW_END
            )

        assert schedule["error"] == "The specified user could not be found."
        assert schedule["busy"] == []
        assert schedule["working_hours"] is None


def _jwt(*, expires_in: int = 3600) -> str:
    def encode(part: dict) -> str:
        raw = json.dumps(part).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    claims = {"exp": int(time.time()) + expires_in}
    return f"{encode({'alg': 'none'})}.{encode(claims)}.sig"


def _completed(
    stdout: str = "", stderr: str = "", returncode: int = 0
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


_HELPER_ENV = {"GRAPH_TOKEN_COMMAND": "token-helper token --flag 'two words'"}
_OWNER_ONLY = 0o600
_UNREAD_COUNT = 2
_ONE_RETRY = 2


class TestTokenCommand:
    def test_runs_argument_list_without_a_shell(self):
        token = _jwt()
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(token)
            ) as run,
        ):
            assert get_token() == token

        assert run.call_args.args[0] == ["token-helper", "token", "--flag", "two words"]
        assert "shell" not in run.call_args.kwargs

    def test_metacharacters_stay_literal_arguments(self):
        env = {"GRAPH_TOKEN_COMMAND": "helper; rm -rf ~ $(whoami)"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(_jwt())
            ) as run,
        ):
            get_token()

        assert run.call_args.args[0] == ["helper;", "rm", "-rf", "~", "$(whoami)"]

    def test_reads_access_token_from_json_output(self):
        token = _jwt()
        output = json.dumps(
            {"access_token": token, "expires_at": "2026-12-01T22:00:00Z"}
        )
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", return_value=_completed(output)),
        ):
            assert get_token() == token

    def test_caches_token_owner_only_and_reuses_it(self, command_cache):
        token = _jwt()
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(token)
            ) as run,
        ):
            assert get_token() == token
            assert get_token() == token

        run.assert_called_once()
        assert stat.S_IMODE(command_cache.stat().st_mode) == _OWNER_ONLY
        record = json.loads(command_cache.read_text())
        assert record["access_token"] == token
        assert record["expires_at"].endswith("Z")

    def test_expired_cache_reruns_helper(self, command_cache):
        command_cache.write_text(json.dumps({"access_token": _jwt(expires_in=-60)}))
        fresh = _jwt()
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(fresh)
            ) as run,
        ):
            assert get_token() == fresh
        run.assert_called_once()

    def test_cache_ignored_without_command(self, command_cache):
        command_cache.write_text(json.dumps({"access_token": _jwt()}))
        with (
            patch.dict("os.environ", {}, clear=True),
            pytest.raises(GraphNotConfiguredError, match="GRAPH_TOKEN_COMMAND"),
        ):
            get_token()

    def test_failure_carries_helper_message_and_hint(self):
        stderr = json.dumps(
            {
                "error": {
                    "code": "sign_in_required",
                    "message": "Graph Explorer is signed out.",
                    "hint": "token-helper token --headed",
                }
            }
        )
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess,
                "run",
                return_value=_completed(stderr=stderr, returncode=4),
            ),
            pytest.raises(
                GraphAuthError, match="exited 4: Graph Explorer is signed out"
            ) as info,
        ):
            get_token()
        assert info.value.hint == "token-helper token --headed"

    def test_plain_stderr_uses_last_line(self):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess,
                "run",
                return_value=_completed(stderr="loading\nboom\n", returncode=1),
            ),
            pytest.raises(GraphAuthError, match="exited 1: boom"),
        ):
            get_token()

    def test_missing_program(self):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", side_effect=FileNotFoundError),
            pytest.raises(GraphAuthError, match="'token-helper' was not found"),
        ):
            get_token()

    def test_timeout(self):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("token-helper", 180),
            ),
            pytest.raises(GraphAuthError, match="did not finish"),
        ):
            get_token()

    @pytest.mark.parametrize("stdout", ["not-a-jwt", "", '{"token": "x"}', "{bad"])
    def test_rejects_output_that_is_not_a_token(self, stdout, command_cache):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", return_value=_completed(stdout)),
            pytest.raises(GraphAuthError, match="GRAPH_TOKEN_COMMAND"),
        ):
            get_token()
        assert not command_cache.exists()

    def test_rejects_expired_token(self):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(_jwt(expires_in=-60))
            ),
            pytest.raises(GraphAuthError, match="unexpired"),
        ):
            get_token()

    def test_supplied_token_wins_without_running_helper(self):
        token = _jwt()
        env = {**_HELPER_ENV, "GRAPH_ACCESS_TOKEN": token}
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(graph.subprocess, "run") as run,
        ):
            assert get_token() == token
        run.assert_not_called()

    def test_runs_after_msal_refresh_fails(self):
        token = _jwt()
        with (
            patch.dict("os.environ", {**_CONFIGURED, **_HELPER_ENV}, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
            patch.object(graph.subprocess, "run", return_value=_completed(token)),
        ):
            assert get_token() == token


class TestTokenCommandAuthState:
    def test_ok_when_helper_succeeds(self):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", return_value=_completed(_jwt())),
        ):
            assert get_auth_state() is AuthState.OK

    def test_helper_failure_raises_with_its_hint(self):
        stderr = json.dumps(
            {"error": {"message": "signed out", "hint": "helper --headed"}}
        )
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess,
                "run",
                return_value=_completed(stderr=stderr, returncode=4),
            ),
            pytest.raises(GraphAuthError, match="signed out") as excinfo,
        ):
            get_auth_state()
        assert excinfo.value.hint == "helper --headed"


class TestHelperTokenRetry:
    def _unauthorized(self) -> MagicMock:
        return MagicMock(status_code=401)

    def test_401_clears_cache_and_retries_once(self, command_cache):
        stale, fresh = _jwt(), _jwt(expires_in=7200)
        command_cache.write_text(json.dumps({"access_token": stale}))
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(fresh)
            ) as run,
            patch.object(
                graph.requests,
                "request",
                side_effect=[
                    self._unauthorized(),
                    _response({"unreadItemCount": _UNREAD_COUNT}),
                ],
            ) as request,
        ):
            assert GraphClient().count_unread() == _UNREAD_COUNT

        run.assert_called_once()
        auth = [
            call.kwargs["headers"]["Authorization"] for call in request.call_args_list
        ]
        assert auth == [f"Bearer {stale}", f"Bearer {fresh}"]

    def test_second_401_raises_without_another_retry(self, command_cache):
        command_cache.write_text(json.dumps({"access_token": _jwt()}))
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", return_value=_completed(_jwt())),
            patch.object(
                graph.requests, "request", return_value=self._unauthorized()
            ) as request,
            pytest.raises(GraphAuthError, match="freshly fetched"),
        ):
            GraphClient().count_unread()
        assert request.call_count == _ONE_RETRY

    def test_supplied_token_401_is_not_retried(self):
        with (
            patch.dict("os.environ", {"GRAPH_ACCESS_TOKEN": _jwt()}, clear=True),
            patch.object(
                graph.requests, "request", return_value=self._unauthorized()
            ) as request,
            pytest.raises(GraphAuthError, match="GRAPH_ACCESS_TOKEN was rejected"),
        ):
            GraphClient().count_unread()
        assert request.call_count == 1


class TestHelperLookup:
    @pytest.fixture
    def beside_interpreter(self, tmp_path):
        helper = tmp_path / "token-helper"
        helper.write_text("#!/bin/sh\n")
        helper.chmod(0o755)
        with patch.object(graph.sys, "executable", str(tmp_path / "python")):
            yield helper

    def _run_argv0(self, command: str) -> str:
        with (
            patch.dict("os.environ", {"GRAPH_TOKEN_COMMAND": command}, clear=True),
            patch.object(
                graph.subprocess, "run", return_value=_completed(_jwt())
            ) as run,
        ):
            get_token()
        return run.call_args.args[0][0]

    def test_found_beside_interpreter_when_not_on_path(self, beside_interpreter):
        with patch.object(graph.shutil, "which", return_value=None):
            assert self._run_argv0("token-helper token") == str(beside_interpreter)

    def test_path_wins_over_interpreter_directory(self, beside_interpreter):
        with patch.object(graph.shutil, "which", return_value="/usr/bin/token-helper"):
            assert self._run_argv0("token-helper token") == "token-helper"

    def test_name_with_slash_skips_lookup(self, beside_interpreter):
        with patch.object(graph.shutil, "which", return_value=None):
            assert self._run_argv0("./token-helper token") == "./token-helper"

    def test_missing_everywhere_names_both_places(self, tmp_path):
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.shutil, "which", return_value=None),
            patch.object(graph.sys, "executable", str(tmp_path / "python")),
            patch.object(graph.subprocess, "run", side_effect=FileNotFoundError),
            pytest.raises(GraphAuthError, match=f"PATH or in {tmp_path}"),
        ):
            get_token()


def _explorer_token(token: str) -> GraphExplorerToken:
    return GraphExplorerToken(token, token_expiry(token))


@pytest.fixture
def explorer(explorer_installed):
    """Turn the graph-explorer extra on and replace its browser-driving get_token."""
    pytest.importorskip("ess_microsoft_graph_explorer")
    explorer_installed.return_value = True
    with patch("ess_microsoft_graph_explorer.get_token") as fetch:
        yield fetch


def test_available_follows_find_spec():
    with patch.object(graph.importlib.util, "find_spec", return_value=None) as find:
        assert is_graph_explorer_available() is False
    find.assert_called_once_with("ess_microsoft_graph_explorer")


class TestGraphExplorerSource:
    def test_used_when_nothing_else_is_configured(self, explorer, explorer_cache):
        token = _jwt()
        explorer.return_value = _explorer_token(token)
        with patch.dict("os.environ", {}, clear=True):
            assert get_token() == token

        explorer.assert_called_once_with(headed=False)
        assert stat.S_IMODE(explorer_cache.stat().st_mode) == _OWNER_ONLY
        record = json.loads(explorer_cache.read_text())
        assert record["access_token"] == token
        assert record["expires_at"].endswith("Z")

    def test_cached_token_skips_the_browser(self, explorer, explorer_cache):
        token = _jwt()
        explorer_cache.write_text(json.dumps({"access_token": token}))
        with patch.dict("os.environ", {}, clear=True):
            assert get_token() == token
        explorer.assert_not_called()

    def test_expired_cache_fetches_again(self, explorer, explorer_cache):
        explorer_cache.write_text(json.dumps({"access_token": _jwt(expires_in=-60)}))
        fresh = _jwt()
        explorer.return_value = _explorer_token(fresh)
        with patch.dict("os.environ", {}, clear=True):
            assert get_token() == fresh
        explorer.assert_called_once()

    def test_token_command_wins(self, explorer):
        token = _jwt()
        with (
            patch.dict("os.environ", _HELPER_ENV, clear=True),
            patch.object(graph.subprocess, "run", return_value=_completed(token)),
        ):
            assert get_token() == token
        explorer.assert_not_called()

    def test_supplied_token_wins(self, explorer):
        token = _jwt()
        with patch.dict("os.environ", {"GRAPH_ACCESS_TOKEN": token}, clear=True):
            assert get_token() == token
        explorer.assert_not_called()

    def test_app_registration_skips_it_until_used(self, explorer):
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
            pytest.raises(GraphAuthError, match="Not signed in"),
        ):
            get_token()
        explorer.assert_not_called()

    def test_app_registration_uses_it_after_graph_explorer_login(
        self, explorer, explorer_cache
    ):
        explorer_cache.write_text(json.dumps({"access_token": _jwt(expires_in=-60)}))
        fresh = _jwt()
        explorer.return_value = _explorer_token(fresh)
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
        ):
            assert get_token() == fresh

    def test_signed_out_raises_with_login_hint(self, explorer):
        explorer.side_effect = SignInRequiredError("signed out")
        with (
            patch.dict("os.environ", {}, clear=True),
            pytest.raises(GraphSignInRequiredError, match="signed out") as info,
        ):
            get_token()
        assert info.value.hint == "ess-outlook login --graph-explorer"

    def test_browser_failure_is_auth_error(self, explorer, explorer_cache):
        explorer.side_effect = GraphExplorerError("Chrome is not installed")
        with (
            patch.dict("os.environ", {}, clear=True),
            pytest.raises(GraphAuthError, match="Chrome is not installed"),
        ):
            get_token()
        assert not explorer_cache.exists()


class TestGraphExplorerAuthState:
    def test_ok_when_token_available(self, explorer):
        explorer.return_value = _explorer_token(_jwt())
        with patch.dict("os.environ", {}, clear=True):
            assert get_auth_state() is AuthState.OK

    def test_signed_out(self, explorer):
        explorer.side_effect = SignInRequiredError("signed out")
        with patch.dict("os.environ", {}, clear=True):
            assert get_auth_state() is AuthState.SIGNED_OUT

    def test_not_installed_is_not_configured(self):
        with patch.dict("os.environ", {}, clear=True):
            assert get_auth_state() is AuthState.NOT_CONFIGURED


class TestSignInHint:
    def test_graph_explorer_login_with_app_registration(self, explorer, explorer_cache):
        explorer_cache.write_text(json.dumps({"access_token": _jwt(expires_in=-60)}))
        explorer.side_effect = SignInRequiredError("signed out")
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
        ):
            assert get_auth_state() is AuthState.SIGNED_OUT
            assert get_sign_in_hint() == "ess-outlook login --graph-explorer"

    def test_app_registration_alone_has_no_hint(self, explorer):
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
        ):
            assert get_sign_in_hint() is None

    def test_not_installed_has_no_hint(self):
        with patch.dict("os.environ", {}, clear=True):
            assert get_sign_in_hint() is None


class TestGraphExplorerLogin:
    def test_opens_a_visible_window_and_caches(self, explorer, explorer_cache):
        token = _jwt()
        explorer.return_value = _explorer_token(token)

        assert login_with_graph_explorer() == token
        explorer.assert_called_once_with(headed=True)
        assert json.loads(explorer_cache.read_text())["access_token"] == token

    def test_without_the_extra_is_not_configured(self):
        with pytest.raises(GraphNotConfiguredError, match="graph-explorer"):
            login_with_graph_explorer()


class TestGraphExplorerTokenRejected:
    def test_401_clears_cache_and_retries_once(self, explorer, explorer_cache):
        stale, fresh = _jwt(), _jwt(expires_in=7200)
        explorer_cache.write_text(json.dumps({"access_token": stale}))
        explorer.return_value = _explorer_token(fresh)
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(
                graph.requests,
                "request",
                side_effect=[
                    MagicMock(status_code=401),
                    _response({"unreadItemCount": _UNREAD_COUNT}),
                ],
            ) as request,
        ):
            assert GraphClient().count_unread() == _UNREAD_COUNT

        explorer.assert_called_once_with(headed=False)
        auth = [
            call.kwargs["headers"]["Authorization"] for call in request.call_args_list
        ]
        assert auth == [f"Bearer {stale}", f"Bearer {fresh}"]

    def test_401_ignores_stale_helper_cache_when_helper_unset(
        self, explorer, explorer_cache, command_cache
    ):
        stale, fresh = _jwt(), _jwt(expires_in=7200)
        command_cache.write_text(json.dumps({"access_token": stale}))
        explorer_cache.write_text(json.dumps({"access_token": stale}))
        explorer.return_value = _explorer_token(fresh)
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(
                graph.requests,
                "request",
                side_effect=[
                    MagicMock(status_code=401),
                    _response({"unreadItemCount": _UNREAD_COUNT}),
                ],
            ) as request,
        ):
            assert GraphClient().count_unread() == _UNREAD_COUNT

        explorer.assert_called_once_with(headed=False)
        auth = [
            call.kwargs["headers"]["Authorization"] for call in request.call_args_list
        ]
        assert auth == [f"Bearer {stale}", f"Bearer {fresh}"]
        assert graph._cached_token(explorer_cache) == fresh
        assert graph._cached_token(command_cache) == stale

    def test_403_names_modify_permissions_and_drops_cache(
        self, explorer, explorer_cache
    ):
        explorer_cache.write_text(json.dumps({"access_token": _jwt()}))
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(
                graph.requests, "request", return_value=MagicMock(status_code=403)
            ) as request,
            pytest.raises(
                GraphAuthError, match=r"Calendars\.ReadBasic under Modify permissions"
            ),
        ):
            GraphClient().list_events(since=_WINDOW_START, until=_WINDOW_END)

        assert request.call_count == 1
        assert graph._cached_token(explorer_cache) is None
        explorer.assert_not_called()

    def test_401_with_app_registration_retries_through_graph_explorer(
        self, explorer, explorer_cache
    ):
        explorer_cache.write_text(json.dumps({"access_token": _jwt()}))
        fresh = _jwt(expires_in=7200)
        explorer.return_value = _explorer_token(fresh)
        with (
            patch.dict("os.environ", _CONFIGURED, clear=True),
            patch.object(graph, "_get_app", return_value=_app()),
            patch.object(
                graph.requests,
                "request",
                side_effect=[
                    MagicMock(status_code=401),
                    _response({"unreadItemCount": _UNREAD_COUNT}),
                ],
            ),
        ):
            assert GraphClient().count_unread() == _UNREAD_COUNT
        assert graph._cached_token(explorer_cache) == fresh
