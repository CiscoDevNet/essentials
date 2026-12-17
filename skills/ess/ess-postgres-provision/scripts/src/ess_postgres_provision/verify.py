"""Check the catalog, and optionally each role's login, against the design.

Neither a missing `FOR ROLE` nor a per-schema function revoke raises an
error, so a run that exits 0 proves nothing until these checks pass.

Checks cover the selected role kinds only. In an unmanaged database, the
database's own settings are listed for review instead of failing the run.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import NamedTuple

import psycopg

from .connection import MAINTENANCE_DATABASE, Connector
from .exceptions import PreflightError, VerificationError
from .naming import ROLE_KINDS, Names, ordered_kinds
from .options import VerifyOptions
from .scope import (
    TABLE_RELKINDS,
    Inspector,
    Mode,
    RoleState,
    Scope,
    classify,
    default_kinds,
    inspect_database,
    inspect_roles,
    managed_scope,
    quoted_search_path,
    schema_objects,
    unmanaged_scope,
)
from .sql import catalog

_SYSTEM_SCHEMAS = ["pg_catalog", "information_schema"]


@dataclass(frozen=True)
class Check:
    """One row of the verification table.

    Attributes:
        name: What was checked.
        passed: Whether it matched.
        detail: What was found, when it did not match or is worth noting.
        informational: Listed for review; never fails the run.
    """

    name: str
    passed: bool
    detail: str = ""
    informational: bool = False


def failures(checks: list[Check]) -> list[Check]:
    """The checks that fail the run."""
    return [check for check in checks if not check.passed and not check.informational]


def require_passed(checks: list[Check]) -> None:
    """Raise if any non-informational check failed.

    Raises:
        VerificationError: Naming each failed check.
    """
    failed = failures(checks)
    if failed:
        listed = "; ".join(f"{check.name}: {check.detail}" for check in failed)
        msg = f"Verification failed: {listed}"
        raise VerificationError(msg)


def render_table(checks: list[Check]) -> str:
    """The verification table, one check per line."""
    width = max(len(check.name) for check in checks) + 2
    lines = [f"{'Check':<{width}}Result", f"{'-' * (width - 2):<{width}}------"]
    for check in checks:
        if check.informational and not (check.passed and not check.detail):
            result = "info"
        else:
            result = "pass" if check.passed else "FAIL"
        detail = f"  {check.detail}" if check.detail else ""
        lines.append(f"{check.name:<{width}}{result}{detail}")
    return "\n".join(lines)


type _Runner = Callable[[psycopg.Connection, Names, Scope, VerifyOptions], list[Check]]


def verify(connector: Connector, names: Names, options: VerifyOptions) -> list[Check]:
    """The `verify` subcommand: every catalog check, as the admin.

    A database whose connections are blocked, as an interrupted teardown
    leaves it, still gets the checks that read shared catalogs.

    Raises:
        VerificationError: The database does not exist, or no selected role
            belongs in it.
        PreflightError: An unmanaged database's table owners are missing
            or incomplete.
    """
    with connector.connect(MAINTENANCE_DATABASE) as maintenance:
        database = inspect_database(maintenance, names)
        if database is None:
            msg = f"Database {names.database} does not exist."
            raise VerificationError(msg)
        roles = inspect_roles(maintenance, names)
        mode = classify(names, database, roles)
        kinds = _verify_kinds(names, mode, roles, options)
        if not database.allow_connections:
            scope = _blocked_scope(names, mode, kinds, database.owner, options)
            checks = _run_checks(maintenance, names, scope, options, _SHARED_CHECKS)
            checks.append(
                Check(
                    "per-database checks",
                    passed=False,
                    detail="skipped: connections are blocked; rerun teardown to finish",
                )
            )
            return checks
        if mode is Mode.MANAGED:
            scope = managed_scope(names, kinds, database_exists=True)
        else:
            scope = unmanaged_scope(
                Inspector(maintenance, connector, connector.target.admin_user),
                names,
                kinds,
                tuple(dict.fromkeys(options.table_owners)),
                database,
            )
    with connector.connect(names.database) as conn:
        return verify_catalog(conn, names, scope, options)


def _verify_kinds(
    names: Names, mode: Mode, roles: Mapping[str, RoleState], options: VerifyOptions
) -> tuple[str, ...]:
    if options.kinds is None:
        kinds = default_kinds(mode, roles)
    else:
        kinds = ordered_kinds(options.kinds)
    if mode is Mode.UNMANAGED and "owner" in kinds:
        msg = (
            f"Database {names.database} was not created by ess-postgres-provision, "
            "so it has no owner role to verify. Pass --role with migrations, app, "
            "or reader."
        )
        raise VerificationError(msg)
    if not kinds:
        msg = f"No roles for {names.base!r} exist in {names.database}."
        raise VerificationError(msg)
    return kinds


def _blocked_scope(
    names: Names,
    mode: Mode,
    kinds: tuple[str, ...],
    database_owner: str,
    options: VerifyOptions,
) -> Scope:
    if mode is Mode.MANAGED:
        return managed_scope(names, kinds, database_exists=True)
    return Scope(
        mode=mode,
        kinds=kinds,
        database_exists=True,
        database_owner=database_owner,
        schema_owner="",
        table_owners=tuple(options.table_owners),
    )


def verify_catalog(
    conn: psycopg.Connection, names: Names, scope: Scope, options: VerifyOptions
) -> list[Check]:
    """Every catalog check, run as the admin on a connection to the database."""
    return _run_checks(conn, names, scope, options, [*_SHARED_CHECKS, *_LOCAL_CHECKS])


def _run_checks(
    conn: psycopg.Connection,
    names: Names,
    scope: Scope,
    options: VerifyOptions,
    runners: list[_Runner],
) -> list[Check]:
    checks: list[Check] = []
    for runner in runners:
        checks.extend(runner(conn, names, scope, options))
    return checks


def verify_logins(
    connector: Connector,
    names: Names,
    passwords: Mapping[str, str],
    options: VerifyOptions,
) -> list[Check]:
    """Log in as each role with its new password and read its session settings."""
    checks: list[Check] = []
    for kind, password in passwords.items():
        role = names.role(kind)
        name = f"{role} logs in"
        try:
            conn = connector.connect_as(role, password, names.database)
        except PreflightError as exc:
            checks.append(Check(name, passed=False, detail=str(exc)))
            continue
        with conn:
            row = conn.execute(catalog.SESSION_SETTINGS).fetchone()
            expected_path = quoted_search_path(conn, names)
        problems: list[str] = []
        if row.role != role:
            problems.append(f"connected as {row.role}")
        if row.search_path != expected_path:
            problems.append(f"search_path is {row.search_path!r}")
        if kind == "reader" and options.reader_read_only and row.read_only != "on":
            problems.append("default_transaction_read_only is off")
        checks.append(Check(name, passed=not problems, detail="; ".join(problems)))
    return checks


# === Roles ===


def _subject(names: Names, scope: Scope) -> str:
    """`all four` for the default run, otherwise the selected roles."""
    if scope.kinds == ROLE_KINDS:
        return "all four"
    return ", ".join(names.roles_of(scope.kinds))


def _check_roles(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    states = [
        state
        for kind, state in inspect_roles(conn, names).items()
        if kind in scope.kinds
    ]
    present = {state.name for state in states}
    missing = [role for role in names.roles_of(scope.kinds) if role not in present]
    no_login = [state.name for state in states if not state.can_login]
    attributes = [state.name for state in states if state.cluster_attributes]
    unmarked = [state.name for state in states if state.marker is None]
    elsewhere = [
        f"{state.name} ({state.marker.database})"
        for state in states
        if state.marker and state.marker.database != names.database
    ]
    subject = "all four roles" if scope.kinds == ROLE_KINDS else _subject(names, scope)
    verb = "exists" if len(scope.kinds) == 1 else "exist"
    return [
        Check(
            f"{subject} {verb} and can log in",
            passed=not missing and not no_login,
            detail=_join("missing", missing) + _join("no LOGIN", no_login),
        ),
        Check(
            "no role has a cluster attribute",
            passed=not attributes,
            detail=_join("has one", attributes),
        ),
        Check(
            "every role carries this base's marker",
            passed=not unmarked,
            detail=_join("unmarked", unmarked),
        ),
        Check(
            f"every marker names database {names.database}",
            passed=not elsewhere,
            detail=_join("marked for another database", elsewhere),
        ),
    ]


def _check_memberships(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    roles = list(names.roles_of(scope.kinds))
    rows = conn.execute(catalog.MEMBERSHIPS, {"roles": roles}).fetchall()
    expected, label = _expected_membership(names, scope)
    unexpected = [
        row
        for row in rows
        if not (expected is not None and expected(row))
        and not (scope.managed and _is_owner_in_migrations(row, names))
        and not _is_admin_only_grant(row, names)
    ]
    detail = "; ".join(
        f"{row.member} in {row.role} (admin {row.admin_option}, "
        f"inherit {row.inherit_option}, set {row.set_option})"
        for row in unexpected
    )
    has_expected = expected is None or any(expected(row) for row in rows)
    if not has_expected:
        detail = f"missing: {label}" + (f"; {detail}" if detail else "")
    if expected is not None:
        name = f"memberships: {label}, nothing else"
    elif scope.managed and "owner" in scope.kinds:
        name = "memberships: owner in migrations at most, nothing else"
    else:
        name = "memberships: none beyond the admin's"
    return [Check(name, passed=has_expected and not unexpected, detail=detail)]


def _expected_membership(
    names: Names, scope: Scope
) -> tuple[Callable[[NamedTuple], bool] | None, str]:
    """The one membership the design requires for these kinds, and its label.

    A managed owner-in-migrations membership is allowed whenever it appears,
    so checking the owner alone passes; it is required only with migrations.
    """
    if "migrations" not in scope.kinds:
        return None, ""
    if scope.managed:
        return (lambda row: _is_owner_in_migrations(row, names)), "owner in migrations"
    table_owner = scope.table_owners[0] if scope.table_owners else ""
    return (
        lambda row: _is_migrations_switch(row, names, table_owner),
        f"migrations may switch to {table_owner}",
    )


def _is_owner_in_migrations(row: NamedTuple, names: Names) -> bool:
    """The managed membership: owner in migrations, with INHERIT and SET."""
    return (
        row.role == names.migrations
        and row.member == names.owner
        and not row.admin_option
        and row.inherit_option
        and row.set_option
    )


def _is_migrations_switch(row: NamedTuple, names: Names, table_owner: str) -> bool:
    """The unmanaged membership: migrations in the table owner, with SET only."""
    return (
        row.role == table_owner
        and row.member == names.migrations
        and not row.admin_option
        and not row.inherit_option
        and row.set_option
    )


def _is_admin_only_grant(row: NamedTuple, names: Names) -> bool:
    """A `CREATEROLE` admin's automatic grant: it can manage the role, not become it."""
    return (
        row.role in names.roles
        and row.member not in names.roles
        and row.admin_option
        and not (row.inherit_option or row.set_option)
    )


