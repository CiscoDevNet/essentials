"""Statements for Connection 2, opened on the new database."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from psycopg import sql

from ..naming import Names
from ..scope import SchemaObject, Scope
from . import Runner, Statement, acting_as, catalog, identifier, identifiers

DEFAULT_IDLE_IN_TRANSACTION_TIMEOUT = "60s"
DEFAULT_STATEMENT_TIMEOUT = "5min"


@dataclass(frozen=True)
class Extension:
    """An extension to create, and whether the owner may create it.

    Attributes:
        name: The extension name.
        trusted: Trusted extensions run under `SET ROLE` to the owner;
            untrusted ones run as the admin.
    """

    name: str
    trusted: bool


@dataclass(frozen=True)
class ReaderGuards:
    """Per-database defaults set on the reader role.

    Attributes:
        read_only: Set `default_transaction_read_only = on`.
        idle_in_transaction_timeout: `idle_in_transaction_session_timeout`,
            or None to leave it unset.
        statement_timeout: `statement_timeout`, or None to leave it unset.
    """

    read_only: bool = True
    idle_in_transaction_timeout: str | None = DEFAULT_IDLE_IN_TRANSACTION_TIMEOUT
    statement_timeout: str | None = DEFAULT_STATEMENT_TIMEOUT

    def settings(self) -> list[tuple[str, str]]:
        """The `(name, value)` pairs to set, in order."""
        pairs: list[tuple[str, str]] = []
        if self.read_only:
            pairs.append(("default_transaction_read_only", "on"))
        if self.idle_in_transaction_timeout:
            pairs.append(
                (
                    "idle_in_transaction_session_timeout",
                    self.idle_in_transaction_timeout,
                )
            )
        if self.statement_timeout:
            pairs.append(("statement_timeout", self.statement_timeout))
        return pairs


def database_statements(
    names: Names,
    scope: Scope,
    extensions: Sequence[Extension],
    guards: ReaderGuards,
) -> list[Statement]:
    """Everything Connection 2 runs, in order.

    A new database also gets its schema, extensions, and closed `public`.
    An existing one gets grants on the objects it already holds instead.
    """
    statements: list[Statement] = []
    if not scope.database_exists:
        statements.extend(schema_statements(names))
        statements.extend(extension_statements(names, extensions))
    statements.extend(schema_grant_statements(names, scope))
    statements.extend(search_path_statements(names, scope))
    statements.extend(default_privilege_statements(names, scope))
    if scope.database_exists:
        statements.extend(existing_object_grant_statements(names, scope))
    statements.extend(reader_guard_statements(names, scope, guards))
    return statements


def schema_statements(names: Names) -> list[Statement]:
    """Create the dedicated schema; close `public` to `PUBLIC` if it is open."""
    return [
        Statement(
            Runner.OWNER,
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                identifier(names.schema), identifier(names.owner)
            ),
            f"create schema {names.schema}",
        ),
        Statement(
            Runner.OWNER,
            sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC"),
            "revoke create on public",
            only_if=sql.SQL(catalog.PUBLIC_HOLDS_CREATE_ON_PUBLIC),
        ),
    ]


def extension_statements(
    names: Names, extensions: Sequence[Extension]
) -> list[Statement]:
    """`CREATE EXTENSION ... SCHEMA public` for each requested extension."""
    return [
        Statement(
            Runner.OWNER if extension.trusted else Runner.ADMIN,
            sql.SQL("CREATE EXTENSION IF NOT EXISTS {} SCHEMA public").format(
                identifier(extension.name)
            ),
            f"create extension {extension.name} in {names.database}",
        )
        for extension in extensions
    ]


def schema_grant_statements(names: Names, scope: Scope) -> list[Statement]:
    """Migrations may create in a managed schema; app and reader may only use it.

    In an unmanaged database, migrations gets nothing here: it acts only by
    switching to the table owner.
    """
    schema = identifier(names.schema)
    statements: list[Statement] = []
    if scope.managed and "migrations" in scope.kinds:
        statements.append(
            Statement(
                Runner.OWNER,
                sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(
                    schema, identifier(names.migrations)
                ),
                "grant schema to migrations",
            )
        )
    if scope.grantees:
        statements.append(
            acting_as(
                scope.schema_owner,
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    schema, identifiers(names.roles_of(scope.grantees))
                ),
                f"grant schema usage to {' and '.join(scope.grantees)}",
                managed=scope.managed,
            )
        )
    return statements


def search_path_statements(names: Names, scope: Scope) -> list[Statement]:
    """Point every selected role at the schema, in this database only."""
    path = (
        sql.SQL("public")
        if names.schema == "public"
        else sql.SQL("{}, public").format(identifier(names.schema))
    )
    return [
        Statement(
            Runner.ADMIN,
            sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = {}").format(
                identifier(role), identifier(names.database), path
            ),
            f"set search_path for {role}",
        )
        for role in names.roles_of(scope.kinds)
    ]


def default_privilege_statements(names: Names, scope: Scope) -> list[Statement]:
    """Grants on objects each table owner creates later.

    The function revoke has no `IN SCHEMA` on purpose: per-schema default
    privileges only add to the global ones, so a per-schema revoke does
    nothing. It comes with a managed migrations role; an unmanaged database
    keeps its own function settings.
    """
    app = identifier(names.app)
    reader = identifier(names.reader)
    revoke_functions = scope.managed and "migrations" in scope.kinds
    statements: list[Statement] = []
    for owner in scope.table_owners:
        for_owner = sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {}").format(
            identifier(owner)
        )
        in_schema = sql.SQL("{} IN SCHEMA {}").format(
            for_owner, identifier(names.schema)
        )
        clauses = [
            (
                "app" in scope.kinds,
                in_schema,
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}").format(
                    app
                ),
                "app tables",
            ),
            (
                "reader" in scope.kinds,
                in_schema,
                sql.SQL("GRANT SELECT ON TABLES TO {}").format(reader),
                "reader tables",
            ),
            (
                "app" in scope.kinds,
                in_schema,
                sql.SQL("GRANT USAGE, SELECT ON SEQUENCES TO {}").format(app),
                "app sequences",
            ),
            (
                revoke_functions,
                for_owner,
                sql.SQL("REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"),
                "functions from public",
            ),
            (
                "app" in scope.kinds,
                in_schema,
                sql.SQL("GRANT EXECUTE ON FUNCTIONS TO {}").format(app),
                "app functions",
            ),
        ]
        suffix = f" for {owner}" if len(scope.table_owners) > 1 else ""
        statements.extend(
            acting_as(
                owner,
                sql.SQL("{} {}").format(prefix, clause),
                f"default privileges: {label}{suffix}",
                managed=scope.managed,
            )
            for wanted, prefix, clause, label in clauses
            if wanted
        )
    return statements


_EXISTING_GRANTS = {
    "app": (
        ("table", "SELECT, INSERT, UPDATE, DELETE", "TABLE"),
        ("sequence", "USAGE, SELECT", "SEQUENCE"),
        ("function", "EXECUTE", "ROUTINE"),
        ("procedure", "EXECUTE", "ROUTINE"),
    ),
    "reader": (("table", "SELECT", "TABLE"),),
}


def existing_object_grant_statements(names: Names, scope: Scope) -> list[Statement]:
    """Grant app and reader the same access to objects that already exist.

    Each owner grants on its own objects, named one by one: `ON ALL TABLES
    IN SCHEMA` fails on any table another role or an extension owns.
    """
    statements: list[Statement] = []
    for kind in scope.grantees:
        grantee = names.role(kind)
        for object_kind, privileges, keyword in _EXISTING_GRANTS[kind]:
            for owner in dict.fromkeys(obj.owner for obj in scope.objects):
                objects = [
                    obj
                    for obj in scope.objects
                    if obj.owner == owner and obj.kind == object_kind
                ]
                if not objects:
                    continue
                statements.append(
                    acting_as(
                        owner,
                        sql.SQL("GRANT {} ON {} {} TO {}").format(
                            sql.SQL(privileges),
                            sql.SQL(keyword),
                            object_list(names.schema, objects),
                            identifier(grantee),
                        ),
                        f"grant {grantee} on existing {object_kind}s of {owner}",
                        managed=scope.managed,
                    )
                )
    return statements


def object_list(schema: str, objects: Sequence[SchemaObject]) -> sql.Composed:
    """Schema-qualified names; routines carry their identity arguments."""
    return sql.SQL(", ").join(object_name(schema, obj) for obj in objects)


def object_name(schema: str, obj: SchemaObject) -> sql.Composable:
    """One schema-qualified name, with a routine's identity arguments."""
    name = sql.Identifier(schema, obj.name)
    if obj.arguments is None:
        return name
    # The arguments are PostgreSQL's own pg_get_function_identity_arguments output.
    return sql.SQL("{}({})").format(name, sql.SQL(obj.arguments))


def reader_guard_statements(
    names: Names, scope: Scope, guards: ReaderGuards
) -> list[Statement]:
    """Per-database defaults on the reader, when it is selected."""
    if "reader" not in scope.kinds:
        return []
    return [
        Statement(
            Runner.ADMIN,
            sql.SQL("ALTER ROLE {} IN DATABASE {} SET {} = {}").format(
                identifier(names.reader),
                identifier(names.database),
                identifier(setting),
                sql.Literal(value),
            ),
            f"set {setting} for {names.reader}",
        )
        for setting, value in guards.settings()
    ]
