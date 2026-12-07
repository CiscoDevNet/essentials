"""``--since`` / ``--until`` options for commands that filter by time.

Each flag takes a duration back from now (``7d``, ``P7D``) or a date or
timestamp (``2026-11-24``, ``2026-11-24T05:00:00Z``). Both resolve once, from
one "now", to absolute UTC bounds for ``since <= t < until``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import click

from .duration import parse_duration
from .output import utc_timestamp

TimeBoundValue = datetime | timedelta


class TimeBound(click.ParamType):
    """A --since or --until value: a duration back from now, or a date or timestamp.

    Durations take the forms ``parse_duration`` accepts (``7d``, ``P7D``). A date
    or timestamp is RFC 3339; one without an offset is local time.
    """

    name = "time"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> TimeBoundValue:
        if isinstance(value, datetime | timedelta):
            return value
        try:
            return parse_duration(value)
        except ValueError as exc:
            if value.startswith("P"):
                self.fail(str(exc), param, ctx)
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            self.fail(
                f"{value!r} is not a duration (7d, 12h, P7D) or a date or timestamp "
                "(2026-11-24, 2026-11-24T05:00:00Z).",
                param,
                ctx,
            )
        return parsed if parsed.tzinfo else parsed.astimezone()


def time_window_options(func: Callable[..., Any]) -> Callable[..., Any]:
    """Add ``--since``, ``--until``, and ``--verbose`` to a command."""
    func = click.option(
        "--verbose",
        "-v",
        is_flag=True,
        help="Write the resolved time window to stderr.",
    )(func)
    func = click.option(
        "--until",
        type=TimeBound(),
        help="Only items before this time. Same forms as --since.",
    )(func)
    return click.option(
        "--since",
        type=TimeBound(),
        help=(
            "Only items at or after this time: 7d, 12h, P7D, 2026-11-24, "
            "or 2026-11-24T05:00:00Z."
        ),
    )(func)


def resolve_window(
    since: TimeBoundValue | None,
    until: TimeBoundValue | None,
    *,
    verbose: bool = False,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Turn ``--since`` and ``--until`` into UTC bounds for ``since <= t < until``.

    Args:
        since: Parsed ``--since`` value, or None.
        until: Parsed ``--until`` value, or None.
        verbose: Write the resolved bounds to stderr as RFC 3339.
        now: The instant durations count back from; defaults to the current
            time in whole seconds, so resolved bounds can be passed back as-is.

    Returns:
        ``(start, end)`` as aware UTC datetimes; either may be None.

    Raises:
        click.UsageError: ``since`` is not earlier than ``until``.
    """
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    start, end = (
        None if bound is None else _absolute(bound, now) for bound in (since, until)
    )
    if start and end and start >= end:
        raise click.UsageError("--since must be earlier than --until.")
    if verbose:
        click.echo(
            f"Window: since {utc_timestamp(start) if start else 'the beginning'}, "
            f"until {utc_timestamp(end) if end else 'now'}",
            err=True,
        )
    return start, end


def _absolute(bound: TimeBoundValue, now: datetime) -> datetime:
    moment = now - bound if isinstance(bound, timedelta) else bound
    return moment.astimezone(timezone.utc)
