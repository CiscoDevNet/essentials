"""Click CLI for Webex."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import click
import requests
from ess_cli import (
    CliError,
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
)

from ess_webex.auth import (
    AuthState,
    WebexOAuthError,
    get_access_token,
    get_auth_state,
    login,
)
from ess_webex.client import WebexAuthError, WebexClient

_SOURCE = "webex"
_LOGIN_HINT = "ess-webex login"
_STATUS_MESSAGES = {
    AuthState.OK: "Signed in to Webex.",
    AuthState.SIGNED_OUT: "Not signed in, or the token expired or was rejected.",
    AuthState.NOT_CONFIGURED: (
        "Set WEBEX_CLIENT_ID and WEBEX_CLIENT_SECRET, or WEBEX_ACCESS_TOKEN."
    ),
}
_STATUS_HINTS = {
    AuthState.OK: None,
    AuthState.SIGNED_OUT: _LOGIN_HINT,
    AuthState.NOT_CONFIGURED: None,
}
_BACKEND_ERRORS = (WebexOAuthError, WebexAuthError, requests.RequestException)


def _to_cli_error(exc: Exception) -> CliError:
    """Map a backend exception onto a documented error code and exit code."""
    if isinstance(exc, WebexOAuthError | WebexAuthError):
        return CliError(
            str(exc), code="auth_required", hint=_LOGIN_HINT, exit_code=ExitCode.AUTH
        )
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return error_for_http_status(
            exc.response.status_code, str(exc), auth_hint=_LOGIN_HINT
        )
    if isinstance(exc, requests.ConnectionError | requests.Timeout):
        return CliError(str(exc), code="transient", exit_code=ExitCode.TRANSIENT)
    return CliError(str(exc))


def _call(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a backend call, converting its exceptions at the CLI boundary."""
    try:
        return func(*args, **kwargs)
    except _BACKEND_ERRORS as exc:
        raise _to_cli_error(exc) from exc


def _get_client(ctx: click.Context) -> WebexClient:
    """Lazily create and cache the WebexClient on the root context."""
    obj = ctx.find_root().obj
    if "client" not in obj:
        obj["client"] = _call(lambda: WebexClient(access_token=get_access_token()))
    return obj["client"]


def _emit_rows(
    rows: Iterable[dict], columns: list[tuple[str, str, int]], empty: str
) -> None:
    """Print records as JSON Lines, tab-separated fields, or a table.

    *columns* is a list of (dict_key, header_label, width) tuples, used for
    the plain and human formats.
    """
    rows = list(rows)
    mode = output_mode()
    if mode is OutputMode.JSON:
        for row in rows:
            emit_record(row)
        return
    if mode is OutputMode.PLAIN:
        for row in rows:
            emit_plain(*(row.get(key) for key, _, _ in columns))
        return
    if not rows:
        click.echo(empty, err=True)
        return
    header = "".join(f"{label:<{width}}" for _, label, width in columns)
    click.echo(header)
    click.echo("-" * len(header))
    for row in rows:
        parts = []
        for key, _, width in columns:
            val = " ".join(str(row.get(key) or "").split())
            if len(val) > width - 2:
                val = val[: width - 5] + "..."
            parts.append(f"{val:<{width}}")
        click.echo("".join(parts))


def _emit_details(records: Iterable[dict]) -> None:
    """Print full records: JSON Lines, tab-separated values, or key/value blocks."""
    mode = output_mode()
    for index, data in enumerate(records):
        if mode is OutputMode.JSON:
            emit_record(data)
        elif mode is OutputMode.PLAIN:
            emit_plain(*data.values())
        else:
            if index:
                click.echo()
            width = max(len(key) for key in data) + 2
            for key, val in data.items():
                click.echo(f"{key:<{width}} {val}")


def _show_each(
    ctx: click.Context,
    ids: tuple[str, ...],
    field: str,
    fetch: Callable[[WebexClient, str], dict],
) -> None:
    client = _get_client(ctx)
    _emit_details(_call(fetch, client, target) for target in read_targets(ids, field))


