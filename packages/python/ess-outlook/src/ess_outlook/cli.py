"""Click CLI for Outlook email management and calendar reads."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import click
import requests
from ess_cli import (
    CliError,
    Duration,
    ExitCode,
    OutputMode,
    TimeBoundValue,
    configure_output,
    confirm_write,
    emit_plain,
    emit_record,
    error_for_http_status,
    exit_codes_epilog,
    output_mode,
    output_options,
    read_targets,
    resolve_window,
    time_window_options,
    utc_timestamp,
)

from ess_outlook.graph import (
    GRAPH_EXPLORER_INSTALL_HINT,
    MAX_SCHEDULE_INTERVAL,
    MAX_SCHEDULE_WINDOW,
    MAX_SCHEDULES,
    MIN_SCHEDULE_INTERVAL,
    AuthState,
    GraphAuthError,
    GraphClient,
    GraphNotConfiguredError,
    begin_device_login,
    complete_device_login,
    get_auth_state,
    get_sign_in_hint,
    is_app_registration_configured,
    is_browser_login_enabled,
    is_graph_explorer_available,
    login_with_browser,
    login_with_graph_explorer,
)

_SOURCE = "outlook"
_LOGIN_HINT = "ess-outlook login"
_STATUS_MESSAGES = {
    AuthState.OK: "Signed in to Microsoft Graph.",
    AuthState.SIGNED_OUT: "Not signed in, or the cached sign-in expired.",
    AuthState.NOT_CONFIGURED: (
        "Set CLIENT_ID and TENANT_ID, GRAPH_ACCESS_TOKEN, or GRAPH_TOKEN_COMMAND, "
        "or install the graph-explorer extra to sign in through Graph Explorer."
    ),
}
_STATUS_HINTS = {
    AuthState.OK: None,
    AuthState.SIGNED_OUT: _LOGIN_HINT,
    AuthState.NOT_CONFIGURED: None,
}
_SENDER_WIDTH = 28
_SUBJECT_WIDTH = 50
_DEFAULT_CALENDAR_SPAN = timedelta(days=7)


def _to_cli_error(exc: Exception) -> CliError:
    """Map a backend exception onto a documented error code and exit code."""
    if isinstance(exc, GraphNotConfiguredError):
        return CliError(str(exc), code="not_configured", exit_code=ExitCode.AUTH)
    if isinstance(exc, GraphAuthError):
        return CliError(
            str(exc),
            code="auth_required",
            hint=exc.hint or _LOGIN_HINT,
            exit_code=ExitCode.AUTH,
        )
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return error_for_http_status(
            exc.response.status_code,
            str(exc),
            auth_hint=_LOGIN_HINT,
            not_found_hint="ess-outlook list",
        )
    if isinstance(exc, requests.ConnectionError | requests.Timeout):
        return CliError(str(exc), code="transient", exit_code=ExitCode.TRANSIENT)
    return CliError(str(exc))


_BACKEND_ERRORS = (GraphAuthError, requests.RequestException)


def _call(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a backend call, converting its exceptions at the CLI boundary."""
    try:
        return func(*args, **kwargs)
    except _BACKEND_ERRORS as exc:
        raise _to_cli_error(exc) from exc


def _emit_result(record: dict[str, Any]) -> None:
    """Print a write command's result record in the current output mode."""
    mode = output_mode()
    if mode is OutputMode.JSON:
        emit_record(record)
    elif mode is OutputMode.PLAIN:
        emit_plain(*record.values())
    else:
        click.echo("  ".join(f"{key}={value}" for key, value in record.items()))


def _run_batch(
    ids: list[str], action: Callable[[str], dict], *, noun: str = "message"
) -> None:
    """Apply ``action`` to each ID, emitting results; fail after all if any failed."""
    failures: list[tuple[str, CliError]] = []
    for message_id in ids:
        try:
            _emit_result(action(message_id))
        except _BACKEND_ERRORS as exc:
            error = _to_cli_error(exc)
            failures.append((message_id, error))
            # JSON mode: stderr carries only the single final JSON error object.
            if output_mode() is not OutputMode.JSON:
                click.echo(f"{message_id}: {error.format_message()}", err=True)
    if failures:
        raise _batch_error(failures, f"{len(failures)} of {len(ids)} {noun}(s) failed")


