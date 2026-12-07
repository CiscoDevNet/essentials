"""Parse time-window bounds such as ``30d``, ``P30D``, and ``2026-11-24``.

Follows the repo's CLI time rule: a bound is a duration back from now or a
date or timestamp, resolved to an absolute UTC time once per invocation.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import click

_SHORTHAND = re.compile(r"([1-9]\d*)([smhdw])")
_ISO_DURATION = re.compile(
    r"P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?=\d)(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_duration(value: str) -> timedelta:
    """Parse 30s, 15m, 12h, 7d, 2w, or an ISO 8601 duration without months or years.

    Raises:
        ValueError: The value is not one of those forms, or is zero.
    """
    if match := _SHORTHAND.fullmatch(value):
        return timedelta(**{_UNITS[match[2]]: int(match[1])})
    if (match := _ISO_DURATION.fullmatch(value)) and any(match.groupdict().values()):
        delta = timedelta(**{k: int(v) for k, v in match.groupdict().items() if v})
        if not delta:
            msg = f"{value!r}: a duration must be longer than zero."
            raise ValueError(msg)
        return delta
    if value.startswith("P"):
        msg = (
            f"{value!r}: ISO 8601 durations here use W, D, and T with H, M, S "
            "(P7D, PT12H). Months and years are not supported."
        )
        raise ValueError(msg)
    msg = f"{value!r} is not a duration (30s, 15m, 12h, 7d, 2w, P7D, PT1H30M)."
    raise ValueError(msg)


class TimeBound(click.ParamType):
    """A --since or --until value: a duration back from now, or a date or timestamp."""

    name = "time"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> datetime | timedelta:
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


def resolve_bound(bound: datetime | timedelta, now: datetime) -> datetime:
    """Turn a bound into an absolute UTC time; a duration counts back from ``now``."""
    instant = now - bound if isinstance(bound, timedelta) else bound
    return instant.astimezone(UTC)


def now_utc() -> datetime:
    """The current time in UTC, to the second; read once per invocation."""
    return datetime.now(UTC).replace(microsecond=0)


def format_utc(instant: datetime) -> str:
    """RFC 3339 in UTC with a ``Z`` suffix."""
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")