_limit_option = click.option(
    "--limit",
    default=25,
    show_default=True,
    type=click.IntRange(min=1),
    help="Max results.",
)
_field_option = click.option(
    "--field",
    default="id",
    show_default=True,
    help="Key to read from JSON stdin records.",
)
_dry_run_option = click.option(
    "--dry-run", is_flag=True, help="Show what would be sent without sending it."
)
_yes_option = click.option(
    "--yes", "-y", is_flag=True, help="Skip the confirmation prompt."
)


# === Root ===


@click.group(
    epilog=exit_codes_epilog(ExitCode.NOT_FOUND, ExitCode.AUTH, ExitCode.TRANSIENT)
)
@click.version_option(package_name="ess-webex")
@output_options
@click.pass_context
def cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    """Interact with Webex rooms, messages, teams, and meetings.

    Prints JSON Lines when stdout is not a terminal. Commands never prompt
    for sign-in; run `ess-webex login` first, and `ess-webex auth-status`
    to check.

    \b
    Examples:
      ess-webex login
      ess-webex rooms list --limit 10
      ess-webex rooms list | jq -r .title
    """
    configure_output(ctx, as_json=as_json, plain=plain)


# === Auth ===


def _emit_status(state: AuthState) -> None:
    record = {
        "source": _SOURCE,
        "state": str(state),
        "message": _STATUS_MESSAGES[state],
        "hint": _STATUS_HINTS[state],
    }
    mode = output_mode()
    if mode is OutputMode.JSON:
        emit_record(record)
    elif mode is OutputMode.PLAIN:
        emit_plain(record["source"], record["state"], record["message"])
    else:
        click.echo(f"{record['source']}: {record['state']} - {record['message']}")
        if record["hint"]:
            click.echo(f"Try: {record['hint']}", err=True)


@cli.command("login")
def login_cmd() -> None:
    """Sign in to Webex through the browser (OAuth) and cache the token.

    Needs WEBEX_CLIENT_ID and WEBEX_CLIENT_SECRET. Waits up to five minutes
    for the browser to redirect back. On success, prints the same record as
    auth-status.

    \b
    Examples:
      ess-webex login
      ess-webex login | jq -r .state
    """
    click.echo("Opening browser for Webex authorization...", err=True)
    _call(login)
    _emit_status(AuthState.OK)


@cli.command("auth-status")
@click.pass_context
def auth_status(ctx: click.Context) -> None:
    """Check whether Webex calls can run without prompting.

    Never opens a browser. Refreshes a cached OAuth token if needed, then
    confirms Webex accepts it. Prints one record with source, state (ok,
    signed_out, not_configured), message, and hint, and exits 4 unless the
    state is ok.

    \b
    Examples:
      ess-webex auth-status
      ess-webex auth-status | jq -r .state
      ess-webex auth-status >/dev/null || ess-webex login
    """
    state = _call(get_auth_state)
    _emit_status(state)
    if state is not AuthState.OK:
        ctx.exit(ExitCode.AUTH)


# === Rooms ===


@cli.group("rooms")
def rooms() -> None:
    """List and show Webex rooms (spaces and direct conversations)."""


@rooms.command("list")
@_limit_option
@click.option(
    "--type", "type_", type=click.Choice(["group", "direct"]), help="Room type."
)
@click.option("--team", "team_id", help="Filter by team ID.")
@click.option(
    "--sort-by",
    type=click.Choice(["lastactivity", "created"]),
    default="lastactivity",
    show_default=True,
)
@click.pass_context
def rooms_list(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    limit: int,
    type_: str | None,
    team_id: str | None,
    sort_by: str,
) -> None:
    """List rooms you belong to, most recently active first.

    \b
    Examples:
      ess-webex rooms list --limit 10
      ess-webex rooms list --type direct | jq -r .title
      ess-webex rooms list --limit 3 | ess-webex rooms show -
    """
    client = _get_client(ctx)
    data = _call(
        client.list_rooms,
        max_results=limit,
        type_=type_,
        team_id=team_id,
        sort_by=sort_by,
    )
    _emit_rows(
        data,
        [
            ("title", "Title", 40),
            ("type", "Type", 10),
            ("last_activity", "Last Activity", 28),
            ("id", "ID", 50),
        ],
        "No rooms found.",
    )