def _batch_error(failures: list[tuple[str, CliError]], summary: str) -> CliError:
    """Combine per-ID errors; keep their code and exit code when they all agree."""
    codes = {error.exit_code for _, error in failures}
    details = "; ".join(f"{mid}: {error.format_message()}" for mid, error in failures)
    return CliError(
        f"{summary}: {details}",
        code=failures[0][1].code if len(codes) == 1 else "partial_failure",
        exit_code=codes.pop() if len(codes) == 1 else ExitCode.FAILURE,
    )


def _client(ctx: click.Context) -> GraphClient:
    return ctx.find_root().obj["client"]


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def _status_record(state: AuthState, *, hint: str | None) -> dict[str, str | None]:
    return {
        "source": _SOURCE,
        "state": str(state),
        "message": _STATUS_MESSAGES[state],
        "hint": hint or _STATUS_HINTS[state],
    }


def _emit_status(state: AuthState, *, hint: str | None = None) -> None:
    record = _status_record(state, hint=hint)
    mode = output_mode()
    if mode is OutputMode.JSON:
        emit_record(record)
    elif mode is OutputMode.PLAIN:
        emit_plain(record["source"], record["state"], record["message"])
    else:
        click.echo(f"{record['source']}: {record['state']} - {record['message']}")
        if record["hint"]:
            click.echo(f"Try: {record['hint']}", err=True)


@click.group(
    epilog=exit_codes_epilog(ExitCode.NOT_FOUND, ExitCode.AUTH, ExitCode.TRANSIENT)
)
@click.version_option(package_name="ess-outlook")
@output_options
@click.pass_context
def cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    """Read and manage Microsoft Outlook email, read calendars, and decline meetings.

    Prints JSON Lines when stdout is not a terminal. Commands never prompt
    for sign-in; run `ess-outlook login` first, and `ess-outlook auth-status`
    to check.

    \b
    Examples:
      ess-outlook login
      ess-outlook list --unread-only --since 7d
      ess-outlook list --limit 5 | jq -r .subject
      ess-outlook events list
      ess-outlook events decline AAMkAD... --dry-run
      ess-outlook schedules show alice@example.com bob@example.com
    """
    configure_output(ctx, as_json=as_json, plain=plain)
    ctx.obj["client"] = GraphClient()


# === Auth ===


def _code_box(flow: dict) -> str:
    """Frame the device code so it stands out in a scrolling terminal."""
    expires = datetime.fromtimestamp(flow["expires_at"]).strftime("%H:%M")
    code = flow["user_code"]
    rows = [
        "Microsoft sign-in",
        "",
        f"1. Open   {flow['verification_uri']}",
        f"2. Enter  {code}",
        "",
        f"The code expires at {expires}. Waiting for sign-in...",
    ]
    width = max(len(row) for row in rows) + 4
    lines = ["╭" + "─" * width + "╮"]
    for row in rows:
        padded = f"  {row}".ljust(width)
        if row.endswith(code) and row.startswith("2."):
            padded = padded.replace(code, click.style(code, bold=True, reverse=True))
        lines.append(f"│{padded}│")
    lines.append("╰" + "─" * width + "╯")
    return "\n".join(lines)


def _device_login(*, open_browser: bool) -> None:
    flow = _call(begin_device_login)
    click.echo(_code_box(flow), err=True)
    if open_browser:
        click.launch(flow["verification_uri"])
    _call(complete_device_login, flow)


def _use_graph_explorer(*, flag: bool, no_browser: bool) -> bool:
    """Pick Graph Explorer sign-in for login, rejecting impossible combinations."""
    if flag and no_browser:
        raise click.UsageError(
            "--graph-explorer signs in through a Chrome window, so it cannot be "
            "combined with --no-browser.\n  ess-outlook login --graph-explorer"
        )
    if flag and not is_graph_explorer_available():
        raise click.UsageError(
            "--graph-explorer needs the graph-explorer extra. Install it with:\n"
            f"  {GRAPH_EXPLORER_INSTALL_HINT}"
        )
    if flag:
        return True
    return (
        not no_browser
        and not is_app_registration_configured()
        and is_graph_explorer_available()
    )


