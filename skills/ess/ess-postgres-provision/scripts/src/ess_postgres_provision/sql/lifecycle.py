"""Statements for `rotate` and `teardown`, all on Connection 1."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from psycopg import sql

from ..naming import Names
from . import Runner, Statement, acting_as, identifier, identifiers, password_clause
from .maintenance import grant_owner_to_admin, revoke_owner_from_admin


def rotate_statements(names: Names, verifiers: Mapping[str, str]) -> list[Statement]:
    """`ALTER ROLE ... PASSWORD` for each rotated role kind."""
    statements: list[Statement] = []
    for kind, verifier in verifiers.items():
        role = names.role(kind)
        sent, shown = password_clause(verifier)
        alter = sql.SQL("ALTER ROLE {} {}")
        statements.append(
            Statement(
                Runner.ADMIN,
                alter.format(identifier(role), sent),
                f"rotate password for {role}",
                display=alter.format(identifier(role), shown),
            )
        )
    return statements


def regrant_owner(names: Names, admin: str) -> Statement:
    """Teardown step 2: dropping a database takes its owner."""
    return grant_owner_to_admin(names, admin)


def allow_connections(names: Names, *, allowed: bool) -> Statement:
    """Block or restore new connections without touching the database's ACL."""
    return Statement(
        Runner.OWNER,
        sql.SQL("ALTER DATABASE {} WITH ALLOW_CONNECTIONS {}").format(
            identifier(names.database), sql.SQL("true" if allowed else "false")
        ),
        "restore connections" if allowed else "block connections",
    )


def drop_database(names: Names) -> Statement:
    """Teardown step 6, under `SET ROLE` to the owner."""
    return Statement(
        Runner.OWNER,
        sql.SQL("DROP DATABASE {}").format(identifier(names.database)),
        f"drop database {names.database}",
    )


def drop_roles(roles: Sequence[str]) -> list[Statement]:
    """`DROP ROLE` for each role, as the admin."""
    return [
        Statement(
            Runner.ADMIN,
            sql.SQL("DROP ROLE {}").format(identifier(role)),
            f"drop role {role}",
        )
        for role in roles
    ]


_DEFAULT_OBJECT_TYPES = {
    "r": "TABLES",
    "S": "SEQUENCES",
    "f": "FUNCTIONS",
    "T": "TYPES",
    "n": "SCHEMAS",
}

_OBJECT_KEYWORDS = {
    "table": "TABLE",
    "sequence": "SEQUENCE",
    "function": "ROUTINE",
    "procedure": "ROUTINE",
}


def revoke_objects(
    role: str,
    kind: str,
    objects: sql.Composable,
    acting: str,
    *,
    managed: bool,
) -> Statement:
    """`REVOKE ALL` on tables, sequences, or routines, run as their owner `acting`."""
    keyword = _OBJECT_KEYWORDS[kind]
    return acting_as(
        acting,
        sql.SQL("REVOKE ALL ON {} {} FROM {}").format(
            sql.SQL(keyword), objects, identifier(role)
        ),
        f"revoke {role} on {kind}s of {acting}",
        managed=managed,
    )


def revoke_columns(
    role: str,
    table: tuple[str, str],
    columns: Sequence[str],
    acting: str,
    *,
    managed: bool,
) -> Statement:
    """`REVOKE ALL` on some of a table's columns, run as their grantor `acting`.

    A table-level `REVOKE` fails for a grantor with only column privileges.
    """
    schema, name = table
    return acting_as(
        acting,
        sql.SQL("REVOKE ALL ({}) ON TABLE {} FROM {}").format(
            identifiers(columns), sql.Identifier(schema, name), identifier(role)
        ),
        f"revoke {role} on columns of {schema}.{name}",
        managed=managed,
    )


def revoke_schema(role: str, schema: str, acting: str, *, managed: bool) -> Statement:
    """`REVOKE ALL ON SCHEMA`, run as the schema's owner `acting`."""
    return acting_as(
        acting,
        sql.SQL("REVOKE ALL ON SCHEMA {} FROM {}").format(
            identifier(schema), identifier(role)
        ),
        f"revoke {role} on schema {schema}",
        managed=managed,
    )


def revoke_defaults(
    role: str, owner: str, schema: str | None, object_type: str, *, managed: bool
) -> Statement:
    """Remove `role` from `owner`'s default privileges on one object type."""
    prefix = sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {}").format(identifier(owner))
    if schema:
        prefix = sql.SQL("{} IN SCHEMA {}").format(prefix, identifier(schema))
    keyword = _DEFAULT_OBJECT_TYPES[object_type]
    return acting_as(
        owner,
        sql.SQL("{} REVOKE ALL ON {} FROM {}").format(
            prefix, sql.SQL(keyword), identifier(role)
        ),
        f"revoke {role} from {owner}'s default privileges on {keyword.lower()}",
        managed=managed,
    )


def revoke_connect(
    database: str, role: str, acting: str, *, managed: bool
) -> Statement:
    """`REVOKE ALL ON DATABASE`, run as the database's owner `acting`."""
    return acting_as(
        acting,
        sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(
            identifier(database), identifier(role)
        ),
        f"revoke {role} on database {database}",
        managed=managed,
    )


def restore_statements(names: Names, admin: str) -> list[Statement]:
    """The teardown `finally`: restore connections, then give the owner back.

    Order matters: once `SET` is revoked, the admin can no longer act as the
    owner to restore connections.
    """
    return [
        allow_connections(names, allowed=True),
        revoke_owner_from_admin(names, admin),
    ]
