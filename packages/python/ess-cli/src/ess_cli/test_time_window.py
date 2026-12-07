"""Tests for --since/--until parsing and window resolution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import click
import pytest
from click.testing import CliRunner

from ess_cli import TimeBound, resolve_window, time_window_options

_NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
_EXIT_USAGE = 2


@click.command()
@time_window_options
def _window(since, until, verbose) -> None:
    start, end = resolve_window(since, until, verbose=verbose, now=_NOW)
    click.echo(f"{start}|{end}")


def _parse(value: str) -> datetime | timedelta:
    return TimeBound().convert(value, None, None)


@pytest.mark.parametrize("value", ["7d", "1w", "P7D", "P1W", "PT168H", "168h"])
def test_week_spellings_resolve_to_the_same_bound(value: str) -> None:
    start, _ = resolve_window(_parse(value), None, now=_NOW)

    assert start == datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def test_compound_iso_duration() -> None:
    assert _parse("P1DT12H") == timedelta(days=1, hours=12)


def test_date_without_offset_is_local_midnight() -> None:
    bound = _parse("2026-11-24")

    assert isinstance(bound, datetime)
    assert bound.tzinfo is not None
    assert bound.replace(tzinfo=None) == datetime(2026, 11, 24)


def test_rfc3339_keeps_its_instant() -> None:
    start, _ = resolve_window(_parse("2026-11-24T00:00:00-05:00"), None, now=_NOW)

    assert start == datetime(2026, 11, 24, 5, tzinfo=timezone.utc)


def test_bounds_are_utc() -> None:
    start, end = resolve_window(_parse("2026-11-24T05:00:00Z"), _parse("1h"), now=_NOW)

    assert start is not None
    assert end is not None
    assert start.tzinfo is timezone.utc
    assert end == datetime(2026, 12, 1, 11, tzinfo=timezone.utc)


def test_no_bounds() -> None:
    assert resolve_window(None, None, now=_NOW) == (None, None)


@pytest.mark.parametrize(
    "value", ["P1M", "P1Y", "7D", "7H", "7", "1.5h", "1h30m", "0d", "yesterday"]
)
def test_rejected_values_exit_2(value: str) -> None:
    result = CliRunner().invoke(_window, ["--since", value])

    assert result.exit_code == _EXIT_USAGE
    assert "--since" in result.output


def test_months_rejection_says_why() -> None:
    result = CliRunner().invoke(_window, ["--since", "P1M"])

    assert "Months and years are not supported" in result.output


def test_since_not_before_until_exits_2() -> None:
    result = CliRunner().invoke(_window, ["--since", "1d", "--until", "2d"])

    assert result.exit_code == _EXIT_USAGE
    assert "earlier than --until" in result.output


def test_verbose_writes_resolved_window_to_stderr() -> None:
    result = CliRunner().invoke(_window, ["--since", "7d", "--verbose"])

    assert result.exit_code == 0
    assert "Window: since 2026-11-24T12:00:00Z, until now" in result.stderr
    assert "Window" not in result.stdout


def test_default_now_has_whole_seconds() -> None:
    start, _ = resolve_window(timedelta(hours=1), None)

    assert start is not None
    assert start.microsecond == 0
