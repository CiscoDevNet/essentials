"""Output mode selection, record printing, and machine-readable errors."""

from __future__ import annotations

import json
from typing import Any

import click

_KB_UNITS = ("KB", "MB", "GB", "TB")
_KB_STEP = 1024


def _root_obj() -> dict[str, Any]:
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return {}
    return ctx.find_root().obj or {}


def json_mode() -> bool:
    """Whether the current command should print JSON."""
    return bool(_root_obj().get("json"))


def plain_mode() -> bool:
    """Whether the current command should print tab-separated plain text."""
    return bool(_root_obj().get("plain"))


def json_flag() -> bool:
    """Whether ``--json`` was passed explicitly, as opposed to chosen for a pipe."""
    return bool(_root_obj().get("json_flag"))


def human_size(size_kb: int | None) -> str:
    """Format a size in KB as a short human-readable string."""
    if size_kb is None:
        return "?"
    value = float(size_kb)
    unit = 0
    while value >= _KB_STEP and unit < len(_KB_UNITS) - 1:
        value /= _KB_STEP
        unit += 1
    return f"{value:.1f} {_KB_UNITS[unit]}"


def emit_record(record: dict[str, Any], human: str, plain_fields: list[Any]) -> None:
    """Print one record as JSON, tab-separated plain text, or a readable line."""
    if json_mode():
        click.echo(json.dumps(record, ensure_ascii=False, default=str))
    elif plain_mode():
        click.echo(
            "\t".join("" if field is None else str(field) for field in plain_fields)
        )
    else:
        click.echo(human)


def note(message: str) -> None:
    """Print a diagnostic line to stderr unless ``--quiet`` is in effect."""
    if not _root_obj().get("quiet"):
        click.echo(message, err=True)


class CliError(click.ClickException):
    """A failure the caller can act on: a stable code, a hint, and the valid values."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        hint: str | None = None,
        allowed: list[str] | None = None,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.allowed = allowed
        self.exit_code = exit_code
        # show() runs after Click has torn down the context, so read the mode now.
        self.as_json = json_mode()

    def show(self, file: Any = None) -> None:
        """Print the error as text, or as one JSON object in JSON mode."""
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
