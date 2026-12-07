"""Durations on the command line: ``30s``, ``12h``, ``7d``, ``2w``, or ISO 8601."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import click

_SHORTHAND = re.compile(r"([1-9]\d*)([smhdw])")
_ISO_DURATION = re.compile(
    r"P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?=\d)(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_duration(value: str) -> timedelta:
    """Parse a positive duration.

    Accepts the shorthand of a positive integer and one lowercase unit (``30s``,
    ``15m``, ``12h``, ``7d``, ``2w``) or an ISO 8601 duration without months or
    years (``P7D``, ``PT12H``, ``P1DT12H``). A day is always 24 hours.

    Args:
        value: The text to parse.

    Returns:
        The duration.

    Raises:
        ValueError: ``value`` is not one of the accepted forms, uses months or
            years, or is zero.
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


class Duration(click.ParamType):
    """A length of time, for flags such as ``--expires-in`` and ``--timeout``.

    Takes the forms ``parse_duration`` accepts and converts to a ``timedelta``;
    anything else is a usage error (exit ``2``).
    """

    name = "duration"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> timedelta:
        if isinstance(value, timedelta):
            return value
        try:
            return parse_duration(value)
        except ValueError as exc:
            self.fail(str(exc), param, ctx)