# === Database and schema ===


def _check_database(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    database = inspect_database(conn, names)
    if database is None:
        return [Check("database exists", passed=False, detail="missing")]
    owner = database.owner
    if not scope.managed:
        return [
            Check(
                "database owner (unmanaged)",
                passed=True,
                detail=f"owned by {owner}",
                informational=True,
            ),
            Check(
                "PUBLIC CONNECT (unmanaged)",
                passed=not database.public_connect,
                detail="PUBLIC can connect" if database.public_connect else "",
                informational=True,
            ),
            Check(
                "connections allowed",
                passed=database.allow_connections,
                detail="" if database.allow_connections else "datallowconn is false",
            ),
            _check_connect(conn, names, scope),
        ]
    return [
        Check(
            "database owned by the owner role",
            passed=owner == names.owner,
            detail="" if owner == names.owner else f"owned by {owner}",
        ),
        Check(
            "PUBLIC has no CONNECT; connections allowed",
            passed=not database.public_connect and database.allow_connections,
            detail=("PUBLIC can connect; " if database.public_connect else "")
            + ("" if database.allow_connections else "datallowconn is false"),
        ),
        _check_connect(conn, names, scope),
    ]


def _check_connect(conn: psycopg.Connection, names: Names, scope: Scope) -> Check:
    """Each role holds `CONNECT` in its own name, as `create` grants it.

    `CONNECT` through `PUBLIC` or a group does not count: it lasts only until
    that grant is revoked.
    """
    roles = list(names.roles_of(scope.kinds))
    name = f"CONNECT granted to {_subject(names, scope)} by name"
    missing = _missing_roles(conn, names, roles)
    if missing:
        return Check(name, passed=False, detail=_cannot_check(missing))
    rows = conn.execute(
        catalog.CONNECT_GRANTEES, {"database": names.database, "roles": roles}
    ).fetchall()
    granted = {row.rolname for row in rows}
    refused = [role for role in roles if role not in granted]
    return Check(name, passed=not refused, detail=_join("no CONNECT", refused))


def _check_schema_owner(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    row = conn.execute(catalog.SCHEMA_OWNER, {"schema": names.schema}).fetchone()
    owner = row.owner if row else None
    if not scope.managed:
        return [
            Check(
                "schema owner (unmanaged)",
                passed=owner is not None,
                detail=f"owned by {owner}" if owner else "missing",
                informational=owner is not None,
            )
        ]
    detail = (
        "" if owner == names.owner else (f"owned by {owner}" if owner else "missing")
    )
    return [Check("schema owned by the owner role", owner == names.owner, detail)]


def _check_schema_privileges(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    required: list[tuple[str, str, str, bool]] = []
    no_create: list[tuple[str, str, str, bool]] = []
    if scope.managed:
        if "migrations" in scope.kinds:
            required.append((names.migrations, names.schema, "USAGE", True))
            required.append((names.migrations, names.schema, "CREATE", True))
        for kind in scope.grantees:
            required.append((names.role(kind), names.schema, "USAGE", True))
            required.append((names.role(kind), names.schema, "CREATE", False))
        required.extend(
            (names.role(kind), "public", "CREATE", False)
            for kind in scope.kinds
            if kind != "owner"
        )
    else:
        for kind in scope.grantees:
            required.append((names.role(kind), names.schema, "USAGE", True))
            no_create.extend(
                (names.role(kind), schema, "CREATE", False)
                for schema in dict.fromkeys([names.schema, "public"])
            )
    if not required:
        return []
    everything = [*required, *no_create]
    missing = [
        *_missing_roles(conn, names, [role for role, *_ in everything]),
        *_missing_schemas(conn, [schema for _, schema, *_ in everything]),
    ]
    if missing:
        return [Check("schema privileges", passed=False, detail=_cannot_check(missing))]
    checks = [
        Check(
            "schema privileges",
            passed=not (wrong := _wrong_privileges(conn, required)),
            detail="; ".join(wrong),
        )
    ]
    if no_create:
        extra = _wrong_privileges(conn, no_create)
        checks.append(
            Check(
                "no CREATE for app or reader (unmanaged)",
                passed=not extra,
                detail="; ".join(extra),
                informational=True,
            )
        )
    return checks


def _wrong_privileges(
    conn: psycopg.Connection, expected: list[tuple[str, str, str, bool]]
) -> list[str]:
    wrong: list[str] = []
    for role, schema, privilege, should_have in expected:
        row = conn.execute(
            catalog.SCHEMA_PRIVILEGE,
            {"role": role, "schema": schema, "privilege": privilege},
        ).fetchone()
        if row.held != should_have:
            verb = "lacks" if should_have else "has"
            wrong.append(f"{role} {verb} {privilege} on {schema}")
    return wrong


def _check_role_settings(
    conn: psycopg.Connection, names: Names, scope: Scope, options: VerifyOptions
) -> list[Check]:
    expected_path = f"search_path={quoted_search_path(conn, names)}"
    roles = list(names.roles_of(scope.kinds))
    rows = conn.execute(
        catalog.ROLE_SETTINGS, {"database": names.database, "roles": roles}
    ).fetchall()
    settings = {row.rolname: set(row.setconfig or []) for row in rows}
    missing = [role for role in roles if expected_path not in settings.get(role, set())]
    checks = [
        Check(
            f"search_path set for {_subject(names, scope)}, in this database",
            passed=not missing,
            detail=_join("missing", missing),
        )
    ]
    if options.reader_read_only and "reader" in scope.kinds:
        read_only = "default_transaction_read_only=on" in settings.get(
            names.reader, set()
        )
        checks.append(
            Check(
                "reader defaults to read-only",
                passed=read_only,
                detail="" if read_only else "default_transaction_read_only is not on",
            )
        )
    return checks


# === Default privileges ===


def _check_default_privileges(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    check_global = scope.managed and "migrations" in scope.kinds
    if not scope.grantees and not check_global:
        return []
    checks: list[Check] = []
    for owner in scope.table_owners:
        problems = _default_privilege_problems(conn, names, scope, owner, check_global)
        name = (
            "default privileges for migrations' objects"
            if scope.managed
            else f"default privileges for {owner}'s objects"
        )
        checks.append(Check(name, not problems, "; ".join(problems)))
    return checks


def _default_privilege_problems(
    conn: psycopg.Connection,
    names: Names,
    scope: Scope,
    owner: str,
    check_global: bool,
) -> list[str]:
    """Compare the default privileges `owner` grants to our roles.

    In a managed database, grants to any role outside this base count too;
    in an unmanaged one, only grants to the selected roles are compared.
    """
    ours = set(names.roles_of(scope.grantees))

    def relevant(grantee: str) -> bool:
        if grantee == owner:
            return False
        return grantee in ours or (scope.managed and grantee not in names.roles)

    rows = conn.execute(catalog.DEFAULT_PRIVILEGES, {"role": owner}).fetchall()
    present: set[tuple[str, str]] = set()
    actual: dict[tuple[str, str], dict[str, set[str]]] = {}
    for row in rows:
        key = (row.schema_name, row.object_type)
        present.add(key)
        if relevant(row.grantee):
            grants = actual.setdefault(key, {})
            grants.setdefault(row.grantee, set()).add(row.privilege_type)
    expected: dict[tuple[str, str], dict[str, set[str]]] = {}
    if "app" in scope.kinds:
        expected.setdefault((names.schema, "r"), {})[names.app] = {
            "SELECT",
            "INSERT",
            "UPDATE",
            "DELETE",
        }
        expected[(names.schema, "S")] = {names.app: {"USAGE", "SELECT"}}
        expected[(names.schema, "f")] = {names.app: {"EXECUTE"}}
    if "reader" in scope.kinds:
        expected.setdefault((names.schema, "r"), {})[names.reader] = {"SELECT"}
    problems: list[str] = []
    if check_global and ("", "f") not in present:
        problems.append(
            "no global function row: the PUBLIC revoke may have been written "
            "with IN SCHEMA"
        )
    for key in sorted(set(actual) | set(expected)):
        if actual.get(key, {}) != expected.get(key, {}):
            label = f"{key[0] or 'global'}/{key[1]}"
            problems.append(
                f"{label}: found {actual.get(key)}, expected {expected.get(key)}"
            )
    return problems


# === Extensions, tables, and functions ===


def _check_extensions(
    conn: psycopg.Connection, _names: Names, _scope: Scope, options: VerifyOptions
) -> list[Check]:
    if not options.extensions:
        return []
    rows = conn.execute(
        catalog.INSTALLED_EXTENSIONS, {"names": list(options.extensions)}
    ).fetchall()
    installed = {row.extname for row in rows}
    missing = [name for name in options.extensions if name not in installed]
    return [
        Check("requested extensions installed", not missing, _join("missing", missing))
    ]


_FORBIDDEN_TABLE_PRIVILEGES = {
    "reader": ("reader cannot write any table", "INSERT, UPDATE, DELETE, TRUNCATE"),
    "app": ("app cannot truncate any table", "TRUNCATE"),
}

_REQUIRED_TABLE_PRIVILEGES = {
    "reader": ("reader can read every table", ("can_select",)),
    "app": (
        "app can read and write every table",
        ("can_select", "can_insert", "can_update", "can_delete"),
    ),
}


def _check_tables(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    checks: list[Check] = []
    for kind in ("reader", "app"):
        if kind not in scope.kinds:
            continue
        role = names.role(kind)
        forbidden_name, privileges = _FORBIDDEN_TABLE_PRIVILEGES[kind]
        required_name, columns = _REQUIRED_TABLE_PRIVILEGES[kind]
        missing = _missing_roles(conn, names, [role])
        if missing:
            detail = _cannot_check(missing)
            checks.append(Check(forbidden_name, False, detail))
            checks.append(Check(required_name, False, detail))
            continue
        rows = conn.execute(
            catalog.TABLES_WITH_PRIVILEGE,
            {
                "role": role,
                "schema": names.schema,
                "relkinds": TABLE_RELKINDS,
                "privileges": privileges,
            },
        ).fetchall()
        forbidden = [row.relation for row in rows]
        access = conn.execute(
            catalog.TABLE_ACCESS,
            {"role": role, "schema": names.schema, "relkinds": TABLE_RELKINDS},
        ).fetchall()
        lacking = sorted(
            row.relation
            for row in access
            if not all(getattr(row, column) for column in columns)
        )
        checks.extend(
            [
                Check(forbidden_name, not forbidden, _join("writable", forbidden)),
                Check(required_name, not lacking, _join("lacks access", lacking)),
            ]
        )
    return checks


def _check_migrations_owns_nothing(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    """An unmanaged migrations login acts only as the table owner."""
    if scope.managed or "migrations" not in scope.kinds:
        return []
    owned = [
        obj.name
        for obj in schema_objects(conn, names.schema)
        if obj.owner == names.migrations
    ]
    return [
        Check(
            f"migrations owns nothing in {names.schema}",
            passed=not owned,
            detail=_join("owns", owned)
            + ("set Django's assume_role to the table owner" if owned else ""),
        )
    ]


def _check_functions(
    conn: psycopg.Connection, names: Names, scope: Scope, _: VerifyOptions
) -> list[Check]:
    public_rows = conn.execute(
        catalog.PUBLIC_EXECUTABLE_FUNCTIONS, {"schema": names.schema}
    ).fetchall()
    definer_rows = (
        []
        if "reader" not in scope.kinds or _missing_roles(conn, names, [names.reader])
        else conn.execute(
            catalog.DEFINER_FUNCTIONS_EXECUTABLE_BY,
            {"system_schemas": _SYSTEM_SCHEMAS, "role": names.reader},
        ).fetchall()
    )
    public = [row.signature for row in public_rows]
    definers = [row.signature for row in definer_rows]
    checks = [
        Check(
            f"no function in {names.schema} executable by PUBLIC"
            + ("" if scope.managed else " (unmanaged)"),
            not public,
            _join("executable", public),
            informational=not scope.managed,
        )
    ]
    if definers:
        checks.append(
            Check(
                "SECURITY DEFINER functions the reader can run",
                passed=True,
                detail=", ".join(definers),
                informational=True,
            )
        )
    return checks


def _join(label: str, items: list[str]) -> str:
    return f"{label}: {', '.join(items)}. " if items else ""


def _missing_roles(
    conn: psycopg.Connection, names: Names, roles: list[str]
) -> list[str]:
    """The roles that do not exist; privilege functions raise on them."""
    present = {state.name for state in inspect_roles(conn, names).values()}
    return [role for role in dict.fromkeys(roles) if role not in present]


def _missing_schemas(conn: psycopg.Connection, schemas: list[str]) -> list[str]:
    """The schemas that do not exist; privilege functions raise on them."""
    wanted = list(dict.fromkeys(schemas))
    rows = conn.execute(catalog.EXISTING_SCHEMAS, {"schemas": wanted}).fetchall()
    present = {row.nspname for row in rows}
    return [f"schema {schema}" for schema in wanted if schema not in present]


def _cannot_check(missing: list[str]) -> str:
    return f"skipped: {', '.join(missing)} missing"


# Shared catalogs read the same from any database; the rest need the target one.
_SHARED_CHECKS: list[_Runner] = [
    _check_roles,
    _check_memberships,
    _check_database,
    _check_role_settings,
]
_LOCAL_CHECKS: list[_Runner] = [
    _check_schema_owner,
    _check_schema_privileges,
    _check_default_privileges,
    _check_extensions,
    _check_tables,
    _check_migrations_owns_nothing,
    _check_functions,
]