@rooms.command("show")
@click.argument("room_ids", nargs=-1, required=True)
@_field_option
@click.pass_context
def rooms_show(ctx: click.Context, room_ids: tuple[str, ...], field: str) -> None:
    """Show rooms by ID (or IDs on stdin with -).

    \b
    Examples:
      ess-webex rooms show <room-id>
      ess-webex rooms list --type group | ess-webex rooms show -
    """
    _show_each(ctx, room_ids, field, lambda client, room_id: client.get_room(room_id))


# === Teams ===


@cli.group("teams")
def teams() -> None:
    """List and show Webex teams."""


@teams.command("list")
@_limit_option
@click.pass_context
def teams_list(ctx: click.Context, limit: int) -> None:
    """List teams you belong to.

    \b
    Examples:
      ess-webex teams list
      ess-webex teams list | jq -r .name
    """
    client = _get_client(ctx)
    data = _call(client.list_teams, max_results=limit)
    _emit_rows(
        data,
        [("name", "Name", 40), ("created", "Created", 28), ("id", "ID", 50)],
        "No teams found.",
    )


@teams.command("show")
@click.argument("team_ids", nargs=-1, required=True)
@_field_option
@click.pass_context
def teams_show(ctx: click.Context, team_ids: tuple[str, ...], field: str) -> None:
    """Show teams by ID (or IDs on stdin with -).

    \b
    Examples:
      ess-webex teams show <team-id>
      ess-webex teams list | ess-webex teams show -
    """
    _show_each(ctx, team_ids, field, lambda client, team_id: client.get_team(team_id))


# === Messages ===


@cli.group("messages")
def messages() -> None:
    """List, show, and send Webex messages."""


@messages.command("list")
@click.argument("room_id")
@_limit_option
@time_window_options
@click.pass_context
def messages_list(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    room_id: str,
    limit: int,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
) -> None:
    """List recent messages in a room, newest first.

    Each JSON record has id, room_id, parent_id, person_id, person_email,
    text, markdown, and created (ISO 8601 UTC).

    \b
    Examples:
      ess-webex messages list <room-id>
      ess-webex messages list <room-id> --since 7d --limit 200
      ess-webex messages list <room-id> | jq -r .text
    """
    start, end = resolve_window(since, until, verbose=verbose)
    client = _get_client(ctx)
    data = _call(
        client.list_messages, room_id, max_results=limit, since=start, until=end
    )
    _emit_rows(
        data,
        [("person_email", "From", 30), ("created", "Date", 28), ("text", "Text", 60)],
        "No messages found.",
    )


@messages.command("show")
@click.argument("message_ids", nargs=-1, required=True)
@_field_option
@click.pass_context
def messages_show(ctx: click.Context, message_ids: tuple[str, ...], field: str) -> None:
    """Show messages by ID (or IDs on stdin with -).

    \b
    Examples:
      ess-webex messages show <message-id>
      ess-webex messages list <room-id> --limit 5 | ess-webex messages show -
    """
    _show_each(
        ctx,
        message_ids,
        field,
        lambda client, message_id: client.get_message(message_id),
    )


