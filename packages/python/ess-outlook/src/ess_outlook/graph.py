"""Microsoft Graph API client for Outlook email and calendar."""

from __future__ import annotations

import base64
import binascii
import importlib.util
import json
import logging
import os
import shlex
import shutil
import subprocess  # nosec B404  # runs GRAPH_TOKEN_COMMAND with list args, no shell
import sys
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import msal
import requests
from decouple import strtobool
from ess_dirs import cache_dir, write_secure

GRAPH_BASE = "https://graph.microsoft.com/v1.0/me"
SCOPES = ["Mail.ReadWrite", "Calendars.ReadWrite"]

# getSchedule limits from the Graph documentation.
MAX_SCHEDULES = 20
MAX_SCHEDULE_WINDOW = timedelta(days=62)
MIN_SCHEDULE_INTERVAL = timedelta(minutes=5)
MAX_SCHEDULE_INTERVAL = timedelta(minutes=1440)

_MAIL_GRANTS = "Mail.Read (Mail.ReadWrite to modify)"
_CALENDAR_GRANTS = "Calendars.ReadBasic"
_CALENDAR_WRITE_GRANTS = "Calendars.ReadWrite"

_CACHE_TOOL = "ess-outlook"
_MSAL_CACHE_FILE = "graph_token_cache.json"
_COMMAND_CACHE_FILE = "graph_token_command.json"
_GRAPH_EXPLORER_CACHE_FILE = "graph_explorer_token.json"

_GRAPH_EXPLORER_MODULE = "ess_microsoft_graph_explorer"
_GRAPH_EXPLORER_LOGIN_HINT = "ess-outlook login --graph-explorer"
GRAPH_EXPLORER_INSTALL_HINT = (
    "uv tool install 'ess-outlook[graph-explorer]' "
    "(in a uv workspace: uv sync --all-packages)"
)

# Backstop for a GRAPH_TOKEN_COMMAND helper that hangs. Helpers are expected
# to run without prompting; a browser-driven one takes well under a minute.
_TOKEN_COMMAND_TIMEOUT_SECONDS = 180

# Treat a token as spent this many seconds before its actual expiry, so a
# long-running command does not fail mid-flight.
_EXPIRY_BUFFER_SECONDS = 300

# Loopback port for the interactive flow. 0 lets MSAL pick any free port,
# which requires the app registration to list "http://localhost" as a redirect
# URI. Registrations without one fail with AADSTS50011, so the flow is opt-in
# via GRAPH_INTERACTIVE_AUTH rather than attempted by default.
_INTERACTIVE_REDIRECT_PORT = 0

# Cap the wait on the loopback redirect. Without this, a rejected redirect URI
# leaves the browser on an error page and MSAL listening forever.
_INTERACTIVE_TIMEOUT_SECONDS = 90

# Graph's documented maximum $top for message collections.
_MAX_PAGE_SIZE = 1000
_LIST_SELECT = "id,conversationId,subject,from,receivedDateTime,isRead,bodyPreview"
_EVENT_PAGE_SIZE = 100
_EVENT_SELECT = (
    "id,subject,start,end,isAllDay,location,organizer,responseStatus,showAs,"
    "type,webLink"
)

logger = logging.getLogger(__name__)


class GraphAuthError(Exception):
    """Raised when Graph API authentication fails.

    Attributes:
        hint: A command to run next, when the failure names one (for
            example, a ``GRAPH_TOKEN_COMMAND`` helper asking for a visible
            sign-in), else None.
    """

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


class GraphNotConfiguredError(GraphAuthError):
    """Raised when neither an app registration nor a supplied token is configured."""


class GraphSignInRequiredError(GraphAuthError):
    """Raised when Graph Explorer's saved browser session is signed out."""


class AuthState(StrEnum):
    """Whether Graph calls can be made without prompting the user."""

    OK = "ok"
    SIGNED_OUT = "signed_out"
    NOT_CONFIGURED = "not_configured"


def _cast_bool(value: str) -> bool:
    """Coerce an environment value to a bool, tolerating stray whitespace.

    Uses decouple's vocabulary (``1``/``true``/``yes``/``y``/``on``/``t`` and
    their negatives) and raises ``ValueError`` on anything else, so a typo
    surfaces instead of silently leaving a flag off.
    """
    value = value.strip()
    return bool(strtobool(value)) if value else False


def _get_env(name: str) -> str:
    """Read a stripped environment value.

    Reads the process environment only. Populating it from a ``.env`` file is
    the entrypoint's job (``__main__.load_dotenv``), so importing this module
    never picks up configuration the caller did not supply.
    """
    return os.environ.get(name, "").strip()


