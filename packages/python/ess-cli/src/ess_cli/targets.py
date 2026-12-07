"""Read command targets from arguments, or from stdin through an explicit ``-``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import click


def read_target_records(
    targets: tuple[str, ...], field: str = "id"
) -> Iterator[tuple[str, dict[str, Any] | None]]:
    """Yield ``(value, record)`` pairs from arguments or from stdin.

    Reads stdin only when the only argument is ``-``. A stdin line starting
    with ``{`` is a JSON Lines record: the value is its ``field`` and the
    record is returned alongside. Any other non-blank line is the value
    itself, with ``None`` for the record. Blank lines are skipped.

    Raises:
        click.UsageError: A stdin line is malformed JSON or lacks ``field``.
    """
    if targets != ("-",):
        for target in targets:
            yield target, None
        return
    for number, raw in enumerate(click.get_text_stream("stdin"), start=1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("{"):
            yield line, None
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            msg = f"stdin line {number} is not valid JSON: {exc.msg}"
            raise click.UsageError(msg) from exc
        if field not in record:
            msg = (
                f"stdin line {number} has no {field!r} key; "
                f"pass --field with one of: {', '.join(record)}"
            )
            raise click.UsageError(msg)
        yield str(record[field]), record


def read_targets(targets: tuple[str, ...], field: str = "id") -> Iterator[str]:
    """Yield targets from arguments, or from stdin when the only argument is ``-``.

    Raises:
        click.UsageError: A stdin line is malformed JSON or lacks ``field``.
    """
    for value, _ in read_target_records(targets, field):
        yield value
