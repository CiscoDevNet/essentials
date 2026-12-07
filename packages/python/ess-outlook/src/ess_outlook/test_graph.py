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

from ess_outlook import graph
from ess_outlook.graph import (
    AuthState,
    GraphAuthError,
    GraphClient,
    GraphNotConfiguredError,
    begin_device_login,
    complete_device_login,
    get_auth_state,
    get_token,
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
