"""Click CLI for the unified messages inbox."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from typing import Any

import click
import requests
from activitystreams2 import Create
from ess_cli import (
    CliError,
    ExitCode,
    OutputMode,
    TimeBoundValue,
    configure_output,
    emit_plain,
    emit_record,
    exit_codes_epilog,
    output_mode,
    output_options,
    resolve_window,
    time_window_options,
)
from ess_outlook.graph import AuthState as OutlookAuthState
from ess_outlook.graph import GraphAuthError, GraphClient
from ess_outlook.graph import get_auth_state as get_outlook_auth_state
from ess_outlook.graph import get_sign_in_hint as get_outlook_sign_in_hint
from ess_sentiment import SentimentEngine, VaderEngine
from ess_webex.auth import AuthState as WebexAuthState
from ess_webex.auth import WebexOAuthError, get_access_token
from ess_webex.auth import get_auth_state as get_webex_auth_state
from ess_webex.client import WebexAuthError, WebexClient

from .aggregator import FetchOptions, MessageAggregator, merge
from .normalize import activity_to_dict

_DEFAULT_LIMIT = 25
_DEFAULT_WINDOW_LIMIT = 500
_PREVIEW_CHARS = 80
_OK = "ok"
_NOT_CONFIGURED = "not_configured"
_BACKEND_ERRORS = (
    GraphAuthError,
    WebexOAuthError,
    WebexAuthError,
    requests.RequestException,
)


@dataclass(frozen=True)
class _SourceStatus:
    """Outcome of opening or reading one source."""

    name: str
    state: str
    message: str
    hint: str | None = None
    exit_code: int = ExitCode.OK
    client: Any = None

    @property
    def is_ok(self) -> bool:
        return self.state == _OK


def _error_status(name: str, exc: Exception, hint: str) -> _SourceStatus:
    """Classify a backend exception for one source."""
    if isinstance(exc, GraphAuthError):
        hint = exc.hint or hint
    if isinstance(exc, GraphAuthError | WebexOAuthError | WebexAuthError):
        return _SourceStatus(name, "auth_required", str(exc), hint, ExitCode.AUTH)
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status == HTTPStatus.UNAUTHORIZED:
        return _SourceStatus(name, "auth_required", str(exc), hint, ExitCode.AUTH)
    is_transient = isinstance(exc, requests.ConnectionError | requests.Timeout) or (
        status is not None
        and (
            status == HTTPStatus.TOO_MANY_REQUESTS
            or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        )
    )
    if is_transient:
        return _SourceStatus(name, "transient", str(exc), None, ExitCode.TRANSIENT)
    return _SourceStatus(name, "error", str(exc), None, ExitCode.FAILURE)


def _open_outlook() -> _SourceStatus:
    hint = "ess-outlook login"
    try:
        state = get_outlook_auth_state()
    except _BACKEND_ERRORS as exc:
        return _error_status("outlook", exc, hint)
    if state is OutlookAuthState.OK:
        return _SourceStatus("outlook", _OK, "Signed in.", client=GraphClient())
    if state is OutlookAuthState.NOT_CONFIGURED:
        return _SourceStatus(
            "outlook",
            _NOT_CONFIGURED,
            "Set CLIENT_ID and TENANT_ID, GRAPH_ACCESS_TOKEN, or GRAPH_TOKEN_COMMAND.",
            None,
            ExitCode.AUTH,
        )
    return _SourceStatus(
        "outlook",
        str(state),
        "Not signed in, or the sign-in expired.",
        get_outlook_sign_in_hint() or hint,
        ExitCode.AUTH,
    )


def _open_webex() -> _SourceStatus:
    hint = "ess-webex login"
    try:
        state = get_webex_auth_state()
        if state is WebexAuthState.OK:
            client = WebexClient(access_token=get_access_token())
            return _SourceStatus("webex", _OK, "Signed in.", client=client)
    except _BACKEND_ERRORS as exc:
        return _error_status("webex", exc, hint)
    if state is WebexAuthState.NOT_CONFIGURED:
        return _SourceStatus(
            "webex",
            _NOT_CONFIGURED,
            "Set WEBEX_CLIENT_ID and WEBEX_CLIENT_SECRET, or WEBEX_ACCESS_TOKEN.",
            None,
            ExitCode.AUTH,
        )
    return _SourceStatus(
        "webex", str(state), "Not signed in, or the token expired.", hint, ExitCode.AUTH
    )


def _report(status: _SourceStatus, *, quiet: bool) -> None:
    """Write one per-source status line to stderr."""
    if quiet and (status.is_ok or status.state == _NOT_CONFIGURED):
        return
    line = f"{status.name}: {status.state}"
    if not status.is_ok:
        line += f" - {status.message}"
        if status.hint:
            line += f" Try: {status.hint}"
    click.echo(line, err=True)


def _fetch(
    status: _SourceStatus, fetch: Callable[[], list[Create]], hint: str
) -> tuple[list[Create], _SourceStatus | None]:
    """Run one source's fetch; return its activities and any failure."""
    try:
        return fetch(), None
    except _BACKEND_ERRORS as exc:
        return [], _error_status(status.name, exc, hint)