@cli.command()
@click.option(
    "--no-browser", is_flag=True, help="Show the code without opening a browser."
)
@click.option(
    "--graph-explorer",
    is_flag=True,
    help="Sign in through Graph Explorer in Chrome instead of an app registration.",
)
def login(no_browser: bool, graph_explorer: bool) -> None:
    """Sign in to Microsoft Graph and cache the sign-in.

    Shows a device code in a framed block on stderr, then opens the
    verification page (unless --no-browser) and waits until you finish
    signing in. With GRAPH_INTERACTIVE_AUTH=1, signs in through the browser
    instead, falling back to the device code if that fails. On success,
    prints the same record as auth-status.

    With --graph-explorer, or by default when CLIENT_ID and TENANT_ID are
    unset and the graph-explorer extra is installed, opens Graph Explorer
    in Chrome instead and needs no app registration. Later commands read
    its token headlessly. The token carries only the scopes consented to
    under Modify permissions in Graph Explorer.

    \b
    Examples:
      ess-outlook login
      ess-outlook login --no-browser
      ess-outlook login --graph-explorer
      ess-outlook login | jq -r .state
    """
    if _use_graph_explorer(flag=graph_explorer, no_browser=no_browser):
        click.echo(
            "Opening Graph Explorer in Chrome; sign in there if asked...", err=True
        )
        _call(login_with_graph_explorer)
    elif is_browser_login_enabled() and not no_browser:
        click.echo("Opening browser for Microsoft sign-in...", err=True)
        try:
            login_with_browser()
        except GraphNotConfiguredError as exc:
            raise _to_cli_error(exc) from exc
        except GraphAuthError as exc:
            click.echo(f"{exc} Falling back to a device code.", err=True)
            _device_login(open_browser=True)
    else:
        _device_login(open_browser=not no_browser)
    _emit_status(AuthState.OK)


@cli.command("auth-status")
@click.pass_context
def auth_status(ctx: click.Context) -> None:
    """Check whether Graph calls can run without prompting.

    Never prompts or opens a browser. Prints one record with source, state
    (ok, signed_out, not_configured), message, and hint, and exits 4 unless
    the state is ok.

    \b
    Examples:
      ess-outlook auth-status
      ess-outlook auth-status | jq -r .state
      ess-outlook auth-status >/dev/null || ess-outlook login
    """
    state = _call(get_auth_state)
    hint = _call(get_sign_in_hint) if state is AuthState.SIGNED_OUT else None
    _emit_status(state, hint=hint)
    if state is not AuthState.OK:
        ctx.exit(ExitCode.AUTH)


# === Read ===


def _emit_message_row(msg: dict, mode: OutputMode) -> None:
    if mode is OutputMode.JSON:
        emit_record(msg)
        return
    sender = msg["sender_name"] or msg["sender_address"]
    if mode is OutputMode.PLAIN:
        emit_plain(
            msg["id"],
            msg["date"],
            "read" if msg["is_read"] else "unread",
            sender,
            msg["subject"],
        )
        return
    status = " " if msg["is_read"] else "*"
    date = msg["date"].strftime("%Y-%m-%d %H:%M")
    click.echo(
        f"{status} {date}  {_truncate(sender, _SENDER_WIDTH):<{_SENDER_WIDTH}}  "
        f"{_truncate(msg['subject'], _SUBJECT_WIDTH)}"
    )


@cli.command("list")
@click.option(
    "--limit",
    default=25,
    show_default=True,
    type=click.IntRange(min=1),
    help="Max messages.",
)
@click.option("--unread-only", is_flag=True, help="Only unread messages.")
@click.option("--folder", default="inbox", show_default=True, help="Mail folder name.")
@time_window_options
@click.pass_context
def list_messages(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    limit: int,
    unread_only: bool,
    folder: str,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
) -> None:
    """List messages, newest first.

    Each JSON record has id, conversation_id, subject, sender_name,
    sender_address, date (ISO 8601 UTC), is_read, and preview.

    \b
    Examples:
      ess-outlook list --unread-only
      ess-outlook list --since 7d --limit 200 | jq -c 'select(.is_read == false)'
      ess-outlook list --since 2026-11-24 --until 2026-11-25 | jq -r .subject
      ess-outlook list --unread-only | ess-outlook mark-read - --dry-run
    """
    start, end = resolve_window(since, until, verbose=verbose)
    messages = _call(
        _client(ctx).list_messages,
        folder=folder,
        limit=limit,
        unread_only=unread_only,
        since=start,
        until=end,
    )
    mode = output_mode()
    for msg in messages:
        _emit_message_row(msg, mode)
    if not messages and mode is OutputMode.HUMAN:
        click.echo("No messages found.", err=True)
    elif len(messages) == limit:
        click.echo(f"Showing the first {limit}; pass --limit to see more.", err=True)


