"""Output modes, JSON Lines records, exit codes, and machine-readable errors."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable
from datetime import date, datetime, timezone
from enum import IntEnum, StrEnum
from typing import Any

import click


class ExitCode(IntEnum):
    """Process exit codes shared by every tool built on this package."""

    OK = 0
    FAILURE = 1
    USAGE = 2
    NOT_FOUND = 3
    AUTH = 4
    TRANSIENT = 5


_EXIT_CODE_DESCRIPTIONS = {
    ExitCode.OK: "success",
    ExitCode.FAILURE: "failure",
    ExitCode.USAGE: "usage error",
    ExitCode.NOT_FOUND: "not found",
    ExitCode.AUTH: "authentication required or rejected",
    ExitCode.TRANSIENT: "transient failure; retry later",
}


class OutputMode(StrEnum):
    """How a command renders its results on stdout."""

    JSON = "json"
    PLAIN = "plain"
    HUMAN = "human"


def exit_codes_epilog(*extra: ExitCode) -> str:
    """Build a ``--help`` epilog listing exit codes 0-2 plus the ones a tool uses."""
    codes = [ExitCode.OK, ExitCode.FAILURE, ExitCode.USAGE, *sorted(set(extra))]
    lines = [f"  {int(code)}  {_EXIT_CODE_DESCRIPTIONS[code]}" for code in codes]
    return "\b\nExit codes:\n" + "\n".join(lines)


def output_options(func: Callable[..., Any]) -> Callable[..., Any]:
    """Add ``--json`` and ``--plain`` to a root command or group."""
    func = click.option(
        "--plain", is_flag=True, help="Print tab-separated text, even when piped."
    )(func)
    return click.option(
        "--json", "as_json", is_flag=True, help="Print JSON, even on a terminal."
    )(func)


def configure_output(ctx: click.Context, *, as_json: bool, plain: bool) -> None:
    """Resolve the output mode once and store it on the root context.

    Raises:
        click.UsageError: When ``--json`` and ``--plain`` are combined.
    """
    if as_json and plain:
        raise click.UsageError("--json and --plain cannot be combined.")
    if os.environ.get("NO_COLOR"):
        ctx.color = False

    if as_json or (not plain and not sys.stdout.isatty()):
        mode = OutputMode.JSON
    elif plain:
        mode = OutputMode.PLAIN
    else:
        mode = OutputMode.HUMAN

    ctx.ensure_object(dict)
    ctx.obj["output_mode"] = mode
    ctx.obj["json_flag"] = as_json


def output_mode() -> OutputMode:
    """The current command's output mode, falling back to stdout's TTY state."""
    ctx = click.get_current_context(silent=True)
    obj = getattr(ctx.find_root(), "obj", None) if ctx else None
    mode = obj.get("output_mode") if isinstance(obj, dict) else None
    if mode is not None:
        return mode
    return OutputMode.HUMAN if sys.stdout.isatty() else OutputMode.JSON


def json_mode() -> bool:
    """Whether the current command should print JSON."""
    return output_mode() is OutputMode.JSON


def utc_timestamp(value: datetime) -> str:
    """Format a datetime as RFC 3339 in UTC with a ``Z`` suffix; naive means UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return utc_timestamp(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def to_json(record: dict[str, Any]) -> str:
    """Serialize one record compactly, with datetimes as ISO 8601 UTC."""
    return json.dumps(record, ensure_ascii=False, default=_json_default)


def emit_record(record: dict[str, Any]) -> None:
    """Print one record as a single JSON line on stdout."""
    click.echo(to_json(record))


def emit_records(records: Iterable[dict[str, Any]]) -> None:
    """Print records as JSON Lines on stdout."""
    for record in records:
        emit_record(record)


def _plain_field(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime | date):
        return _json_default(value)
    return " ".join(str(value).split())


def emit_plain(*fields: object) -> None:
    """Print one tab-separated record on stdout, flattening whitespace in fields."""
    click.echo("\t".join(_plain_field(field) for field in fields))


_HTTP_NOT_FOUND = 404
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_TOO_MANY_REQUESTS = 429
_HTTP_SERVER_ERROR = 500


def error_for_http_status(
    status: int,
    message: str,
    *,
    auth_hint: str | None = None,
    not_found_hint: str | None = None,
) -> CliError:
    """Map an HTTP status from a backend call onto a documented error and exit code.

    401 and 403 exit 4, 404 exits 3, 429 and 5xx exit 5, anything else exits 1.
    """
    if status in {_HTTP_UNAUTHORIZED, _HTTP_FORBIDDEN}:
        return CliError(
            message, code="auth_required", hint=auth_hint, exit_code=ExitCode.AUTH
        )
    if status == _HTTP_NOT_FOUND:
        return CliError(
            message, code="not_found", hint=not_found_hint, exit_code=ExitCode.NOT_FOUND
        )
    if status == _HTTP_TOO_MANY_REQUESTS or status >= _HTTP_SERVER_ERROR:
        return CliError(message, code="transient", exit_code=ExitCode.TRANSIENT)
    return CliError(message, code="http_error")


class CliError(click.ClickException):
    """A failure the caller can act on: a stable code, a hint, and the valid values."""

    def __init__(  # noqa: PLR0913 -- mirrors the documented error object's fields
        self,
        message: str,
        *,
        code: str = "error",
        hint: str | None = None,
        allowed: list[str] | None = None,
        exit_code: int = ExitCode.FAILURE,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.allowed = allowed
        self.exit_code = int(exit_code)
        # show() runs after Click has torn down the context, so read the mode now.
        self.as_json = json_mode()

    def show(self, file: Any = None) -> None:
        if not self.as_json:
            super().show(file)
            if self.hint:
                click.echo(f"Try: {self.hint}", err=True)
            return
        error = {
            "code": self.code,
            "message": self.format_message(),
            "hint": self.hint,
            "allowed": self.allowed,
        }
        click.echo(json.dumps({"error": error}), err=True)