def _failure_exit_code(failures: list[_SourceStatus]) -> int:
    codes = {failure.exit_code for failure in failures}
    return codes.pop() if len(codes) == 1 else ExitCode.FAILURE


def _render(record: dict[str, Any], mode: OutputMode, index: int) -> None:
    if mode is OutputMode.JSON:
        emit_record(record)
        return

    obj = record["object"]
    actor = record["actor"]
    sender = actor.get("name") or actor.get("id", "")
    sentiment = record["sentiment"]["label"] if record["sentiment"] else ""
    content = " ".join((obj.get("content") or "").split())

    if mode is OutputMode.PLAIN:
        emit_plain(
            record["published"],
            record["source"],
            sender,
            obj.get("name"),
            sentiment,
            content,
        )
        return

    if index:
        click.echo()
    published = datetime.fromisoformat(record["published"].replace("Z", "+00:00"))
    when = published.astimezone().strftime("%Y-%m-%d %H:%M")
    header = f"[{record['source'][0].upper()}] {sender}  {when}"
    if obj.get("name"):
        header += f"  ({obj['name']})"
    if sentiment:
        header += f"  [{sentiment}]"
    if len(content) > _PREVIEW_CHARS:
        content = content[: _PREVIEW_CHARS - 3] + "..."
    click.echo(f"{header}\n     {content}")


def _classify(
    *, email_only: bool, webex_only: bool
) -> tuple[list[_SourceStatus], list[_SourceStatus]]:
    """Open each requested source; return every status and the failures.

    An unconfigured source is not a failure unless it was requested
    explicitly with --email-only or --webex-only.
    """
    opened = []
    if not webex_only:
        opened.append(_open_outlook())
    if not email_only:
        opened.append(_open_webex())
    explicit = email_only or webex_only
    failures = [
        status
        for status in opened
        if not status.is_ok and (status.state != _NOT_CONFIGURED or explicit)
    ]
    return opened, failures


def _emit_auth_status(
    ctx: click.Context,
    *,
    email_only: bool,
    webex_only: bool,
    fetch_flags: dict[str, object],
) -> None:
    """Print each source's sign-in state without fetching, then exit.

    Raises:
        click.UsageError: A fetch-only option was also given.
    """
    given = [flag for flag, value in fetch_flags.items() if value]
    if given:
        msg = f"--auth-status cannot be combined with {', '.join(given)}."
        raise click.UsageError(msg)
    opened, failures = _classify(email_only=email_only, webex_only=webex_only)
    mode = output_mode()
    for status in opened:
        record = {
            "source": status.name,
            "state": status.state,
            "message": status.message,
            "hint": status.hint,
        }
        if mode is OutputMode.JSON:
            emit_record(record)
        elif mode is OutputMode.PLAIN:
            emit_plain(*record.values())
        else:
            click.echo(f"{status.name}: {status.state} - {status.message}")
            if status.hint:
                click.echo(f"Try: {status.hint}", err=True)
    if not any(status.is_ok for status in opened):
        failures = failures or opened
    ctx.exit(_failure_exit_code(failures) if failures else ExitCode.OK)


def _open_sources(
    *, email_only: bool, webex_only: bool, quiet: bool
) -> tuple[list[_SourceStatus], list[_SourceStatus]]:
    """Open each requested source; return the usable ones and the failures.

    Raises:
        CliError: No requested source is usable.
    """
    opened, failures = _classify(email_only=email_only, webex_only=webex_only)
    for status in opened:
        _report(status, quiet=quiet)
    usable = [status for status in opened if status.is_ok]
    if not usable:
        exit_code = _failure_exit_code(failures or opened)
        raise CliError(
            "No message source is available: "
            + "; ".join(f"{status.name} {status.state}" for status in opened),
            code="auth_required" if exit_code == ExitCode.AUTH else "unavailable",
            hint=next((status.hint for status in opened if status.hint), None),
            exit_code=exit_code,
        )
    return usable, failures


def _fetch_all(
    usable: list[_SourceStatus], options: FetchOptions, *, quiet: bool
) -> tuple[list[Create], list[_SourceStatus]]:
    """Fetch from every usable source, keeping what succeeded."""
    clients = {status.name: status.client for status in usable}
    aggregator = MessageAggregator(
        outlook_client=clients.get("outlook"), webex_client=clients.get("webex")
    )
    fetchers = {
        "outlook": (lambda: aggregator.fetch_emails(options), "ess-outlook login"),
        "webex": (lambda: aggregator.fetch_webex(options), "ess-webex login"),
    }
    activities: list[Create] = []
    failures: list[_SourceStatus] = []
    for status in usable:
        fetch, hint = fetchers[status.name]
        fetched, failure = _fetch(status, fetch, hint)
        activities.extend(fetched)
        if failure:
            _report(failure, quiet=quiet)
            failures.append(failure)
    return activities, failures