def _parse_date(value: str) -> datetime:
    """Parse an ISO-8601 date string into a timezone-aware datetime."""
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _get_app() -> msal.PublicClientApplication:
    """Build an MSAL app using env vars for client/tenant."""
    client_id = _get_env("CLIENT_ID")
    tenant_id = _get_env("TENANT_ID")
    if not client_id or not tenant_id:
        msg = "CLIENT_ID and TENANT_ID must be set in environment or .env"
        raise GraphNotConfiguredError(msg)

    authority = f"https://login.microsoftonline.com/{tenant_id}"
    cache = msal.SerializableTokenCache()
    cache_path = _msal_cache_path()
    if cache_path.exists():
        cache.deserialize(cache_path.read_text())

    return msal.PublicClientApplication(
        client_id, authority=authority, token_cache=cache
    )


def _msal_cache_path() -> Path:
    return cache_dir(_CACHE_TOOL) / _MSAL_CACHE_FILE


def _save_cache(app: msal.PublicClientApplication) -> None:
    """Persist the MSAL token cache to disk with restrictive permissions."""
    cache = app.token_cache
    if cache.has_state_changed:
        write_secure(str(_msal_cache_path()), cache.serialize())


def _token_expiry(token: str) -> int | None:
    """Return a JWT's ``exp`` claim as epoch seconds, or None if unreadable."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    try:
        return int(claims["exp"])
    except (KeyError, TypeError, ValueError):
        return None


def _is_token_expired(token: str) -> bool:
    """Report whether a JWT's ``exp`` claim has passed.

    Unparseable tokens are reported as expired so the caller falls back to a
    real sign-in rather than sending a malformed header.
    """
    expires_at = _token_expiry(token)
    if expires_at is None:
        return True
    return time.time() > (expires_at - _EXPIRY_BUFFER_SECONDS)


def _get_supplied_token() -> str | None:
    """Return a usable ``GRAPH_ACCESS_TOKEN``, or None if absent or expired."""
    token = _get_env("GRAPH_ACCESS_TOKEN")
    if not token:
        return None

    if _is_token_expired(token):
        logger.warning(
            "GRAPH_ACCESS_TOKEN is expired or invalid; falling back to sign-in. "
            "Paste a fresh token to skip this."
        )
        os.environ.pop("GRAPH_ACCESS_TOKEN", None)
        return None

    return token


def is_browser_login_enabled() -> bool:
    """Report whether ``GRAPH_INTERACTIVE_AUTH`` opts in to browser sign-in."""
    return _cast_bool(_get_env("GRAPH_INTERACTIVE_AUTH"))


def _acquire_silent(app: msal.PublicClientApplication) -> str | None:
    """Refresh a cached token without prompting, or return None."""
    accounts = app.get_accounts()
    if not accounts:
        return None
    result = app.acquire_token_silent(SCOPES, account=accounts[0])
    if not result or "access_token" not in result:
        return None
    _save_cache(app)
    return result["access_token"]


def is_app_registration_configured() -> bool:
    """Report whether ``CLIENT_ID`` and ``TENANT_ID`` are both set."""
    return bool(_get_env("CLIENT_ID") and _get_env("TENANT_ID"))


def _get_app_if_configured() -> msal.PublicClientApplication | None:
    """Build the MSAL app, or return None when no app registration is set."""
    try:
        return _get_app()
    except GraphNotConfiguredError:
        return None


# === Cached tokens from GRAPH_TOKEN_COMMAND and Graph Explorer ===


def _command_cache_path() -> Path:
    return cache_dir(_CACHE_TOOL) / _COMMAND_CACHE_FILE


def _graph_explorer_cache_path() -> Path:
    return cache_dir(_CACHE_TOOL) / _GRAPH_EXPLORER_CACHE_FILE


def _cached_token(path: Path) -> str | None:
    """Return the token cached at *path*, expired or not."""
    try:
        record = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.debug("Token cache %s is unreadable; ignoring it", path.name)
        return None
    token = record.get("access_token") if isinstance(record, dict) else None
    return token if isinstance(token, str) and token else None


def _read_unexpired_cache(path: Path) -> str | None:
    """Return the token cached at *path* while it is still unexpired."""
    token = _cached_token(path)
    if token is None or _is_token_expired(token):
        return None
    return token


def _write_token_cache(path: Path, token: str, expires_at: int) -> None:
    """Cache *token* owner-only, with its expiry as an RFC 3339 timestamp."""
    record = {
        "access_token": token,
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }
    write_secure(str(path), json.dumps(record))


def _discard_cached_token(path: Path) -> None:
    """Empty the cache at *path* but keep the file.

    The Graph Explorer cache file doubles as the record that the user chose
    ``login --graph-explorer``, so a rejected token must not delete it.
    """
    if path.exists():
        write_secure(str(path), "{}")


def _refreshable_cache_for(token: str) -> Path | None:
    """Return the cache *token* came from, when its source can fetch a new one.

    The helper cache counts only while ``GRAPH_TOKEN_COMMAND`` is set: after a
    switch to Graph Explorer, both caches can hold the same token.
    """
    paths = [_graph_explorer_cache_path()]
    if _get_env("GRAPH_TOKEN_COMMAND"):
        paths.insert(0, _command_cache_path())
    for path in paths:
        if _cached_token(path) == token:
            return path
    return None


# === GRAPH_TOKEN_COMMAND ===


def _helper_failure(stderr: str) -> tuple[str, str | None]:
    """Pull a message and hint from a helper's stderr.

    Understands the JSON error object the repo's CLIs write
    (``{"error": {"message": ..., "hint": ...}}``) and falls back to the
    last non-blank line of plain text.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "no error output", None
    last = lines[-1]
    if last.startswith("{"):
        try:
            error = json.loads(last).get("error", {})
        except (ValueError, AttributeError):
            error = {}
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"]), error.get("hint")
    return last, None


