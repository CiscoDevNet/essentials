"""Planned actions, the confirmation guard, and the code that carries them out.

Cleaners only plan. A dry run prints the plan; a real run confirms it and
passes every action through `apply_action`, so the preview and the deletion
share one list and cannot drift apart.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import click

from .output import human_size, json_flag

_PREVIEW_LIMIT = 20


class Kind(StrEnum):
    """What an action does when applied."""

    DIR = "dir"
    UV_PRUNE = "uv_prune"
    PRE_COMMIT_GC = "pre_commit_gc"
    NPM_CACHE_CLEAN = "npm_cache_clean"
    DOCKER_BUILDER_PRUNE = "docker_builder_prune"
    DOCKER_IMAGE = "docker_image"


class Status(StrEnum):
    """The state reported for an action."""

    PLANNED = "planned"
    SKIPPED = "skipped"
    DELETED = "deleted"
    RAN = "ran"
    FAILED = "failed"


@dataclass(frozen=True)
class Action:
    """One deletion or command a cleaner plans.

    Attributes:
        cleaner: Name of the cleaner that planned it.
        kind: What applying it does.
        target: The directory to delete, or what the command cleans.
        size_kb: Disk usage it is expected to free, when known.
        reason: Why it is skipped; ``None`` for an action that will run.
        command: The exact argument list run for a command action.
        env: Environment variables set for the command, on top of this
            process's environment.
        root: For a directory, the tree it must still be inside when deleted.
    """

    cleaner: str
    kind: Kind
    target: str
    size_kb: int | None = None
    reason: str | None = None
    command: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    root: Path | None = None

    @property
    def skipped(self) -> bool:
        """Whether this action is reported but never applied."""
        return self.reason is not None

    def display_command(self) -> str | None:
        """The command with its environment and a short executable name, if any."""
        if not self.command:
            return None
        assignments = [f"{name}={value}" for name, value in self.env]
        return shlex.join([*assignments, Path(self.command[0]).name, *self.command[1:]])

    def record(self, status: Status, reason: str | None = None) -> dict[str, Any]:
        """The JSON record printed for this action."""
        return {
            "cleaner": self.cleaner,
            "kind": str(self.kind),
            "target": self.target,
            "command": self.display_command(),
            "size_kb": self.size_kb,
            "status": str(status),
            "reason": reason or self.reason,
        }


def skipped(cleaner: str, kind: Kind, target: str, reason: str) -> Action:
    """An action reported as skipped, with the reason."""
    return Action(cleaner=cleaner, kind=kind, target=target, reason=reason)


def summarize(actions: Iterable[Action]) -> list[str]:
    """One line per cleaner with the count and size of its runnable actions.

    Skipped actions are totaled on a separate last line, when there are any.
    """
    counts: dict[str, int] = {}
    sizes: dict[str, int] = {}
    skipped_count = 0
    skipped_kb = 0
    for action in actions:
        if action.skipped:
            skipped_count += 1
            skipped_kb += action.size_kb or 0
            continue
        counts[action.cleaner] = counts.get(action.cleaner, 0) + 1
        sizes[action.cleaner] = sizes.get(action.cleaner, 0) + (action.size_kb or 0)
    lines = [
        f"  {cleaner}: {count} item(s), {human_size(sizes[cleaner])}"
        for cleaner, count in counts.items()
    ]
    total = sum(sizes.values())
    lines.append(f"  total: {sum(counts.values())} item(s), {human_size(total)}")
    if skipped_count:
        lines.append(f"  skipped: {skipped_count} item(s), {human_size(skipped_kb)}")
    return lines


def check_can_confirm(*, yes: bool, dry_run: bool) -> None:
    """Fail early when a real run will need consent that cannot be asked for.

    Raises:
        click.UsageError: No terminal to confirm on and ``--yes`` was not passed.
    """
    if yes or dry_run:
        return
    # An explicit --json or a non-terminal stdin has no prompt to fall back on.
    # JSON chosen only because stdout is piped still prompts on stderr.
    if json_flag():
        raise click.UsageError("--json requires --yes, which confirms the deletion.")
    if not sys.stdin.isatty():
        raise click.UsageError(
            "No terminal to confirm on; pass --yes to confirm the deletion."
        )


def confirm_or_abort(actions: list[Action], *, yes: bool, dry_run: bool) -> None:
    """Require explicit consent before deleting anything.

    Raises:
        click.UsageError: No terminal to confirm on and ``--yes`` was not passed.
        click.Abort: The person answered anything but yes.
    """
    check_can_confirm(yes=yes, dry_run=dry_run)
    if yes or dry_run:
        return
    click.echo("About to clean:", err=True)
    for line in summarize(actions):
        click.echo(line, err=True)
    runnable = [action for action in actions if not action.skipped]
    click.echo("Targets:", err=True)
    for action in runnable[:_PREVIEW_LIMIT]:
        command = action.display_command()
        shown = f"{action.target}  [{command}]" if command else action.target
        click.echo(f"  {shown}", err=True)
    if len(runnable) > _PREVIEW_LIMIT:
        more = len(runnable) - _PREVIEW_LIMIT
        click.echo(f"  ... and {more} more (use --dry-run for the full list)", err=True)
    click.confirm("Proceed?", abort=True, err=True)


def apply_action(action: Action) -> tuple[Status, str | None]:
    """Carry out one planned action.

    Returns:
        The resulting status, and the reason when it failed.
    """
    if action.kind is Kind.DIR:
        return _delete_dir(action)
    return _run(action.command, action.env)


def _delete_dir(action: Action) -> tuple[Status, str | None]:
    path = Path(action.target)
    if path.is_symlink() or not path.is_dir():
        return Status.FAILED, "no longer a directory"
    if action.root is not None and not path.resolve().is_relative_to(
        action.root.resolve()
    ):
        return Status.FAILED, f"outside {action.root}"
    try:
        shutil.rmtree(path)
    except OSError as exc:
        return Status.FAILED, str(exc)
    return Status.DELETED, None


def _run(
    command: tuple[str, ...], env: tuple[tuple[str, str], ...]
) -> tuple[Status, str | None]:
    try:
        result = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, **dict(env)} if env else None,
        )
    except OSError as exc:
        return Status.FAILED, str(exc)
    if result.returncode != 0:
        # Tools such as uv wrap one error across several indented lines.
        message = " ".join((result.stderr or result.stdout).split())
        return Status.FAILED, message or f"exit {result.returncode}"
    return Status.RAN, None
