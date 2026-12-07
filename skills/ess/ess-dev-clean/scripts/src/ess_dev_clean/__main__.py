"""CLI entry point for ess-dev-clean.

`clean` deletes, so it takes `--dry-run`, prompts by default, and accepts
`--yes`. `list` and `audit` only read, so they take neither.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import click

from .actions import (
    Action,
    Status,
    apply_action,
    check_can_confirm,
    confirm_or_abort,
    summarize,
)
from .cleaners import ALL, CLEANERS, CleanContext, plan, select_cleaners
from .exceptions import EXIT_FAILED, EXIT_USAGE, EssDevCleanError
from .output import CliError, emit_record, human_size, note
from .scan import ScanOptions, resolve_root
from .times import TimeBound, now_utc, resolve_bound

type Bound = datetime | timedelta


@contextmanager
def _boundary() -> Iterator[None]:
    """Convert domain exceptions to CLI errors with matching codes."""
    try:
        yield
    except EssDevCleanError as exc:
        raise CliError(
            str(exc),
            code=exc.code,
            hint=exc.hint,
            allowed=exc.allowed,
            exit_code=exc.exit_code,
        ) from exc


@click.group()
@click.version_option(package_name="ess-dev-clean")
@click.option(
    "--json", "as_json", is_flag=True, help="Print JSON Lines, even on a terminal."
)
@click.option(
    "--plain", is_flag=True, help="Print tab-separated text, even when piped."
)
@click.pass_context
def main(ctx: click.Context, as_json: bool, plain: bool) -> None:
    """Free disk space by removing regenerable development artifacts and caches.

    \b
    Examples:
      ess-dev-clean list
      ess-dev-clean audit node-modules
      ess-dev-clean clean --dry-run node-modules
      ess-dev-clean clean --dry-run all | jq -s 'group_by(.cleaner) | map({cleaner: .[0].cleaner, kb: (map(.size_kb // 0) | add)})'
    """  # noqa: E501 -- a copy-pasteable example must stay on one line
    if as_json and plain:
        raise click.UsageError("--json and --plain cannot be combined.")
    if os.environ.get("NO_COLOR"):
        ctx.color = False
    ctx.obj = {
        "json": as_json or (not plain and not sys.stdout.isatty()),
        "plain": plain,
        "json_flag": as_json,
        "quiet": False,
    }


@main.command("list")
def list_command() -> None:
    """List the cleaners and what each removes.

    \b
    Examples:
      ess-dev-clean list
      ess-dev-clean list | jq -r .cleaner
      ess-dev-clean list | jq -c 'select(.group == "folder")' | ess-dev-clean clean --dry-run -
    """  # noqa: E501 -- a copy-pasteable example must stay on one line
    for cleaner in CLEANERS:
        emit_record(
            cleaner.record(),
            f"{cleaner.name:<14} {cleaner.group:<7} {cleaner.description}",
            [cleaner.name, cleaner.group, cleaner.description],
        )


def _scan_options[F: Callable[..., Any]](func: F) -> F:
    """The options ``clean`` and ``audit`` share, so the two cannot drift apart."""
    options = [
        click.option(
            "--root",
            type=click.Path(file_okay=False, path_type=Path),
            help="Directory the scan cleaners walk; must be inside your home."
            "  [default: home]",
        ),
        click.option(
            "--exclude",
            multiple=True,
            type=click.Path(path_type=Path),
            help="Skip this directory and everything under it. Repeatable.",
        ),
        click.option(
            "--until",
            type=TimeBound(),
            help="Scan cleaners only take directories last modified before this "
            "time: 30d, P30D, 2026-11-24, or 2026-11-24T05:00:00Z.",
        ),
        click.option(
            "--field",
            default="cleaner",
            show_default=True,
            help="Key holding the cleaner name in JSON lines read from stdin.",
        ),
        click.option(
            "-q", "--quiet", is_flag=True, help="Suppress progress messages on stderr."
        ),
    ]
    for option in reversed(options):
        func = option(func)
    return func


@main.command("audit")
@click.argument("cleaners", nargs=-1)
@_scan_options
@click.pass_context
def audit_command(  # noqa: PLR0913 -- Click option surface; bundling hurts readability
    ctx: click.Context,
    cleaners: tuple[str, ...],
    root: Path | None,
    exclude: tuple[Path, ...],
    until: Bound | None,
    field: str,
    quiet: bool,
) -> None:
    """Show everything the cleaners find, including what clean leaves alone.

    Read-only. Also walks hidden folders, including those directly under your
    home, and reports every match: `planned` for what `clean` would delete, and
    `skipped`, with the reason and size, for what it leaves alone. Audits every
    cleaner when none is named.

    \b
    Examples:
      ess-dev-clean audit node-modules
      ess-dev-clean audit node-modules | jq -r 'select(.status == "skipped") | [.reason, .target] | @tsv'
      ess-dev-clean audit --root ~/notes python-caches node-modules
    """  # noqa: E501 -- a copy-pasteable example must stay on one line
    ctx.find_root().obj["quiet"] = quiet
    with _boundary():
        names = select_cleaners(_read_names(cleaners or (ALL,), field))
        context = _build_context(root, exclude, until, audit=True)
        actions = plan(names, context)
    _report_plan(actions, "Audit only: nothing deleted.")


@main.command("clean")
@click.argument("cleaners", nargs=-1)
@click.option(
    "--dry-run", is_flag=True, help="Show what would be cleaned; delete nothing."
)
@click.option("-y", "--yes", is_flag=True, help="Skip the confirmation prompt.")
@_scan_options
@click.pass_context
def clean_command(  # noqa: PLR0913 -- Click option surface; bundling hurts readability
    ctx: click.Context,
    cleaners: tuple[str, ...],
    dry_run: bool,
    yes: bool,
    root: Path | None,
    exclude: tuple[Path, ...],
    until: Bound | None,
    field: str,
    quiet: bool,
) -> None:
    """Clean with the named cleaners, or all of them.

    Name cleaners from `ess-dev-clean list`, `all`, or `-` to read names from
    stdin. Start with node-modules: in duplicate-file scans, node_modules folders are
    the largest and easiest-to-spot source of duplicates, and npm, pnpm, or
    yarn install restores them exactly from the lockfile. `all` runs every
    cleaner, including venvs and downloaded Hugging Face models.

    Previews with --dry-run. Otherwise asks before deleting, unless --yes.

    \b
    Examples:
      ess-dev-clean clean --dry-run node-modules
      ess-dev-clean clean --until 30d node-modules python-caches
      ess-dev-clean clean --dry-run all | jq -s 'group_by(.cleaner) | map({cleaner: .[0].cleaner, kb: (map(.size_kb // 0) | add)})'
      ess-dev-clean clean --yes uv docker
      ess-dev-clean list | jq -c 'select(.group == "folder")' | ess-dev-clean clean --dry-run -
    """  # noqa: E501 -- a copy-pasteable example must stay on one line
    if not cleaners:
        click.echo(ctx.get_help(), err=True)
        click.echo(
            f"\nError: Name at least one cleaner, or {ALL}.\n"
            "  ess-dev-clean clean --dry-run node-modules",
            err=True,
        )
        ctx.exit(EXIT_USAGE)
    ctx.find_root().obj["quiet"] = quiet
    check_can_confirm(yes=yes, dry_run=dry_run)
    with _boundary():
        names = select_cleaners(_read_names(cleaners, field))
        context = _build_context(root, exclude, until, audit=False)
        actions = plan(names, context)
    if dry_run:
        _report_plan(actions, "Dry run: nothing deleted.")
        return
    if any(not action.skipped for action in actions):
        confirm_or_abort(actions, yes=yes, dry_run=dry_run)
    if failures := _apply_all(actions):
        detail = "; ".join(f"{action.target}: {reason}" for action, reason in failures)
        raise CliError(
            f"{len(failures)} action(s) failed: {detail}",
            code="actions_failed",
            hint="ess-dev-clean audit <cleaner>",
            exit_code=EXIT_FAILED,
        )


def _read_names(targets: tuple[str, ...], field: str) -> Iterator[str]:
    """Yield cleaner names from arguments, or from stdin when the only one is ``-``."""
    if targets != ("-",):
        yield from targets
        return
    for number, raw in enumerate(click.get_text_stream("stdin"), start=1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("{"):
            yield line
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            msg = f"stdin line {number} is not valid JSON: {exc.msg}"
            raise click.UsageError(msg) from exc
        if field not in record:
            msg = (
                f"stdin line {number} has no {field!r} key; pass --field with one of: "
            )
            raise click.UsageError(msg + ", ".join(record))
        yield str(record[field])


def _build_context(
    root: Path | None,
    exclude: tuple[Path, ...],
    until: Bound | None,
    *,
    audit: bool,
) -> CleanContext:
    home = Path.home()
    scan = ScanOptions(
        root=resolve_root(root or home, home),
        home=home,
        excludes=exclude,
        until=resolve_bound(until, now_utc()) if until is not None else None,
        audit=audit,
    )
    return CleanContext(home=home, env=os.environ, scan=scan)


def _report_plan(actions: list[Action], closing: str) -> None:
    for action in actions:
        _emit(action.record(Status.SKIPPED if action.skipped else Status.PLANNED))
    for line in summarize(actions):
        note(line)
    note(closing)


def _apply_all(actions: list[Action]) -> list[tuple[Action, str]]:
    """Apply every runnable action and print each success or skip.

    Failures are not stdout records; they come back as ``(action, reason)``
    pairs for the caller to raise as one structured error.
    """
    failures: list[tuple[Action, str]] = []
    planned_kb = 0
    free_before_kb = _free_kb()
    for action in actions:
        if action.skipped:
            _emit(action.record(Status.SKIPPED))
            continue
        status, reason = apply_action(action)
        if status is Status.FAILED:
            failures.append((action, reason or "failed"))
            continue
        planned_kb += action.size_kb or 0
        _emit(action.record(status, reason))
    note(_free_space_change(_free_kb() - free_before_kb, planned_kb))
    return failures


def _free_kb() -> int:
    """Free space on the home directory's volume."""
    return shutil.disk_usage(Path.home()).free // 1024


def _free_space_change(change_kb: int, planned_kb: int) -> str:
    """Report the measured change in free space beside the planned size.

    Planned sizes count shared APFS clone blocks in full, and other processes
    write during a run, so only the measured change says what was reclaimed.
    """
    planned = f"planned: up to {human_size(planned_kb)}"
    if change_kb > 0:
        return f"Disk free space rose by {human_size(change_kb)} ({planned})."
    if change_kb < 0:
        return f"Disk free space fell by {human_size(-change_kb)} ({planned})."
    return f"Disk free space did not change ({planned})."


def _emit(record: dict[str, Any]) -> None:
    shown = record["target"]
    if record["command"]:
        shown += f"  [{record['command']}]"
    size = human_size(record["size_kb"])
    human = f"{size:>10}  {record['status']:<8} {record['cleaner']:<14} {shown}"
    if record["reason"]:
        human += f"  ({record['reason']})"
    plain = [
        record[key]
        for key in (
            "cleaner",
            "kind",
            "target",
            "command",
            "size_kb",
            "status",
            "reason",
        )
    ]
    emit_record(record, human, plain)


if __name__ == "__main__":
    main()  # pylint: disable=no-value-for-parameter