def _parse_command_output(stdout: str) -> str:
    """Read the token from a helper's stdout: a JSON object or the bare token."""
    text = stdout.strip()
    if text.startswith("{"):
        try:
            record = json.loads(text)
        except ValueError as exc:
            msg = "GRAPH_TOKEN_COMMAND printed malformed JSON."
            raise GraphAuthError(msg) from exc
        token = record.get("access_token") if isinstance(record, dict) else None
        if not isinstance(token, str) or not token:
            msg = "GRAPH_TOKEN_COMMAND printed JSON without an access_token."
            raise GraphAuthError(msg)
        return token.strip()
    return text


def _resolve_program(name: str) -> str:
    """Find a bare program name on PATH, else beside this Python interpreter.

    Running ``.venv/bin/ess-outlook`` directly, or a ``uv tool install``,
    leaves the helper's directory off PATH even though the helper is
    installed next to ess-outlook's interpreter.
    """
    if "/" in name or shutil.which(name):
        return name
    sibling = Path(sys.executable).parent / name
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    return name


def _run_token_command(command: str) -> str:
    """Run the ``GRAPH_TOKEN_COMMAND`` helper, cache its token, and return it."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        msg = f"GRAPH_TOKEN_COMMAND is not a valid command line: {exc}"
        raise GraphAuthError(msg) from exc
    if not argv:
        msg = "GRAPH_TOKEN_COMMAND is empty."
        raise GraphAuthError(msg)

    program = argv[0]
    logger.info("Getting a Graph token from GRAPH_TOKEN_COMMAND (%s)", program)
    try:
        result = subprocess.run(  # nosec B603  # user-configured helper, list args, no shell
            [_resolve_program(program), *argv[1:]],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_TOKEN_COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        msg = (
            f"GRAPH_TOKEN_COMMAND: {program!r} was not found on PATH or in "
            f"{Path(sys.executable).parent}."
        )
        raise GraphAuthError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = (
            f"GRAPH_TOKEN_COMMAND did not finish within "
            f"{_TOKEN_COMMAND_TIMEOUT_SECONDS}s."
        )
        raise GraphAuthError(msg) from exc

    if result.returncode != 0:
        detail, hint = _helper_failure(result.stderr)
        msg = f"GRAPH_TOKEN_COMMAND exited {result.returncode}: {detail}"
        raise GraphAuthError(msg, hint=hint)

    token = _parse_command_output(result.stdout)
    expires_at = _token_expiry(token)
    if expires_at is None or _is_token_expired(token):
        msg = "GRAPH_TOKEN_COMMAND did not print an unexpired access token (a JWT)."
        raise GraphAuthError(msg)

    _write_token_cache(_command_cache_path(), token, expires_at)
    return token


def _get_command_token() -> str | None:
    """Return a helper token, cached or fresh; None if no helper is configured.

    Raises:
        GraphAuthError: The helper is configured but did not produce a token.
    """
    command = _get_env("GRAPH_TOKEN_COMMAND")
    if not command:
        return None
    return _read_unexpired_cache(_command_cache_path()) or _run_token_command(command)


# === Graph Explorer (optional graph-explorer extra) ===


def is_graph_explorer_available() -> bool:
    """Report whether the optional ``graph-explorer`` extra is installed."""
    return importlib.util.find_spec(_GRAPH_EXPLORER_MODULE) is not None


def _should_use_graph_explorer(app: msal.PublicClientApplication | None) -> bool:
    """Decide whether Graph Explorer is a token source for this call.

    With an app registration configured, Graph Explorer is used only after a
    ``login --graph-explorer`` has left its cache behind. Otherwise a lapsed
    MSAL sign-in would start a headless browser that waits for a session
    that may not exist.
    """
    if not is_graph_explorer_available():
        return False
    return app is None or _graph_explorer_cache_path().exists()


def _fetch_graph_explorer_token(*, headed: bool) -> str:
    """Read a token from Graph Explorer's browser session and cache it.

    Raises:
        GraphSignInRequiredError: Headless, and the saved session is signed out.
        GraphAuthError: The browser failed or sign-in did not finish.
    """
    import ess_microsoft_graph_explorer as explorer  # noqa: PLC0415 -- optional extra; importing it loads Playwright

    logger.info("Getting a Graph token from Graph Explorer")
    try:
        result = explorer.get_token(headed=headed)
    except explorer.SignInRequiredError as exc:
        raise GraphSignInRequiredError(
            str(exc), hint=_GRAPH_EXPLORER_LOGIN_HINT
        ) from exc
    except explorer.GraphExplorerError as exc:
        msg = f"Graph Explorer did not provide a token: {exc}"
        raise GraphAuthError(msg, hint=_GRAPH_EXPLORER_LOGIN_HINT) from exc

    _write_token_cache(
        _graph_explorer_cache_path(),
        result.access_token,
        int(result.expires_at.timestamp()),
    )
    return result.access_token


def _get_graph_explorer_token() -> str:
    """Return Graph Explorer's cached token while unexpired, else a fresh headless one.

    Raises:
        GraphSignInRequiredError: The saved session is signed out.
        GraphAuthError: The browser failed.
    """
    return _read_unexpired_cache(
        _graph_explorer_cache_path()
    ) or _fetch_graph_explorer_token(headed=False)


def login_with_graph_explorer() -> str:
    """Sign in through Graph Explorer in a visible Chrome window, then cache the token.

    Needs no app registration, so it works where Conditional Access blocks
    device code. The token carries only the scopes consented to under
    **Modify permissions** in Graph Explorer.

    Raises:
        GraphNotConfiguredError: The graph-explorer extra is not installed.
        GraphAuthError: The window was closed or sign-in did not finish in
            time.
    """
    if not is_graph_explorer_available():
        msg = (
            "Graph Explorer sign-in needs the graph-explorer extra: "
            f"{GRAPH_EXPLORER_INSTALL_HINT}"
        )
        raise GraphNotConfiguredError(msg)
    return _fetch_graph_explorer_token(headed=True)


def _graph_explorer_state() -> AuthState:
    """Report OK when Graph Explorer yields a token, else SIGNED_OUT if signed out."""
    try:
        _get_graph_explorer_token()
    except GraphSignInRequiredError:
        return AuthState.SIGNED_OUT
    return AuthState.OK


def get_auth_state() -> AuthState:
    """Report whether a token is available without prompting.

    Checks an unexpired ``GRAPH_ACCESS_TOKEN``, then a silent MSAL refresh
    from the on-disk cache, then ``GRAPH_TOKEN_COMMAND`` (its cached token,
    else running it), then Graph Explorer (its cached token, else a headless
    browser). Never opens a visible window or starts a device flow; a helper
    is expected to run without prompting.

    Raises:
        GraphAuthError: ``GRAPH_TOKEN_COMMAND`` or Graph Explorer ran and
            failed for a reason other than being signed out. Its ``hint``
            is the next step, which ``ess-outlook login`` may not be.
    """
    had_supplied_token = bool(_get_env("GRAPH_ACCESS_TOKEN"))
    if _get_supplied_token():
        return AuthState.OK
    app = _get_app_if_configured()
    if app is not None and _acquire_silent(app):
        return AuthState.OK
    if _get_command_token():
        return AuthState.OK
    if _should_use_graph_explorer(app):
        return _graph_explorer_state()
    if app is not None or had_supplied_token:
        return AuthState.SIGNED_OUT
    return AuthState.NOT_CONFIGURED


def get_sign_in_hint() -> str | None:
    """Name the login command that renews a signed-out Graph Explorer source.

    Plain ``ess-outlook login`` picks the app registration whenever one is
    configured, so it would not renew a lapsed Graph Explorer session.

    Returns:
        ``ess-outlook login --graph-explorer`` when Graph Explorer is the
        token source, else None.
    """
    if _should_use_graph_explorer(_get_app_if_configured()):
        return _GRAPH_EXPLORER_LOGIN_HINT
    return None


def begin_device_login() -> dict:
    """Start a device-code sign-in.

    Returns:
        MSAL's flow dict. Show the user ``user_code`` and ``verification_uri``,
        then pass the dict to ``complete_device_login``. ``expires_at`` is the
        epoch time after which the code is no longer accepted.

    Raises:
        GraphNotConfiguredError: ``CLIENT_ID`` or ``TENANT_ID`` is not set.
        GraphAuthError: Entra ID refused to start the flow.
    """
    flow = _get_app().initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        msg = flow.get("error_description", "Failed to initiate device flow")
        raise GraphAuthError(msg)
    return flow


def complete_device_login(flow: dict) -> str:
    """Block until the user finishes the device-code sign-in, then cache the token.

    Raises:
        GraphAuthError: The code expired, was declined, or was blocked by
            Conditional Access.
    """
    app = _get_app()
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        error = result.get("error_description", "Authentication failed")
        msg = (
            f"Authentication failed: {error}\n"
            "If Conditional Access blocks device code, run "
            f"'{_GRAPH_EXPLORER_LOGIN_HINT}', or set GRAPH_INTERACTIVE_AUTH=1 "
            "with an app registration that allows http://localhost."
        )
        raise GraphAuthError(msg)
    _save_cache(app)
    return result["access_token"]


def login_with_browser() -> str:
    """Sign in through the system browser via a loopback redirect, then cache the token.

    Conditional Access policies commonly block device code while allowing
    the same authorization-code grant from a browser on a managed device.
    Requires an app registration listing ``http://localhost`` as a redirect
    URI.

    Raises:
        GraphNotConfiguredError: ``CLIENT_ID`` or ``TENANT_ID`` is not set.
        GraphAuthError: The browser was unreachable, the redirect URI was
            rejected, or sign-in did not complete in time.
    """
    app = _get_app()
    try:
        result = app.acquire_token_interactive(
            SCOPES,
            port=_INTERACTIVE_REDIRECT_PORT,
            timeout=_INTERACTIVE_TIMEOUT_SECONDS,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as exc:
        msg = f"Browser sign-in failed: {exc}"
        raise GraphAuthError(msg) from exc

    if not result or "access_token" not in result:
        msg = (
            "Browser sign-in did not complete. If the browser showed AADSTS50011 "
            f"(redirect URI mismatch), client {app.client_id} has no "
            "'http://localhost' redirect URI."
        )
        raise GraphAuthError(msg)
    _save_cache(app)
    return result["access_token"]


def get_token() -> str:
    """Acquire a Graph API access token without prompting.

    Uses an unexpired ``GRAPH_ACCESS_TOKEN``, else a silent refresh from the
    on-disk MSAL cache, else ``GRAPH_TOKEN_COMMAND``: its cached token while
    unexpired, otherwise a fresh one from running it. Last comes Graph
    Explorer, when the graph-explorer extra is installed: its cached token,
    otherwise one read from a headless browser. Signing in is a separate,
    explicit step: ``begin_device_login``/``complete_device_login``,
    ``login_with_browser``, or ``login_with_graph_explorer``.

    Raises:
        GraphNotConfiguredError: No app registration, supplied token, token
            command, or graph-explorer extra.
        GraphSignInRequiredError: Graph Explorer's saved session is signed out.
        GraphAuthError: Configured, but no source produced a token.
    """
    supplied_token = _get_supplied_token()
    if supplied_token:
        return supplied_token

    app = _get_app_if_configured()
    if app is not None:
        token = _acquire_silent(app)
        if token:
            return token

    token = _get_command_token()
    if token:
        return token

    if _should_use_graph_explorer(app):
        return _get_graph_explorer_token()

    if app is None:
        msg = (
            "Set CLIENT_ID and TENANT_ID, GRAPH_ACCESS_TOKEN, or "
            "GRAPH_TOKEN_COMMAND in the environment or .env, or install the "
            f"graph-explorer extra to sign in through Graph Explorer: "
            f"{GRAPH_EXPLORER_INSTALL_HINT}"
        )
        raise GraphNotConfiguredError(msg)
    msg = "Not signed in to Microsoft Graph, or the cached sign-in expired."
    raise GraphAuthError(msg)


def _format_graph_datetime(value: datetime) -> str:
    """Render a datetime as the UTC literal Graph's $filter expects."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    # Keep sub-second precision so an `until` bound is not truncated.
    return (
        value.astimezone(timezone.utc).isoformat(timespec="auto").replace("+00:00", "Z")
    )


