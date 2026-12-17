"""Base name validation and the names and markers derived from it."""

import pytest

from ess_postgres_provision.conftest import RUN_ID
from ess_postgres_provision.exceptions import InvalidNameError
from ess_postgres_provision.naming import (
    Marker,
    derive_names,
    ordered_kinds,
    with_existing,
)

_MAX_IDENTIFIER_BYTES = 63


def test_every_name_derives_from_the_base() -> None:
    names = derive_names("billing")

    assert (names.database, names.schema) == ("billing", "billing")
    assert names.roles == (
        "billing_owner",
        "billing_migrations",
        "billing_app",
        "billing_reader",
    )


def test_the_longest_base_keeps_every_role_under_the_identifier_limit() -> None:
    names = derive_names("a" * 41)

    assert max(len(role.encode()) for role in names.roles) <= _MAX_IDENTIFIER_BYTES


@pytest.mark.parametrize(
    "base",
    ["", "Billing", "1billing", "billing-app", "a" * 42, "bïlling", "billing\n"],
    ids=[
        "empty",
        "uppercase",
        "digit first",
        "hyphen",
        "too long",
        "non-ascii",
        "trailing newline",
    ],
)
def test_names_outside_the_pattern_are_refused(base: str) -> None:
    with pytest.raises(InvalidNameError, match="not a valid base name"):
        derive_names(base)


@pytest.mark.parametrize("base", ["public", "postgres", "template1", "pg_billing"])
def test_reserved_names_are_refused(base: str) -> None:
    with pytest.raises(InvalidNameError, match="reserved"):
        derive_names(base)


@pytest.mark.parametrize(
    ("database", "expected"),
    [(None, "billing"), ("odd:name", "odd:name")],
    ids=["own database", "database with a colon"],
)
def test_marker_round_trips_its_run_id_and_database(
    database: str | None, expected: str
) -> None:
    names = with_existing(derive_names("billing"), database, None)

    assert names.parse_marker(names.marker(RUN_ID)) == Marker(RUN_ID, expected)


@pytest.mark.parametrize(
    "comment",
    [
        None,
        "made by hand",
        f"ess-postgres-provision:billing_x:{RUN_ID}:billing",
        "ess-postgres-provision:billing:not-a-run-id:billing",
        f"ess-postgres-provision:billing:{RUN_ID}",
        f"ess-postgres-provision:billing:{RUN_ID}:",
    ],
    ids=[
        "none",
        "other text",
        "other base",
        "bad run id",
        "no database",
        "empty database",
    ],
)
def test_anything_but_this_bases_marker_is_no_marker(comment: str | None) -> None:
    assert derive_names("billing").parse_marker(comment) is None


def test_kind_of_rejects_a_role_from_another_base() -> None:
    with pytest.raises(ValueError, match="not a role derived from 'billing'"):
        derive_names("billing").kind_of("payroll_app")


def test_an_existing_database_keeps_its_names_and_the_roles_keep_the_base() -> None:
    names = with_existing(derive_names("myapp"), "Legacy DB", "public")

    assert (names.database, names.schema, names.search_path) == (
        "Legacy DB",
        "public",
        "public",
    )
    assert names.overridden
    assert names.reader == "myapp_reader"


def test_naming_the_base_itself_is_no_override() -> None:
    names = with_existing(derive_names("billing"), "billing", "billing")

    assert not names.overridden
    assert names.search_path == "billing, public"


@pytest.mark.parametrize(
    ("database", "schema", "message"),
    [
        ("template1", None, "reserved by PostgreSQL"),
        ("", None, "--database must be 1 to 63 bytes"),
        (None, "pg_catalog", "system schema"),
        (None, "information_schema", "system schema"),
        (None, "x" * 64, "--schema must be 1 to 63 bytes"),
    ],
    ids=["reserved", "empty", "pg schema", "information schema", "too long"],
)
def test_unusable_existing_names_are_refused(
    database: str | None, schema: str | None, message: str
) -> None:
    with pytest.raises(InvalidNameError, match=message):
        with_existing(derive_names("myapp"), database, schema)


def test_ordered_kinds_dedupes_into_role_order_and_rejects_unknowns() -> None:
    assert ordered_kinds(["reader", "owner", "reader"]) == ("owner", "reader")
    with pytest.raises(ValueError, match="admin"):
        ordered_kinds(["admin"])
