"""Click CLI for Outlook email management."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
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

from ess_outlook.graph import (
    AuthState,
    GraphAuthError,
    GraphClient,
    GraphNotConfiguredError,
    begin_device_login,
    complete_device_login,
    get_auth_state,
    is_browser_login_enabled,
    login_with_browser,
)

_SOURCE = "outlook"
_LOGIN_HINT = "ess-outlook login"
_STATUS_MESSAGES = {
    AuthState.OK: "Signed in to Microsoft Graph.",
    AuthState.SIGNED_OUT: "Not signed in, or the cached sign-in expired.",
    AuthState.NOT_CONFIGURED: (
        "Set CLIENT_ID and TENANT_ID, GRAPH_ACCESS_TOKEN, or GRAPH_TOKEN_COMMAND."
    ),
}
_STATUS_HINTS = {
    AuthState.OK: None,
    AuthState.SIGNED_OUT: _LOGIN_HINT,
    AuthState.NOT_CONFIGURED: None,
}
_SENDER_WIDTH = 28
_SUBJECT_WIDTH = 50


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


def _run_batch(ids: list[str], action: Callable[[str], dict]) -> None:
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
    if not failures:
        return
    codes = {error.exit_code for _, error in failures}
    details = "; ".join(f"{mid}: {error.format_message()}" for mid, error in failures)
    raise CliError(
        f"{len(failures)} of {len(ids)} message(s) failed: {details}",
        code=failures[0][1].code if len(codes) == 1 else "partial_failure",
        exit_code=codes.pop() if len(codes) == 1 else ExitCode.FAILURE,
    )


def _client(ctx: click.Context) -> GraphClient:
    return ctx.find_root().obj["client"]


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def _status_record(state: AuthState) -> dict[str, str | None]:
    return {
        "source": _SOURCE,
        "state": str(state),
        "message": _STATUS_MESSAGES[state],
        "hint": _STATUS_HINTS[state],
    }


def _emit_status(state: AuthState) -> None:
    record = _status_record(state)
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
    """Read and manage Microsoft Outlook email from the command line.

    Prints JSON Lines when stdout is not a terminal. Commands never prompt
    for sign-in; run `ess-outlook login` first, and `ess-outlook auth-status`
    to check.

    \b
    Examples:
      ess-outlook login
      ess-outlook list --unread-only --since 7d
      ess-outlook list --limit 5 | jq -r .subject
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


@cli.command()
@click.option(
    "--no-browser", is_flag=True, help="Show the code without opening a browser."
)
def login(no_browser: bool) -> None:
    """Sign in to Microsoft Graph and cache a refresh token.

    Shows a device code in a framed block on stderr, then opens the
    verification page (unless --no-browser) and waits until you finish
    signing in. With GRAPH_INTERACTIVE_AUTH=1, signs in through the browser
    instead, falling back to the device code if that fails. On success,
    prints the same record as auth-status.

    \b
    Examples:
      ess-outlook login
      ess-outlook login --no-browser
      ess-outlook login | jq -r .state
    """
    if is_browser_login_enabled() and not no_browser:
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
    _emit_status(state)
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