def _parse_graph_datetime(value: dict | None) -> datetime | None:
    """Parse a Graph ``dateTimeTimeZone`` into an aware UTC datetime.

    Graph returns calendar times in UTC unless a ``Prefer: outlook.timezone``
    header asks otherwise; this client never sends one. Other IANA names are
    honored in case a mailbox setting overrides that.
    """
    if not value or not value.get("dateTime"):
        return None
    moment = datetime.fromisoformat(value["dateTime"])
    if moment.tzinfo is None:
        zone_name = value.get("timeZone") or "UTC"
        zone = timezone.utc if zone_name == "UTC" else ZoneInfo(zone_name)
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc)


def _to_graph_utc(value: datetime) -> dict[str, str]:
    """Render a datetime as the ``dateTimeTimeZone`` body Graph expects, in UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    naive = value.astimezone(timezone.utc).replace(tzinfo=None)
    return {"dateTime": naive.isoformat(), "timeZone": "UTC"}


def _time_of_day(value: str | None) -> str | None:
    """Trim Graph's ``08:00:00.0000000`` working-hours time to ``08:00:00``."""
    return value.split(".")[0] if value else None


def _to_event(event: dict) -> dict:
    """Flatten a Graph event into the dict ``list_events`` returns."""
    organizer = event.get("organizer", {}).get("emailAddress", {})
    return {
        "id": event["id"],
        "subject": event.get("subject") or None,
        "start": _parse_graph_datetime(event.get("start")),
        "end": _parse_graph_datetime(event.get("end")),
        "is_all_day": bool(event.get("isAllDay", False)),
        "location": (event.get("location") or {}).get("displayName") or None,
        "organizer_name": organizer.get("name") or None,
        "organizer_address": organizer.get("address") or None,
        "response": (event.get("responseStatus") or {}).get("response") or None,
        "show_as": event.get("showAs") or None,
        "type": event.get("type") or None,
        "web_link": event.get("webLink") or None,
    }