@cli.command()
@click.argument("message_ids", nargs=-1, required=True)
@click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
@click.pass_context
def show(ctx: click.Context, message_ids: tuple[str, ...], field: str) -> None:
    """Show messages, with full bodies, by ID (or IDs on stdin with -).

    \b
    Examples:
      ess-outlook show AAMkAD...
      ess-outlook list --limit 3 | ess-outlook show -
      ess-outlook show AAMkAD... | jq -r .body
    """
    client = _client(ctx)
    mode = output_mode()
    for index, message_id in enumerate(read_targets(message_ids, field)):
        msg = _call(client.get_message, message_id)
        if mode is OutputMode.JSON:
            emit_record(msg)
            continue
        if mode is OutputMode.PLAIN:
            emit_plain(
                msg["id"],
                msg["date"],
                msg["sender_address"],
                msg["subject"],
                msg["body"],
            )
            continue
        if index:
            click.echo()
        click.echo(f"From:    {msg['sender_name']} <{msg['sender_address']}>")
        click.echo(f"Date:    {msg['date']}")
        click.echo(f"Subject: {msg['subject']}")
        click.echo(f"Status:  {'Read' if msg['is_read'] else 'Unread'}")
        click.echo("-" * 60)
        click.echo(msg.get("body", ""))


# === Write ===

_dry_run_option = click.option(
    "--dry-run", is_flag=True, help="Show what would change without changing it."
)
_yes_option = click.option(
    "--yes", "-y", is_flag=True, help="Skip the confirmation prompt."
)


@cli.command("mark-read")
@click.argument("message_ids", nargs=-1)
@click.option(
    "--all", "mark_all", is_flag=True, help="Mark every unread message in --folder."
)
@click.option(
    "--folder", default="inbox", show_default=True, help="Mail folder for --all."
)
@click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
@_dry_run_option
@_yes_option
@click.pass_context
def mark_read(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    message_ids: tuple[str, ...],
    mark_all: bool,
    folder: str,
    field: str,
    dry_run: bool,
    yes: bool,
) -> None:
    """Mark messages as read, by ID (or IDs on stdin with -), or --all in a folder.

    Prints one record per message (id, is_read, dry_run), or for --all one
    record with folder, count, and dry_run.

    \b
    Examples:
      ess-outlook mark-read AAMkAD... --yes
      ess-outlook list --unread-only --since 30d | ess-outlook mark-read - --dry-run
      ess-outlook mark-read --all --folder inbox --yes
    """
    if bool(message_ids) == mark_all:
        raise click.UsageError(
            "Pass MESSAGE_IDS (or - for stdin) or --all, not both.\n"
            "  ess-outlook mark-read <id> --yes\n"
            "  ess-outlook mark-read --all --yes"
        )
    client = _client(ctx)

    if mark_all:
        count = _call(client.count_unread, folder=folder)
        confirm_write(
            f"Mark {count} unread message(s) in {folder} as read?",
            yes=yes,
            dry_run=dry_run,
        )
        if not dry_run:
            count = _call(client.mark_all_as_read, folder=folder)
        _emit_result({"folder": folder, "count": count, "dry_run": dry_run})
        return

    ids = list(read_targets(message_ids, field))
    confirm_write(f"Mark {len(ids)} message(s) as read?", yes=yes, dry_run=dry_run)

    def _mark(message_id: str) -> dict:
        if dry_run:
            client.get_message(message_id)
        else:
            client.mark_as_read(message_id)
        return {"id": message_id, "is_read": True, "dry_run": dry_run}

    _run_batch(ids, _mark)