@messages.command("send")
@click.argument("text")
@click.option("--room", "room_id", help="Room ID to send to.")
@click.option("--email", "to_person_email", help="Email for a direct message.")
@click.option("--markdown", is_flag=True, help="Treat TEXT as markdown.")
@_dry_run_option
@_yes_option
@click.pass_context
def messages_send(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    text: str,
    room_id: str | None,
    to_person_email: str | None,
    markdown: bool,
    dry_run: bool,
    yes: bool,
) -> None:
    """Send a message to a room or a person.

    \b
    Examples:
      ess-webex messages send "Deploy done" --room <room-id> --dry-run
      ess-webex messages send "Hi Ada" --email ada@example.com --yes
      ess-webex messages send "**Done**" --markdown --room <room-id> --yes | jq -r .id
    """
    if bool(room_id) == bool(to_person_email):
        raise click.UsageError(
            "Pass exactly one of --room or --email.\n"
            '  ess-webex messages send "text" --room <room-id> --yes\n'
            '  ess-webex messages send "text" --email ada@example.com --yes'
        )
    target = room_id or to_person_email
    confirm_write(f"Send this message to {target}?", yes=yes, dry_run=dry_run)
    if dry_run:
        _emit_details(
            [
                {
                    "room_id": room_id,
                    "to_person_email": to_person_email,
                    "text": text,
                    "markdown": markdown,
                    "dry_run": True,
                }
            ]
        )
        return
    client = _get_client(ctx)
    data = _call(
        client.send_message,
        text,
        room_id=room_id,
        to_person_email=to_person_email,
        markdown=text if markdown else None,
    )
    _emit_details([data])


# === Meetings ===


@cli.group("meetings")
def meetings() -> None:
    """List, show, and create Webex meetings."""


@meetings.command("list")
@time_window_options
@_limit_option
@click.pass_context
def meetings_list(
    ctx: click.Context,
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    verbose: bool,
    limit: int,
) -> None:
    """List meetings that start in a time range.

    Durations count back from now; use dates for upcoming meetings.

    \b
    Examples:
      ess-webex meetings list --since 2026-12-01 --until 2026-12-08
      ess-webex meetings list --since 7d | jq -r '.title + " " + .start'
    """
    start, end = resolve_window(since, until, verbose=verbose)
    client = _get_client(ctx)
    data = _call(client.list_meetings, since=start, until=end, max_results=limit)
    _emit_rows(
        data,
        [
            ("title", "Title", 40),
            ("start", "Start", 28),
            ("end", "End", 28),
            ("state", "State", 12),
        ],
        "No meetings found.",
    )


@meetings.command("show")
@click.argument("meeting_ids", nargs=-1, required=True)
@_field_option
@click.pass_context
def meetings_show(ctx: click.Context, meeting_ids: tuple[str, ...], field: str) -> None:
    """Show meetings by ID (or IDs on stdin with -).

    \b
    Examples:
      ess-webex meetings show 0123456789abcdef
      ess-webex meetings list --limit 3 | ess-webex meetings show -
    """
    _show_each(
        ctx,
        meeting_ids,
        field,
        lambda client, meeting_id: client.get_meeting(meeting_id),
    )


@meetings.command("create")
@click.argument("title")
@click.option("--start", required=True, help="Start datetime (ISO-8601).")
@click.option("--end", required=True, help="End datetime (ISO-8601).")
@click.option("--invitees", help="Comma-separated emails.")
@_dry_run_option
@_yes_option
@click.pass_context
def meetings_create(  # noqa: PLR0913 -- Click passes one parameter per option
    ctx: click.Context,
    title: str,
    start: str,
    end: str,
    invitees: str | None,
    dry_run: bool,
    yes: bool,
) -> None:
    """Create a meeting and send invitations.

    \b
    Examples:
      ess-webex meetings create "Sync" --start 2026-12-02T10:00:00Z \\
        --end 2026-12-02T10:30:00Z --dry-run
      ess-webex meetings create "Sync" --start 2026-12-02T10:00:00Z \\
        --end 2026-12-02T10:30:00Z --invitees ada@example.com --yes | jq -r .id
    """
    invitee_list = [e.strip() for e in invitees.split(",")] if invitees else None
    confirm_write(
        f"Create '{title}' ({start} to {end}) "
        f"and invite {len(invitee_list or [])} people?",
        yes=yes,
        dry_run=dry_run,
    )
    if dry_run:
        _emit_details(
            [
                {
                    "title": title,
                    "start": start,
                    "end": end,
                    "invitees": invitee_list,
                    "dry_run": True,
                }
            ]
        )
        return
    client = _get_client(ctx)
    data = _call(client.create_meeting, title, start, end, invitees=invitee_list)
    _emit_details([data])