def _to_working_hours(hours: dict | None) -> dict | None:
    if not hours:
        return None
    return {
        "days": hours.get("daysOfWeek") or [],
        "start": _time_of_day(hours.get("startTime")),
        "end": _time_of_day(hours.get("endTime")),
        "time_zone": (hours.get("timeZone") or {}).get("name") or None,
    }


def _to_schedule(info: dict) -> dict:
    """Flatten a Graph ``scheduleInformation`` into a ``get_schedules`` record."""
    error = info.get("error") or {}
    return {
        "address": info.get("scheduleId"),
        "availability_view": info.get("availabilityView") or None,
        "busy": [
            {
                "status": item.get("status"),
                "start": _parse_graph_datetime(item.get("start")),
                "end": _parse_graph_datetime(item.get("end")),
            }
            for item in info.get("scheduleItems") or []
        ],
        "working_hours": _to_working_hours(info.get("workingHours")),
        "error": error.get("message") or None,
    }


def _to_summary(msg: dict) -> dict:
    """Flatten a Graph message into the dict ``list_messages`` returns."""
    sender = msg.get("from", {}).get("emailAddress", {})
    return {
        "id": msg["id"],
        "conversation_id": msg.get("conversationId"),
        "subject": msg.get("subject", ""),
        "sender_name": sender.get("name", ""),
        "sender_address": sender.get("address", ""),
        "date": _parse_date(msg.get("receivedDateTime", "")),
        "is_read": msg.get("isRead", True),
        "preview": msg.get("bodyPreview", ""),
    }


