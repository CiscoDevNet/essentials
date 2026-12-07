"""Consent guard shared by every command that writes or destroys."""

from __future__ import annotations

import sys

import click


def confirm_write(prompt: str, *, yes: bool, dry_run: bool) -> None:
    """Require explicit consent before a real write.

    Returns immediately for ``--dry-run`` or ``--yes``. Otherwise prompts on
    stderr, and refuses when there is no terminal to prompt on or when
    ``--json`` was passed explicitly.

    Raises:
        click.UsageError: No way to confirm; the caller must pass ``--yes``.
        click.Abort: The user declined.
    """
    if yes or dry_run:
        return

    ctx = click.get_current_context(silent=True)
    obj = ctx.find_root().obj if ctx else None
    if isinstance(obj, dict) and obj.get("json_flag"):
        raise click.UsageError("--json requires --yes, which confirms the write.")
    if not sys.stdin.isatty():
        raise click.UsageError("No terminal to confirm on; pass --yes to confirm.")

    click.confirm(prompt, abort=True, err=True)