@cli.command()
@click.argument("message_ids", nargs=-1, required=True)
@click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
@_dry_run_option
@_yes_option
@click.pass_context
def delete(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    message_ids: tuple[str, ...],
    field: str,
    dry_run: bool,
    yes: bool,
) -> None:
    """Delete messages by ID (or IDs on stdin with -).

    Prints one record per message: id, subject, deleted, dry_run.

    \b
    Examples:
      ess-outlook delete AAMkAD... --dry-run
      ess-outlook delete AAMkAD... --yes
      ess-outlook list --since 2026-01-01 \\
        | jq -c 'select(.sender_address == "noreply@example.com")' \\
        | ess-outlook delete - --yes
    """
    client = _client(ctx)
    ids = list(read_targets(message_ids, field))
    confirm_write(
        f"Delete {len(ids)} message(s)? This cannot be undone.",
        yes=yes,
        dry_run=dry_run,
    )

    def _delete(message_id: str) -> dict:
        subject = client.get_message(message_id)["subject"]
        if not dry_run:
            client.delete_message(message_id)
        return {
            "id": message_id,
            "subject": subject,
            "deleted": not dry_run,
            "dry_run": dry_run,
        }

    _run_batch(ids, _delete)


# === Calendar ===


def _calendar_window(
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    *,
    verbose: bool,
) -> tuple[datetime, datetime]:
    """Resolve --since/--until for a calendar read, filling in the default window."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start, end = resolve_window(since, until, now=now)
    if start is None:
        if end is not None and end <= now:
            raise click.UsageError(
                "--since defaults to now, so --until must be later than now. "
                "Pass --since for a past window."
            )
        start = now
    if end is None:
        end = start + _DEFAULT_CALENDAR_SPAN
    if verbose:
        click.echo(
            f"Window: since {utc_timestamp(start)}, until {utc_timestamp(end)}",
            err=True,
        )
    return start, end


def _local_span(start: datetime | None, end: datetime | None) -> str:
    """Render a start/end pair as ``YYYY-MM-DD HH:MM-HH:MM`` in local time."""
    if start is None:
        return "?"
    local_start = start.astimezone()
    text = local_start.strftime("%Y-%m-%d %H:%M")
    if end is None:
        return text
    local_end = end.astimezone()
    end_format = "%H:%M" if local_end.date() == local_start.date() else "%Y-%m-%d %H:%M"
    return f"{text}-{local_end.strftime(end_format)}"


def _all_day_span(start: datetime, end: datetime | None) -> str:
    """Render an all-day event as its calendar dates.

    Graph sends all-day events as midnight UTC with an exclusive end, so the
    dates are read in UTC; converting to local time would shift them a day
    early west of UTC.
    """
    last_day = (end - timedelta(days=1)).date() if end else start.date()
    if last_day <= start.date():
        return f"{start:%Y-%m-%d} all day"
    return f"{start:%Y-%m-%d} to {last_day:%Y-%m-%d} all day"


@cli.group()
def events() -> None:
    """Read and decline events on your own calendar.

    \b
    Examples:
      ess-outlook events list
      ess-outlook events list --until 2026-12-24 | jq -r .subject
      ess-outlook events decline AAMkAD... --yes
    """


def _emit_event_row(event: dict, mode: OutputMode) -> None:
    if mode is OutputMode.JSON:
        emit_record(event)
        return
    if mode is OutputMode.PLAIN:
        emit_plain(
            event["id"],
            event["start"],
            event["end"],
            event["show_as"],
            event["organizer_address"],
            event["subject"],
        )
        return
    when = (
        _all_day_span(event["start"], event["end"])
        if event["is_all_day"] and event["start"]
        else _local_span(event["start"], event["end"])
    )
    subject = _truncate(event["subject"] or "(no subject)", _SUBJECT_WIDTH)
    organizer = event["organizer_name"] or event["organizer_address"]
    suffix = f"  ({organizer})" if organizer else ""
    click.echo(f"{when}  {subject}{suffix}")


@events.command("list")
@click.option(
    "--limit",
    default=50,
    show_default=True,
    type=click.IntRange(min=1),
    help="Max events.",
)
@time_window_options
@click.pass_context
def list_events(
    ctx: click.Context,
    limit: int,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
) -> None:
    """List events on your calendar that overlap the window, earliest first.

    Recurring meetings appear once per occurrence. Each JSON record has id,
    subject, start, end (ISO 8601 UTC), is_all_day, location, organizer_name,
    organizer_address, response, show_as, and web_link.

    --since defaults to now and --until to 7 days after --since. A duration
    in either flag counts back from now (--since 7d is the past week); pass
    a date or timestamp for a future bound (--until 2026-12-24).

    \b
    Examples:
      ess-outlook events list
      ess-outlook events list --since 2026-12-21 --until 2026-12-24
      ess-outlook events list --since 7d --until 2026-12-16
      ess-outlook events list | jq -c 'select(.show_as == "busy")'
    """
    start, end = _calendar_window(since, until, verbose=verbose)
    found = _call(_client(ctx).list_events, since=start, until=end, limit=limit)
    mode = output_mode()
    for event in found:
        _emit_event_row(event, mode)
    if not found and mode is OutputMode.HUMAN:
        click.echo("No events found.", err=True)
    elif len(found) == limit:
        click.echo(f"Showing the first {limit}; pass --limit to see more.", err=True)


def _fetch_events(client: GraphClient, ids: list[str]) -> dict[str, dict]:
    """Read every event before any is declined, so a bad ID changes nothing."""
    found: dict[str, dict] = {}
    failures: list[tuple[str, CliError]] = []
    for event_id in ids:
        try:
            found[event_id] = client.get_event(event_id)
        except _BACKEND_ERRORS as exc:
            failures.append((event_id, _to_cli_error(exc)))
    if failures:
        raise _batch_error(
            failures,
            f"{len(failures)} of {len(ids)} event(s) could not be read; "
            "nothing was declined",
        )
    return found


def _decline_prompt(found: dict[str, dict], *, send_response: bool) -> str:
    series = sum(event["type"] == "seriesMaster" for event in found.values())
    scope = f", including {series} whole series (every occurrence)" if series else ""
    notice = "The organizer will {}be notified.".format("" if send_response else "not ")
    return f"Decline {len(found)} event(s){scope}? {notice}"


@events.command("decline")
@click.argument("event_ids", nargs=-1, required=True)
@click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
@click.option(
    "--send-response",
    is_flag=True,
    help="Tell the organizer. Off by default, so the decline is silent.",
)
@click.option("--comment", help="Message for the organizer; needs --send-response.")
@_dry_run_option
@_yes_option
@click.pass_context
def decline_events(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    event_ids: tuple[str, ...],
    field: str,
    send_response: bool,
    comment: str | None,
    dry_run: bool,
    yes: bool,
) -> None:
    """Decline meetings by ID (or IDs on stdin with -), silently by default.

    The organizer is not told unless --send-response is passed. Declining
    one occurrence leaves the rest of its series alone, and IDs from
    `events list` are never a whole series. Every event is read before any
    is declined, so a bad ID declines nothing. Prints one record per event:
    id, subject, start, organizer_address, type, declined, send_response,
    dry_run.

    \b
    Examples:
      ess-outlook events decline AAMkAD... --dry-run
      ess-outlook events list --since 2026-12-21 --until 2027-01-02 \\
        | jq -c 'select(.organizer_address == "ada@example.com")' \\
        | ess-outlook events decline - --yes
      ess-outlook events decline AAMkAD... --send-response \\
        --comment "Out until January 4" --yes
    """
    if comment and not send_response:
        raise click.UsageError(
            "--comment is sent only with --send-response.\n"
            '  ess-outlook events decline <id> --send-response --comment "..." --yes'
        )
    targets = list(dict.fromkeys(read_targets(event_ids, field)))
    if not targets:
        raise click.UsageError(
            "No event IDs given.\n"
            "  ess-outlook events list | ess-outlook events decline - --dry-run"
        )
    client = _client(ctx)
    found = _fetch_events(client, targets)
    confirm_write(
        _decline_prompt(found, send_response=send_response), yes=yes, dry_run=dry_run
    )

    def _decline(event_id: str) -> dict:
        event = found[event_id]
        if not dry_run:
            client.decline_event(event_id, send_response=send_response, comment=comment)
        return {
            "id": event_id,
            "subject": event["subject"],
            "start": event["start"],
            "organizer_address": event["organizer_address"],
            "type": event["type"],
            "declined": not dry_run,
            "send_response": send_response,
            "dry_run": dry_run,
        }

    _run_batch(targets, _decline, noun="event")


@cli.group()
def schedules() -> None:
    """Read free/busy schedules for people, groups, and rooms.

    \b
    Examples:
      ess-outlook schedules show alice@example.com
      ess-outlook schedules show alice@example.com | jq '.busy'
    """


def _working_hours_text(hours: dict | None) -> str:
    if not hours or not hours["start"] or not hours["end"]:
        return ""
    zone = f" {hours['time_zone']}" if hours["time_zone"] else ""
    return f"  (working hours {hours['start'][:5]}-{hours['end'][:5]}{zone})"


def _emit_schedule(schedule: dict, mode: OutputMode, *, first: bool) -> None:
    if mode is OutputMode.JSON:
        emit_record(schedule)
        return
    if mode is OutputMode.PLAIN:
        for item in schedule["busy"]:
            emit_plain(schedule["address"], item["status"], item["start"], item["end"])
        return
    if not first:
        click.echo()
    click.echo(f"{schedule['address']}{_working_hours_text(schedule['working_hours'])}")
    if not schedule["busy"]:
        click.echo("  free for the whole window")
    for item in schedule["busy"]:
        click.echo(f"  {_local_span(item['start'], item['end'])}  {item['status']}")


def _check_schedule_request(
    addresses: list[str], start: datetime, end: datetime, interval: timedelta
) -> None:
    """Reject requests Graph's getSchedule would refuse, before sending one."""
    if not addresses:
        raise click.UsageError(
            "No addresses given.\n  ess-outlook schedules show alice@example.com"
        )
    if len(addresses) > MAX_SCHEDULES:
        raise click.UsageError(
            f"{len(addresses)} addresses given; Graph accepts at most {MAX_SCHEDULES} "
            "per request. Split them into batches."
        )
    if end - start >= MAX_SCHEDULE_WINDOW:
        raise click.UsageError(
            f"The window must be shorter than {MAX_SCHEDULE_WINDOW.days} days."
        )
    if (
        interval % timedelta(minutes=1)
        or not MIN_SCHEDULE_INTERVAL <= interval <= MAX_SCHEDULE_INTERVAL
    ):
        raise click.UsageError(
            "--interval must be whole minutes from "
            f"{int(MIN_SCHEDULE_INTERVAL.total_seconds() // 60)}m to "
            f"{int(MAX_SCHEDULE_INTERVAL.total_seconds() // 60)}m (5m, 30m, 1h, 24h)."
        )