class GraphClient:
    """Read and manage Outlook email, and read calendars, via Microsoft Graph API."""

    def __init__(self, access_token: str | None = None) -> None:
        self._access_token = access_token
        self._token_cache: Path | None = None

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Send one Graph request with a bearer token.

        A 401 on a token cached from ``GRAPH_TOKEN_COMMAND`` or Graph
        Explorer means Graph revoked it before its ``exp``. The cached copy
        is dropped and the request retried once with a freshly fetched token.
        """
        headers = kwargs.pop("headers", {})

        def send(token: str) -> requests.Response:
            return requests.request(
                method,
                url,
                headers={**headers, "Authorization": f"Bearer {token}"},
                timeout=30,
                **kwargs,
            )

        token = self._access_token or get_token()
        self._token_cache = (
            None if self._access_token else _refreshable_cache_for(token)
        )
        resp = send(token)
        if resp.status_code != HTTPStatus.UNAUTHORIZED or self._token_cache is None:
            return resp

        logger.info("Graph rejected the cached token; fetching a new one")
        _discard_cached_token(self._token_cache)
        token = get_token()
        self._token_cache = _refreshable_cache_for(token)
        return send(token)

    def _handle_response(
        self, resp: requests.Response, *, grants: str = _MAIL_GRANTS
    ) -> dict:
        """Raise on HTTP errors, return parsed JSON.

        Args:
            resp: The Graph response.
            grants: The permission the call needs, named in 401 and 403
                messages.
        """
        explorer_cache = _graph_explorer_cache_path()
        if self._token_cache == explorer_cache and resp.status_code in {
            HTTPStatus.UNAUTHORIZED,
            HTTPStatus.FORBIDDEN,
        }:
            # A token issued before consent keeps its old scopes until it
            # expires, so drop it and let the next run fetch one.
            _discard_cached_token(explorer_cache)
            msg = (
                f"Graph refused the Graph Explorer token (HTTP {resp.status_code}). "
                f"Consent to {grants} under Modify permissions in Graph Explorer, "
                "then rerun the command."
            )
            raise GraphAuthError(msg)
        if resp.status_code == HTTPStatus.UNAUTHORIZED:
            msg = "Token expired or invalid. Sign in again."
            if _get_env("GRAPH_ACCESS_TOKEN"):
                msg = (
                    f"GRAPH_ACCESS_TOKEN was rejected. Confirm it grants {grants}, "
                    "or unset it to sign in instead."
                )
            elif _get_env("GRAPH_TOKEN_COMMAND"):
                msg = (
                    "Graph rejected the token from GRAPH_TOKEN_COMMAND, including a "
                    f"freshly fetched one. Confirm it grants {grants}."
                )
            raise GraphAuthError(msg)
        resp.raise_for_status()
        return resp.json()

    def list_messages(
        self,
        *,
        folder: str = "inbox",
        limit: int = 25,
        unread_only: bool = False,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[dict]:
        """List recent messages, newest first.

        Args:
            folder: Mail folder name or ID.
            limit: Maximum number of messages to return.
            unread_only: Only return unread messages.
            since: Only return messages received at or after this time.
                A naive datetime is treated as UTC.
            until: Only return messages received before this time.
                A naive datetime is treated as UTC.
        """
        url: str | None = f"{GRAPH_BASE}/mailFolders/{folder}/messages"
        params: dict[str, str | int] | None = {
            "$top": min(limit, _MAX_PAGE_SIZE),
            "$orderby": "receivedDateTime desc",
            "$select": _LIST_SELECT,
        }
        filters = []
        # Graph requires the $orderby property to lead the $filter.
        if since is not None:
            filters.append(f"receivedDateTime ge {_format_graph_datetime(since)}")
        if until is not None:
            filters.append(f"receivedDateTime lt {_format_graph_datetime(until)}")
        if unread_only:
            filters.append("isRead eq false")
        if filters:
            params["$filter"] = " and ".join(filters)

        messages: list[dict] = []
        while url and len(messages) < limit:
            resp = self._request("GET", url, params=params)
            data = self._handle_response(resp)
            messages.extend(_to_summary(msg) for msg in data.get("value", []))
            url = data.get("@odata.nextLink")
            params = None
        return messages[:limit]

    def count_unread(self, *, folder: str = "inbox") -> int:
        """Return the number of unread messages in a folder."""
        url = f"{GRAPH_BASE}/mailFolders/{folder}"
        params = {"$select": "unreadItemCount"}
        resp = self._request("GET", url, params=params)
        return int(self._handle_response(resp).get("unreadItemCount", 0))

    def get_message(self, message_id: str) -> dict:
        """Get a single message with full body content."""
        url = f"{GRAPH_BASE}/messages/{message_id}"
        params = {"$select": "id,subject,from,receivedDateTime,isRead,body"}
        resp = self._request("GET", url, params=params)
        data = self._handle_response(resp)

        return {
            "id": data["id"],
            "subject": data.get("subject", ""),
            "sender_name": data.get("from", {}).get("emailAddress", {}).get("name", ""),
            "sender_address": data.get("from", {})
            .get("emailAddress", {})
            .get("address", ""),
            "date": _parse_date(data.get("receivedDateTime", "")),
            "is_read": data.get("isRead", True),
            "body": data.get("body", {}).get("content", ""),
        }

    def mark_as_read(self, message_id: str) -> bool:
        """Mark a single message as read."""
        url = f"{GRAPH_BASE}/messages/{message_id}"
        resp = self._request(
            "PATCH",
            url,
            headers={"Content-Type": "application/json"},
            data=json.dumps({"isRead": True}),
        )
        self._handle_response(resp)
        return True

    def mark_all_as_read(self, *, folder: str = "inbox") -> int:
        """Mark all unread messages in a folder as read (paginates until empty)."""
        total_marked = 0
        while True:
            unread = self.list_messages(folder=folder, limit=100, unread_only=True)
            if not unread:
                return total_marked
            for msg in unread:
                self.mark_as_read(msg["id"])
            total_marked += len(unread)

    def delete_message(self, message_id: str) -> bool:
        """Delete a single message."""
        url = f"{GRAPH_BASE}/messages/{message_id}"
        resp = self._request("DELETE", url)
        if resp.status_code == HTTPStatus.NO_CONTENT:
            return True
        self._handle_response(resp)
        return True

    def list_events(
        self, *, since: datetime, until: datetime, limit: int = 50
    ) -> list[dict]:
        """List events on the signed-in user's calendar, earliest first.

        Recurring meetings are expanded into one event per occurrence.

        Args:
            since: Include events that end after this time. A naive datetime
                is treated as UTC.
            until: Include events that start before this time. A naive
                datetime is treated as UTC.
            limit: Maximum number of events to return.
        """
        url: str | None = f"{GRAPH_BASE}/calendarView"
        params: dict[str, str | int] | None = {
            "startDateTime": _format_graph_datetime(since),
            "endDateTime": _format_graph_datetime(until),
            "$top": min(limit, _EVENT_PAGE_SIZE),
            "$orderby": "start/dateTime",
            "$select": _EVENT_SELECT,
        }
        events: list[dict] = []
        while url and len(events) < limit:
            resp = self._request("GET", url, params=params)
            data = self._handle_response(resp, grants=_CALENDAR_GRANTS)
            events.extend(_to_event(event) for event in data.get("value", []))
            url = data.get("@odata.nextLink")
            params = None
        return events[:limit]

    def get_event(self, event_id: str) -> dict:
        """Get one event, flattened like a ``list_events`` record."""
        resp = self._request(
            "GET", f"{GRAPH_BASE}/events/{event_id}", params={"$select": _EVENT_SELECT}
        )
        return _to_event(self._handle_response(resp, grants=_CALENDAR_GRANTS))

    def decline_event(
        self,
        event_id: str,
        *,
        send_response: bool = False,
        comment: str | None = None,
    ) -> None:
        """Decline a meeting invitation.

        Declining a ``seriesMaster`` declines every occurrence; declining an
        ``occurrence`` or ``exception`` declines only that one.

        Args:
            event_id: The event, as returned by ``list_events``.
            send_response: Tell the organizer. Off by default, so the decline
                is silent.
            comment: Text sent with the response. Graph sends it only when
                ``send_response`` is true.
        """
        body: dict[str, Any] = {"sendResponse": send_response}
        if comment:
            body["comment"] = comment
        resp = self._request(
            "POST", f"{GRAPH_BASE}/events/{event_id}/decline", json=body
        )
        if resp.status_code == HTTPStatus.ACCEPTED:
            return
        self._handle_response(resp, grants=_CALENDAR_WRITE_GRANTS)

    def get_schedules(
        self,
        addresses: Sequence[str],
        *,
        since: datetime,
        until: datetime,
        interval: timedelta = timedelta(minutes=30),
    ) -> list[dict]:
        """Get free/busy information for people, groups, or rooms.

        Args:
            addresses: SMTP addresses, at most ``MAX_SCHEDULES``.
            since: Start of the window. A naive datetime is treated as UTC.
            until: End of the window, less than ``MAX_SCHEDULE_WINDOW`` after
                ``since``.
            interval: Slot length for ``availability_view``, between
                ``MIN_SCHEDULE_INTERVAL`` and ``MAX_SCHEDULE_INTERVAL``.

        Returns:
            One record per address, in Graph's order. A record whose ``error``
            is set carries no schedule.
        """
        body = {
            "schedules": list(addresses),
            "startTime": _to_graph_utc(since),
            "endTime": _to_graph_utc(until),
            "availabilityViewInterval": int(interval.total_seconds() // 60),
        }
        resp = self._request("POST", f"{GRAPH_BASE}/calendar/getSchedule", json=body)
        data = self._handle_response(resp, grants=_CALENDAR_GRANTS)
        return [_to_schedule(info) for info in data.get("value", [])]
