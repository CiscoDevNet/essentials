"""Validate a base name and derive the database, schema, and role names from it."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import NamedTuple

from .exceptions import InvalidNameError

ROLE_KINDS = ("owner", "migrations", "app", "reader")

MARKER_TOOL = "ess-postgres-provision"

# The longest suffix is "_migrations" (11 bytes); 41 + 11 stays under 63.
_BASE_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,40}")
_RESERVED_NAMES = frozenset(
    {"public", "postgres", "template0", "template1", "information_schema"}
)
_RESERVED_DATABASES = frozenset({"postgres", "template0", "template1"})
_MAX_IDENTIFIER_BYTES = 63
_RUN_ID_PATTERN = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Names:
    """Every name derived from one base name.

    Attributes:
        base: The validated base name. The database and schema share it
            unless an existing database's names override them.
        database_name: An existing database's name, from `--database`.
        schema_name: An existing schema's name, from `--schema`.
    """

    base: str
    database_name: str | None = None
    schema_name: str | None = None

    @property
    def database(self) -> str:
        """The database name."""
        return self.database_name or self.base

    @property
    def schema(self) -> str:
        """The schema that holds the application's tables."""
        return self.schema_name or self.base

    @property
    def overridden(self) -> bool:
        """Whether `--database` or `--schema` named an existing database's names."""
        return self.database_name is not None or self.schema_name is not None

    @property
    def search_path(self) -> str:
        """The `search_path` value every role gets, without repeating `public`."""
        return "public" if self.schema == "public" else f"{self.schema}, public"

    @property
    def owner(self) -> str:
        """Owns the database and schema."""
        return self.role("owner")

    @property
    def migrations(self) -> str:
        """Creates and owns every table."""
        return self.role("migrations")

    @property
    def app(self) -> str:
        """Reads and writes rows."""
        return self.role("app")

    @property
    def reader(self) -> str:
        """Reads rows."""
        return self.role("reader")

    @property
    def roles(self) -> tuple[str, ...]:
        """All four role names, in `ROLE_KINDS` order."""
        return self.roles_of(ROLE_KINDS)

    def roles_of(self, kinds: Iterable[str]) -> tuple[str, ...]:
        """The role names for `kinds`, in `ROLE_KINDS` order."""
        wanted = set(kinds)
        return tuple(self.role(kind) for kind in ROLE_KINDS if kind in wanted)

    def role(self, kind: str) -> str:
        """The role name for one of `ROLE_KINDS`."""
        if kind not in ROLE_KINDS:
            msg = (
                f"Unknown role kind {kind!r}; expected one of {', '.join(ROLE_KINDS)}."
            )
            raise ValueError(msg)
        return f"{self.base}_{kind}"

    def kind_of(self, role: str) -> str:
        """The kind of one of the four derived role names."""
        for kind in ROLE_KINDS:
            if self.role(kind) == role:
                return kind
        msg = f"{role!r} is not a role derived from {self.base!r}."
        raise ValueError(msg)

    def marker(self, run_id: str) -> str:
        """The provenance comment stamped on every role of one run.

        It names the database too: `create` never reuses a role, so each role
        belongs to the one database the run that created it targeted.
        """
        return f"{MARKER_TOOL}:{self.base}:{run_id}:{self.database}"

    def parse_marker(self, comment: str | None) -> Marker | None:
        """The run ID and database in a role comment, or None if not this base's."""
        prefix = f"{MARKER_TOOL}:{self.base}:"
        if comment is None or not comment.startswith(prefix):
            return None
        run_id, _, database = comment.removeprefix(prefix).partition(":")
        if not _RUN_ID_PATTERN.fullmatch(run_id) or not database:
            return None
        return Marker(run_id, database)


class Marker(NamedTuple):
    """What a role's provenance comment records."""

    run_id: str
    database: str


def derive_names(base: str) -> Names:
    """Validate `base` and derive every name from it.

    Args:
        base: Lowercase letters, digits, and underscores, starting with a
            letter, at most 41 characters.

    Returns:
        The derived names.

    Raises:
        InvalidNameError: The name does not match the pattern, is reserved,
            or starts with `pg_`.
    """
    if not _BASE_NAME_PATTERN.fullmatch(base):
        msg = (
            f"{base!r} is not a valid base name: use 1 to 41 lowercase letters, "
            "digits, and underscores, starting with a letter."
        )
        raise InvalidNameError(msg)
    if base in _RESERVED_NAMES or base.startswith("pg_"):
        msg = f"{base!r} is reserved by PostgreSQL; choose another base name."
        raise InvalidNameError(msg)
    return Names(base)


def ordered_kinds(kinds: Iterable[str]) -> tuple[str, ...]:
    """`kinds` without duplicates, in `ROLE_KINDS` order."""
    wanted = set(kinds)
    unknown = wanted - set(ROLE_KINDS)
    if unknown:
        msg = (
            f"Unknown role kind {sorted(unknown)[0]!r}; "
            f"expected one of {', '.join(ROLE_KINDS)}."
        )
        raise ValueError(msg)
    return tuple(kind for kind in ROLE_KINDS if kind in wanted)


def with_existing(names: Names, database: str | None, schema: str | None) -> Names:
    """`names` pointed at an existing database's own database and schema names.

    Raises:
        InvalidNameError: A name is empty, too long, holds a NUL, or is one
            PostgreSQL reserves.
    """
    if database is not None:
        _require_identifier(database, "--database")
        if database in _RESERVED_DATABASES:
            msg = f"--database {database!r} is reserved by PostgreSQL."
            raise InvalidNameError(msg)
    if schema is not None:
        _require_identifier(schema, "--schema")
        if schema == "information_schema" or schema.startswith("pg_"):
            msg = f"--schema {schema!r} is a system schema."
            raise InvalidNameError(msg)
    return replace(
        names,
        database_name=None if database == names.base else database,
        schema_name=None if schema == names.base else schema,
    )


def _require_identifier(value: str, flag: str) -> None:
    if not value or "\x00" in value or len(value.encode()) > _MAX_IDENTIFIER_BYTES:
        msg = f"{flag} must be 1 to {_MAX_IDENTIFIER_BYTES} bytes with no NUL."
        raise InvalidNameError(msg)
