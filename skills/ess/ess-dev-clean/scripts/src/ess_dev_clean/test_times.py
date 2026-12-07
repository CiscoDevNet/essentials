from datetime import UTC, datetime, timedelta

import click
import pytest

from ess_dev_clean.times import (
    TimeBound,
    format_utc,
    parse_duration,
    resolve_bound,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("text", ["7d", "1w", "P7D", "P1W", "PT168H"])
def test_shorthand_and_iso_forms_mean_the_same(text: str) -> None:
    assert parse_duration(text) == timedelta(days=7)
    assert resolve_bound(TimeBound().convert(text, None, None), NOW) == datetime(
        2026, 11, 25, 12, 0, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "text", ["P1M", "P1Y", "7D", "7", "1.5h", "0d", "PT0S", "1h30m"]
)
def test_rejects_forms_the_time_rule_excludes(text: str) -> None:
    with pytest.raises(ValueError, match=text.replace(".", r"\.")):
        parse_duration(text)


def test_a_date_without_an_offset_is_local_midnight() -> None:
    bound = TimeBound().convert("2026-11-24", None, None)
    assert bound == datetime(2026, 11, 24).astimezone()


def test_an_rfc_3339_timestamp_keeps_its_instant() -> None:
    bound = TimeBound().convert("2026-11-24T00:00:00-05:00", None, None)
    assert format_utc(resolve_bound(bound, NOW)) == "2026-11-24T05:00:00Z"


@pytest.mark.parametrize("text", ["yesterday", "now-7d", "P1M"])
def test_bad_bounds_are_usage_errors(text: str) -> None:
    with pytest.raises(click.BadParameter):
        TimeBound().convert(text, None, None)