@schedules.command("show")
@click.argument("addresses", nargs=-1, required=True)
@click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
@click.option(
    "--interval",
    type=Duration(),
    default="30m",
    show_default=True,
    help="Slot length for availability_view: 5m to 24h.",
)
@time_window_options
@click.pass_context
def show_schedules(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    addresses: tuple[str, ...],
    field: str,
    interval: timedelta,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
) -> None:
    """Show free/busy for up to 20 addresses (or addresses on stdin with -).

    Each JSON record has address, availability_view (one digit per
    --interval slot: 0 free, 1 tentative, 2 busy, 3 out of office, 4
    working elsewhere), busy (a list of status, start, end), working_hours,
    and error. --plain prints one line per busy block: address, status,
    start, end. Exits 1 after printing the rest if any address has no
    schedule.

    --since defaults to now and --until to 7 days after --since. A duration
    in either flag counts back from now; pass a date or timestamp for a
    future bound (--until 2026-12-24). The window must be under 62 days.

    \b
    Examples:
      ess-outlook schedules show alice@example.com bob@example.com
      ess-outlook schedules show alice@example.com --until 2026-12-18 --interval 1h
      ess-outlook events list | jq -r '.organizer_address // empty' | sort -u \\
        | ess-outlook schedules show -
    """
    start, end = _calendar_window(since, until, verbose=verbose)
    targets = list(dict.fromkeys(read_targets(addresses, field)))
    _check_schedule_request(targets, start, end, interval)

    found = _call(
        _client(ctx).get_schedules, targets, since=start, until=end, interval=interval
    )
    mode = output_mode()
    failures = [schedule for schedule in found if schedule["error"]]
    shown = 0
    for schedule in found:
        if schedule["error"]:
            if mode is not OutputMode.JSON:
                click.echo(f"{schedule['address']}: {schedule['error']}", err=True)
            continue
        _emit_schedule(schedule, mode, first=not shown)
        shown += 1
    if failures:
        details = "; ".join(f"{s['address']}: {s['error']}" for s in failures)
        raise CliError(
            f"{len(failures)} of {len(found)} schedule(s) unavailable: {details}",
            code="schedule_unavailable",
        )
