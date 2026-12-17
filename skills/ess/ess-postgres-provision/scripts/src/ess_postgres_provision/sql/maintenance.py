"""Statements for Connection 1, held open on the `postgres` database."""

from __future__ import annotations

from collections.abc import Mapping

from psycopg import sql

from ..naming import Names
from ..scope import Scope
from . import Runner, Statement, acting_as, identifier, identifiers, password_clause

_ROLE_ATTRIBUTES = sql.SQL(
    "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT"
)


def role_statements(
    names: Names,
    scope: Scope,
    verifiers: Mapping[str, str],
    run_id: str,
    admin: str,
) -> list[Statement]:
    """The single transaction that creates the selected roles with their markers.

    Args:
        names: The derived names.
        scope: What the run acts on.
        verifiers: SCRAM verifier per role kind.
        run_id: The run ID stamped into every marker.
        admin: The provisioning role.
    """
    statements: list[Statement] = []
    for kind in scope.kinds:
        role = names.role(kind)
        sent, shown = password_clause(verifiers[kind])
        create = sql.SQL("CREATE ROLE {} {} {}")
        statements.append(
            Statement(
                Runner.ADMIN,
                create.format(identifier(role), _ROLE_ATTRIBUTES, sent),
                f"create role {role}",
                display=create.format(identifier(role), _ROLE_ATTRIBUTES, shown),
            )
        )
        statements.append(
            Statement(
                Runner.ADMIN,
                sql.SQL("COMMENT ON ROLE {} IS {}").format(
                    identifier(role), sql.Literal(names.marker(run_id))
                ),
                f"mark role {role}",
            )
        )
    statements.extend(membership_statements(names, scope, admin))
    return statements


def membership_statements(names: Names, scope: Scope, admin: str) -> list[Statement]:
    """The memberships each mode needs.

    MANAGED: the owner joins migrations, and the admin may `SET ROLE` to the
    owner. UNMANAGED: migrations may `SET ROLE` to the table owner but does
    not inherit it, so a migration tool that forgets to switch fails loudly
    instead of creating tables the app cannot use.

    Every option is stated so `INHERIT` and `NOINHERIT` roles get the same grant.
    """
    statements: list[Statement] = []
    if not scope.managed:
        if "migrations" in scope.kinds:
            statements.append(
                Statement(
                    Runner.ADMIN,
                    sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
                        identifier(scope.table_owners[0]),
                        identifier(names.migrations),
                    ),
                    "grant table owner to migrations",
                )
            )
        return statements
    if "migrations" in scope.kinds:
        statements.append(
            Statement(
                Runner.ADMIN,
                sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET TRUE").format(
                    identifier(names.migrations), identifier(names.owner)
                ),
                "grant migrations to owner",
            )
        )
    statements.append(grant_owner_to_admin(names, admin))
    return statements


def grant_owner_to_admin(names: Names, admin: str) -> Statement:
    """Let the admin `SET ROLE` to the owner without inheriting its privileges."""
    return Statement(
        Runner.ADMIN,
        sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
            identifier(names.owner), identifier(admin)
        ),
        "grant owner to admin",
    )


def create_database_statement(names: Names) -> Statement:
    """`CREATE DATABASE` from `template0`, which is never modified."""
    return Statement(
        Runner.ADMIN,
        sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0").format(
            identifier(names.database), identifier(names.owner)
        ),
        f"create database {names.database}",
    )


def connect_statements(names: Names, scope: Scope, admin: str) -> list[Statement]:
    """Grant `CONNECT` to the selected roles; close it to `PUBLIC` on a new database.

    In a managed database the admin is granted `CONNECT` too, first, so later
    connections can always open the database. An unmanaged database keeps its
    own `CONNECT` settings; preflight checked the admin can already connect.
    """
    grantees = list(names.roles_of(scope.kinds))
    if scope.managed:
        grantees.append(admin)
    statements = [
        acting_as(
            scope.database_owner,
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                identifier(names.database), identifiers(grantees)
            ),
            "grant connect",
            managed=scope.managed,
        )
    ]
    if not scope.database_exists:
        statements.append(
            Statement(
                Runner.OWNER,
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                    identifier(names.database)
                ),
                "revoke connect from public",
            )
        )
    return statements


def revoke_owner_from_admin(names: Names, admin: str) -> Statement:
    """Give the owner role back, so the admin can manage it but not become it."""
    return Statement(
        Runner.ADMIN,
        sql.SQL("REVOKE {} FROM {}").format(identifier(names.owner), identifier(admin)),
        "revoke owner from admin",
    )
