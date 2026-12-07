"""Microsoft Graph API client for Outlook email."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import shlex
import subprocess  # nosec B404  # runs GRAPH_TOKEN_COMMAND with list args, no shell
import time
from datetime import datetime, timezone
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path
from typing import Any

import msal
import requests
from decouple import strtobool
from ess_dirs import cache_dir, write_secure

GRAPH_BASE = "https://graph.microsoft.com/v1.0/me"
SCOPES = ["Mail.ReadWrite"]

_CACHE_TOOL = "ess-outlook"
_MSAL_CACHE_FILE = "graph_token_cache.json"
_COMMAND_CACHE_FILE = "graph_token_command.json"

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


def _get_app_if_configured() -> msal.PublicClientApplication | None:
    """Build the MSAL app, or return None when no app registration is set."""
    try:
        return _get_app()
    except GraphNotConfiguredError:
        return None


# === GRAPH_TOKEN_COMMAND ===


def _command_cache_path() -> Path:
    return cache_dir(_CACHE_TOOL) / _COMMAND_CACHE_FILE


def _cached_command_token() -> str | None:
    """Return the token the helper last produced, expired or not."""
    try:
        record = json.loads(_command_cache_path().read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.debug("GRAPH_TOKEN_COMMAND cache is unreadable; ignoring it")
        return None
    token = record.get("access_token") if isinstance(record, dict) else None
    return token if isinstance(token, str) and token else None


def _read_command_cache() -> str | None:
    """Return the helper's cached token while it is still unexpired."""
    token = _cached_command_token()
    if token is None or _is_token_expired(token):
        return None
    return token


def _clear_command_cache() -> None:
    _command_cache_path().unlink(missing_ok=True)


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

    logger.info("Getting a Graph token from GRAPH_TOKEN_COMMAND (%s)", argv[0])
    try:
        result = subprocess.run(  # nosec B603  # user-configured helper, list args, no shell
            argv,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_TOKEN_COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        msg = f"GRAPH_TOKEN_COMMAND: {argv[0]!r} was not found."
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

    record = {
        "access_token": token,
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }
    write_secure(str(_command_cache_path()), json.dumps(record))
    return token


def _get_command_token() -> str | None:
    """Return a helper token, cached or fresh; None if no helper is configured.

    Raises:
        GraphAuthError: The helper is configured but did not produce a token.
    """
    command = _get_env("GRAPH_TOKEN_COMMAND")
    if not command:
        return None
    return _read_command_cache() or _run_token_command(command)


def get_auth_state() -> AuthState:
    """Report whether a token is available without prompting.

    Checks an unexpired ``GRAPH_ACCESS_TOKEN``, then a silent MSAL refresh
    from the on-disk cache, then ``GRAPH_TOKEN_COMMAND`` (its cached token,
    else running it). Never opens a browser window or starts a device flow;
    a helper is expected to run without prompting.

    Raises:
        GraphAuthError: ``GRAPH_TOKEN_COMMAND`` ran and failed. Its ``hint``
            is the helper's own next step, which ``ess-outlook login`` may
            not be.
    """
    had_supplied_token = bool(_get_env("GRAPH_ACCESS_TOKEN"))
    if _get_supplied_token():
        return AuthState.OK
    app = _get_app_if_configured()
    if app is not None and _acquire_silent(app):
        return AuthState.OK
    if _get_command_token():
        return AuthState.OK
    if app is not None or had_supplied_token:
        return AuthState.SIGNED_OUT
    return AuthState.NOT_CONFIGURED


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
            "If Conditional Access blocks device code, set GRAPH_INTERACTIVE_AUTH=1 "
            "with an app registration that allows http://localhost, or set "
            "GRAPH_ACCESS_TOKEN from https://developer.microsoft.com/graph/graph-explorer."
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
    unexpired, otherwise a fresh one from running it. Signing in is a
    separate, explicit step: ``begin_device_login``/``complete_device_login``
    or ``login_with_browser``.

    Raises:
        GraphNotConfiguredError: No app registration, supplied token, or
            token command.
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

    if app is None:
        msg = (
            "Set CLIENT_ID and TENANT_ID, GRAPH_ACCESS_TOKEN, or "
            "GRAPH_TOKEN_COMMAND in the environment or .env"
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


def _handle_response(resp: requests.Response) -> dict:
    """Raise on HTTP errors, return parsed JSON."""
    if resp.status_code == HTTPStatus.UNAUTHORIZED:
        msg = "Token expired or invalid. Sign in again."
        if _get_env("GRAPH_ACCESS_TOKEN"):
            msg = (
                "GRAPH_ACCESS_TOKEN was rejected. Confirm it grants Mail.Read "
                "(Mail.ReadWrite to modify), or unset it to sign in instead."
            )
        elif _get_env("GRAPH_TOKEN_COMMAND"):
            msg = (
                "Graph rejected the token from GRAPH_TOKEN_COMMAND, including a "
                "freshly fetched one. Confirm it grants Mail.Read "
                "(Mail.ReadWrite to modify)."
            )
        raise GraphAuthError(msg)
    resp.raise_for_status()
    return resp.json()


class GraphClient:
    """Read and manage Outlook emails via Microsoft Graph API."""

    def __init__(self, access_token: str | None = None) -> None:
        self._access_token = access_token

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Send one Graph request with a bearer token.

        A 401 on a token that came from ``GRAPH_TOKEN_COMMAND`` means Graph
        revoked it before its ``exp``. The cached copy is dropped and the
        request retried once with a token fetched fresh from the helper.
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
        resp = send(token)
        is_helper_token = (
            self._access_token is None and token == _cached_command_token()
        )
        if resp.status_code != HTTPStatus.UNAUTHORIZED or not is_helper_token:
            return resp

        logger.info("Graph rejected the cached helper token; fetching a new one")
        _clear_command_cache()
        return send(get_token())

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
            data = _handle_response(resp)
            messages.extend(_to_summary(msg) for msg in data.get("value", []))
            url = data.get("@odata.nextLink")
            params = None
        return messages[:limit]

    def count_unread(self, *, folder: str = "inbox") -> int:
        """Return the number of unread messages in a folder."""
        url = f"{GRAPH_BASE}/mailFolders/{folder}"
        params = {"$select": "unreadItemCount"}
        resp = self._request("GET", url, params=params)
        return int(_handle_response(resp).get("unreadItemCount", 0))

    def get_message(self, message_id: str) -> dict:
        """Get a single message with full body content."""
        url = f"{GRAPH_BASE}/messages/{message_id}"
        params = {"$select": "id,subject,from,receivedDateTime,isRead,body"}
        resp = self._request("GET", url, params=params)
        data = _handle_response(resp)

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
        _handle_response(resp)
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
        _handle_response(resp)
        return True