def _emit_all(
    activities: list[Create], limit: int, engine: SentimentEngine | None, *, quiet: bool
) -> None:
    merged = merge(activities, limit)
    mode = output_mode()
    for index, activity in enumerate(merged):
        _render(activity_to_dict(activity, engine), mode, index)
    if not merged and mode is OutputMode.HUMAN:
        click.echo("No messages found.", err=True)
    elif len(merged) == limit and not quiet:
        click.echo(f"Showing the newest {limit}; pass --limit to see more.", err=True)


@click.command(epilog=exit_codes_epilog(ExitCode.AUTH, ExitCode.TRANSIENT))
@click.version_option(package_name="ess-messages")
@output_options
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    help=(
        f"Max messages. Default {_DEFAULT_LIMIT}, "
        f"or {_DEFAULT_WINDOW_LIMIT} with --since or --until."
    ),
)
@time_window_options
@click.option("--email-only", is_flag=True, help="Only email.")
@click.option("--webex-only", is_flag=True, help="Only Webex.")
@click.option(
    "--webex-rooms",
    help="Comma-separated Webex room IDs. Default: most recently active rooms.",
)
@click.option(
    "--webex-max-rooms",
    type=click.IntRange(min=1),
    default=25,
    show_default=True,
    help="Recently active Webex rooms to read when --webex-rooms is not given.",
)
@click.option(
    "--sentiment",
    is_flag=True,
    help="Score each message's sentiment (offline, deterministic).",
)
@click.option(
    "--quiet", "-q", is_flag=True, help="Only report sources that failed on stderr."
)
@click.option(
    "--auth-status",
    is_flag=True,
    help="Only report each source's sign-in state; fetch nothing.",
)
@click.pass_context
def cli(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    as_json: bool,
    plain: bool,
    limit: int | None,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
    email_only: bool,
    webex_only: bool,
    webex_rooms: str | None,
    webex_max_rooms: int,
    sentiment: bool,
    quiet: bool,
    auth_status: bool,
) -> None:
    """Show recent messages from email and Webex, newest first.

    Prints Activity Streams 2.0 Create activities, one JSON object per line
    when stdout is not a terminal. Each record has a "sentiment" key: a
    {label, compound} object with --sentiment, otherwise null.

    Reports each source's state on stderr. Commands never prompt for
    sign-in: a configured source that is signed out fails with exit 4 after
    the other source's messages are printed. Sign in with `ess-outlook login`
    or `ess-webex login`.

    --auth-status prints one {source, state, message, hint} record per source
    instead, reading the same configuration a fetch would, and exits 4 if a
    source needs sign-in.

    \b
    Examples:
      ess-messages --auth-status
      ess-messages --limit 10
      ess-messages --since 7d --sentiment
      ess-messages --since 2026-11-24 --until 2026-11-25 --webex-only
      ess-messages --since 7d --sentiment \\
        | jq -c 'select(.sentiment.label == "negative")'
    """
    configure_output(ctx, as_json=as_json, plain=plain)
    if email_only and webex_only:
        raise click.UsageError("--email-only and --webex-only cannot be combined.")
    if auth_status:
        _emit_auth_status(
            ctx,
            email_only=email_only,
            webex_only=webex_only,
            fetch_flags={
                "--limit": limit,
                "--since": since,
                "--until": until,
                "--webex-rooms": webex_rooms,
                "--sentiment": sentiment,
            },
        )
    start, end = resolve_window(since, until, verbose=verbose)
    options = FetchOptions(
        limit=limit or (_DEFAULT_WINDOW_LIMIT if start or end else _DEFAULT_LIMIT),
        since=start,
        until=end,
        webex_room_ids=[r.strip() for r in webex_rooms.split(",")]
        if webex_rooms
        else None,
        webex_max_rooms=webex_max_rooms,
    )

    usable, open_failures = _open_sources(
        email_only=email_only, webex_only=webex_only, quiet=quiet
    )
    activities, fetch_failures = _fetch_all(usable, options, quiet=quiet)
    engine: SentimentEngine | None = VaderEngine() if sentiment else None
    _emit_all(activities, options.limit, engine, quiet=quiet)

    failures = open_failures + fetch_failures
    if failures:
        raise CliError(
            "Some sources failed: "
            + "; ".join(f"{f.name} {f.state}" for f in failures),
            code="partial_failure",
            hint=next((f.hint for f in failures if f.hint), None),
            exit_code=_failure_exit_code(failures),
        )
