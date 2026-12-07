"""Tests for duration parsing and the Duration parameter type."""

from __future__ import annotations

from datetime import timedelta

import click
import pytest
from click.testing import CliRunner

from ess_cli import Duration, parse_duration

_EXIT_USAGE = 2


@click.command()
@click.option("--expires-in", type=Duration(), required=True)
def _token(expires_in: timedelta) -> None:
    click.echo(int(expires_in.total_seconds()))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30s", timedelta(seconds=30)),
        ("15m", timedelta(minutes=15)),
        ("12h", timedelta(hours=12)),
        ("7d", timedelta(days=7)),
        ("2w", timedelta(weeks=2)),
        ("P7D", timedelta(days=7)),
        ("PT168H", timedelta(days=7)),
        ("PT1H30M", timedelta(hours=1, minutes=30)),
        ("P1DT12H", timedelta(days=1, hours=12)),
    ],
)
def test_accepted_forms(value: str, expected: timedelta) -> None:
    assert parse_duration(value) == expected


@pytest.mark.parametrize(
    "value",
    ["P1M", "P1Y", "7D", "7", "1.5h", "1h30m", "0d", "PT0S", "P", "PT", "2026-11-24"],
)
def test_rejected_forms(value: str) -> None:
    with pytest.raises(ValueError, match=repr(value)):
        parse_duration(value)


def test_duration_option_converts() -> None:
    result = CliRunner().invoke(_token, ["--expires-in", "7d"])

    assert result.exit_code == 0
    assert result.output.strip() == "604800"


@pytest.mark.parametrize("value", ["7", "P1M", "2026-12-01T00:00:00Z"])
def test_duration_option_rejects_with_exit_2(value: str) -> None:
    result = CliRunner().invoke(_token, ["--expires-in", value])

    assert result.exit_code == _EXIT_USAGE
    assert "--expires-in" in result.output
