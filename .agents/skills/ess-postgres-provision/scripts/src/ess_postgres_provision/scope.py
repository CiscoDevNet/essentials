"""Which roles a run touches, and in which mode.

MANAGED: this tool created the database, or is about to. UNMANAGED: an
existing database it did not create, where it only adds roles and grants
them access, leaving the database's own settings alone.

Nothing here writes. Every refusal raises `PreflightError` (exit 3).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

import psycopg

from .connection import Connector, Target
from .exceptions import PreflightError
from .naming import ROLE_KINDS, Marker, Names, ordered_kinds
from .recovery import recovery_command, role_flags
from .sql import catalog

GRANTEE_KINDS = ("app", "reader")

OBJECT_RELKINDS = ["r", "p", "v", "m", "f", "S"]

TABLE_RELKINDS = ["r", "p", "v", "m", "f"]

# PostgreSQL 15+ gives `public` to this role; the database owner acts for it.
_DATABASE_OWNER_ROLE = "pg_database_owner"

MANAGED_SUPERUSER_ROLES = ["rds_superuser", "azure_pg_admin", "cloudsqlsuperuser"]

# Roles whose privileges amount to a superuser's, whether inherited or SET to.
SUPERUSER_EQUIVALENT_ROLES = [
    *MANAGED_SUPERUSER_ROLES,
    "pg_execute_server_program",
    "pg_read_server_files",
    "pg_write_server_files",
]


class Mode(StrEnum):
    """Whether this tool owns the database."""

    MANAGED = "managed"
    UNMANAGED = "unmanaged"


@dataclass(frozen=True)
class RoleState:
    """One existing derived role, as found in the catalog."""

    kind: str
    name: str
    can_login: bool
    cluster_attributes: tuple[str, ...]
    marker: Marker | None

    @property
    def run_id(self) -> str | None:
        """The run that created the role, or None if it carries no marker."""
        return self.marker.run_id if self.marker else None


@dataclass(frozen=True)
class DatabaseState:
    """The existing database, as found in the catalog."""

    oid: int
    owner: str
    allow_connections: bool
    public_connect: bool


@dataclass(frozen=True)
class SchemaObject:
    """A table, sequence, or routine in the schema, not part of an extension.

    Attributes:
        owner: The role that owns it.
        kind: `table` (any relation but a sequence), `sequence`, `function`,
            or `procedure`.
        name: Its name, without the schema.
        arguments: A routine's identity arguments, as PostgreSQL prints them.
    """

    owner: str
    kind: str
    name: str
    arguments: str | None = None


@dataclass(frozen=True)
class Scope:
    """What one run acts on.

    Attributes:
        mode: MANAGED or UNMANAGED.
        kinds: The selected role kinds, in `ROLE_KINDS` order.
        database_exists: Whether the database existed before the run.
        database_owner: The role that owns, or will own, the database.
        schema_owner: The role that owns, or will own, the schema.
        table_owners: The roles that own, and will create, the schema's tables.
        objects: The schema's existing objects, read when the database
            exists and app or reader is added, so each owner grants on its own.
    """

    mode: Mode
    kinds: tuple[str, ...]
    database_exists: bool
    database_owner: str
    schema_owner: str
    table_owners: tuple[str, ...]
    objects: tuple[SchemaObject, ...] = ()

    @property
    def managed(self) -> bool:
        """Whether this tool owns the database."""
        return self.mode is Mode.MANAGED

    @property
    def grantees(self) -> tuple[str, ...]:
        """The selected kinds that get table grants: app and reader."""
        return tuple(kind for kind in self.kinds if kind in GRANTEE_KINDS)

    @property
    def everything(self) -> bool:
        """The default run: all four roles and a new database."""
        return not self.database_exists and self.kinds == ROLE_KINDS


def managed_scope(
    names: Names, kinds: Iterable[str], *, database_exists: bool
) -> Scope:
    """A MANAGED scope: owner owns the database and schema; migrations, the tables."""
    return Scope(
        mode=Mode.MANAGED,
        kinds=ordered_kinds(kinds),
        database_exists=database_exists,
        database_owner=names.owner,
        schema_owner=names.owner,
        table_owners=(names.migrations,),
    )


# === The catalog ===


def inspect_roles(conn: psycopg.Connection, names: Names) -> dict[str, RoleState]:
    """The derived roles that exist, by kind."""
    rows = conn.execute(catalog.ROLES, {"roles": list(names.roles)}).fetchall()
    found: dict[str, RoleState] = {}
    for row in rows:
        kind = names.kind_of(row.rolname)
        held = {
            "SUPERUSER": row.rolsuper,
            "CREATEDB": row.rolcreatedb,
            "CREATEROLE": row.rolcreaterole,
            "REPLICATION": row.rolreplication,
            "BYPASSRLS": row.rolbypassrls,
        }
        found[kind] = RoleState(
            kind=kind,
            name=row.rolname,
            can_login=row.rolcanlogin,
            cluster_attributes=tuple(name for name, has in held.items() if has),
            marker=names.parse_marker(row.marker),
        )
    return {kind: found[kind] for kind in ROLE_KINDS if kind in found}


def inspect_database(conn: psycopg.Connection, names: Names) -> DatabaseState | None:
    """The database's owner, `datallowconn`, and `PUBLIC` `CONNECT`, or None."""
    row = conn.execute(catalog.DATABASE, {"database": names.database}).fetchone()
    if row is None:
        return None
    return DatabaseState(
        oid=row.oid,
        owner=row.owner,
        allow_connections=row.datallowconn,
        public_connect=row.public_connect,
    )


def classify(
    names: Names, database: DatabaseState | None, roles: Mapping[str, RoleState]
) -> Mode:
    """MANAGED when the database is missing or owned by this base's marked owner."""
    if database is None:
        return Mode.MANAGED
    owner = roles.get("owner")
    if database.owner == names.owner and owner is not None and owner.run_id:
        return Mode.MANAGED
    return Mode.UNMANAGED


def default_kinds(mode: Mode, roles: Mapping[str, RoleState]) -> tuple[str, ...]:
    """All four kinds in MANAGED mode; the derived roles that exist otherwise."""
    if mode is Mode.MANAGED:
        return ROLE_KINDS
    return tuple(kind for kind in roles if kind != "owner")


@dataclass(frozen=True)
class Inspector:
    """Where scope resolution reads from.

    Attributes:
        conn: Connection 1, on the maintenance database.
        connector: Opens a read-only look at an existing database.
        admin: The provisioning role, named in refusals.
    """

    conn: psycopg.Connection
    connector: Connector
    admin: str


# === create ===


def resolve_create_scope(
    inspector: Inspector,
    names: Names,
    kinds: Sequence[str],
    table_owners: Sequence[str],
) -> Scope:
    """Work out the mode from the catalog and check every role can be added.

    Args:
        inspector: Where to read the catalog.
        names: The derived names, with any `--database` or `--schema`.
        kinds: The selected role kinds.
        table_owners: The `--table-owner` roles.

    Raises:
        PreflightError: A selected role exists, a role it needs is missing,
            or the admin cannot make the grants.
    """
    conn = inspector.conn
    selected = ordered_kinds(kinds)
    owners = tuple(dict.fromkeys(table_owners))
    database = inspect_database(conn, names)
    roles = inspect_roles(conn, names)
    _require_one_database(names, roles.values())
    unmanaged = (
        database is not None and classify(names, database, roles) is Mode.UNMANAGED
    )
    _require_new_roles(inspector, names, selected, roles, database)
    if database is not None and unmanaged:
        require_marked(names, roles.values())
        return _unmanaged_create_scope(inspector, names, selected, owners, database)
    if names.overridden or owners:
        raise PreflightError(_managed_flags_message(names, database is None))
    if database is None and "owner" not in selected:
        msg = (
            f"Database {names.database} does not exist, and it is created "
            "only together with the owner role. Add --role owner, or leave "
            "off --role to create everything."
        )
        raise PreflightError(msg)
    require_marked(names, roles.values())
    _require_managed_dependencies(names, selected, roles)
    scope = managed_scope(names, selected, database_exists=database is not None)
    if scope.database_exists:
        require_admin_option(conn, inspector.admin, names.owner, inspector.admin)
        if scope.grantees:
            objects = _managed_objects(inspector.connector, names)
            scope = replace(scope, objects=objects)
    return scope


def _require_one_database(names: Names, roles: Iterable[RoleState]) -> None:
    """A base name's roles all belong to one database, so `create` adds only there.

    Credentials files, `teardown`, and the role names themselves are keyed by
    base name, so a base split across databases could not be told apart.
    """
    elsewhere = [
        f"{state.name} was created for database {state.marker.database}"
        for state in roles
        if state.marker and state.marker.database != names.database
    ]
    if elsewhere:
        msg = (
            f"Refusing: {'; '.join(elsewhere)}. A base name serves one database; "
            f"use another base name for {names.database}."
        )
        raise PreflightError(msg)


@dataclass(frozen=True)
class _Clash:
    """What `create` found already in place, and so what a teardown would clear.

    Attributes:
        conflicts: The role kinds that already exist, in `ROLE_KINDS` order.
        database: The existing database, or None.
        database_listed: Whether `create` would recreate the existing database.
        unmanaged: Whether the existing database is not one this tool created.
    """

    conflicts: tuple[str, ...]
    database: DatabaseState | None
    database_listed: bool
    unmanaged: bool


def _require_new_roles(
    inspector: Inspector,
    names: Names,
    kinds: Sequence[str],
    roles: Mapping[str, RoleState],
    database: DatabaseState | None,
) -> None:
    """`create` never adopts an existing role, or recreates its own database."""
    unmanaged = (
        database is not None and classify(names, database, roles) is Mode.UNMANAGED
    )
    clash = _Clash(
        conflicts=tuple(kind for kind in ROLE_KINDS if kind in kinds and kind in roles),
        database=database,
        database_listed=database is not None and not unmanaged and "owner" in kinds,
        unmanaged=unmanaged,
    )
    found = [f"database {names.database}"] if clash.database_listed else []
    found.extend(f"role {roles[kind].name}" for kind in clash.conflicts)
    if found:
        advice = _clearing_advice(inspector.connector.target, names, clash)
        msg = (
            f"Already exists: {', '.join(found)}. create never reuses an existing "
            f"database or role. {advice}"
        )
        raise PreflightError(msg)


def _clearing_advice(target: Target, names: Names, clash: _Clash) -> str:
    """The `teardown` command that clears the clash, or why teardown cannot.

    Teardown without `--role` drops the database too, so it is the only option
    when the database itself conflicts, or when the owner or a managed
    migrations role does: teardown refuses to remove those alone. Otherwise
    `--role` removes just the conflicting roles.
    """
    if clash.unmanaged and "owner" in clash.conflicts:
        return (
            f"{names.owner} goes only with its database, which this tool did not "
            "create, so teardown cannot remove it. Use another base name, or remove "
            "it by hand."
        )
    whole = not clash.unmanaged and (
        clash.database_listed
        or "owner" in clash.conflicts
        or "migrations" in clash.conflicts
    )
    if whole:
        command = recovery_command("teardown", target, names)
        if clash.database is None:
            effect = f"drops every role of {names.base}"
        else:
            effect = f"drops database {names.database} and every role of {names.base}"
    else:
        command = recovery_command(
            "teardown", target, names, role_flags(clash.conflicts)
        )
        effect = "drops only those roles"
    return f"Run `{command}` first; it {effect}, then rerun create."


def _managed_flags_message(names: Names, database_missing: bool) -> str:
    if database_missing:
        return (
            f"Database {names.database} does not exist. --database, --schema, and "
            "--table-owner name an existing database's own names; leave them off "
            f"to create {names.base}."
        )
    return (
        f"Database {names.database} was created by ess-postgres-provision, so its "
        "schema and table owner come from the base name. Leave off --database, "
        "--schema, and --table-owner."
    )


def require_marked(names: Names, roles: Iterable[RoleState]) -> None:
    """Every existing derived role carries this base's marker, for this database.

    Roles are cluster-wide, and the marker names the database each was
    created for. Each role must also hold no extra powers.

    Raises:
        PreflightError: A role is unmarked, marked for another database, or
            holds a cluster attribute.
    """
    roles = list(roles)
    unmarked = [state.name for state in roles if state.marker is None]
    if unmarked:
        msg = (
            f"Refusing: {', '.join(unmarked)} exists but was not created by "
            "ess-postgres-provision (no marker). Inspect it by hand."
        )
        raise PreflightError(msg)
    elsewhere = [
        state
        for state in roles
        if state.marker and state.marker.database != names.database
    ]
    if elsewhere:
        created_for = "; ".join(
            f"{state.name} for {state.marker.database}"
            for state in elsewhere
            if state.marker
        )
        msg = (
            f"Refusing: not created for database {names.database}: {created_for}. "
            "Pass --database with the database each was created for."
        )
        raise PreflightError(msg)
    elevated = [
        f"{state.name} ({', '.join(state.cluster_attributes)})"
        for state in roles
        if state.cluster_attributes
    ]
    if elevated:
        msg = f"Refusing: {', '.join(elevated)} holds cluster attributes."
        raise PreflightError(msg)


def _require_managed_dependencies(
    names: Names, kinds: Sequence[str], roles: Mapping[str, RoleState]
) -> None:
    """Migrations needs the owner; app and reader need migrations."""
    available = set(kinds) | set(roles)
    if "migrations" in kinds and "owner" not in available:
        msg = (
            f"{names.migrations} needs {names.owner}, which does not exist. "
            "Add --role owner."
        )
        raise PreflightError(msg)
    grantees = [names.role(kind) for kind in kinds if kind in GRANTEE_KINDS]
    if grantees and "migrations" not in available:
        msg = (
            f"{', '.join(grantees)} need {names.migrations}, which does not exist: "
            "their grants are default privileges on the tables migrations "
            "creates. Add --role migrations."
        )
        raise PreflightError(msg)


def _managed_objects(connector: Connector, names: Names) -> tuple[SchemaObject, ...]:
    """The schema's objects, each owned by the owner or migrations.

    Raises:
        PreflightError: Another role owns one, so the owner cannot grant on it.
    """
    with connector.connect(names.database) as target:
        objects = schema_objects(target, names.schema)
    ours = {names.owner, names.migrations}
    others = sorted({obj.owner for obj in objects} - ours)
    if others:
        msg = (
            f"Schema {names.schema} holds objects owned by {', '.join(others)}, "
            f"not {names.migrations}, so the new roles cannot be granted access "
            "to them. Reassign them to the migrations role first."
        )
        raise PreflightError(msg)
    return tuple(objects)


def _unmanaged_create_scope(
    inspector: Inspector,
    names: Names,
    kinds: tuple[str, ...],
    table_owners: tuple[str, ...],
    database: DatabaseState,
) -> Scope:
    if "owner" in kinds:
        msg = (
            f"Database {names.database} was not created by ess-postgres-provision "
            f"(owner: {database.owner}), so the owner role cannot be added: it "
            "would have to take the database over. Pass --role with migrations, "
            "app, or reader."
        )
        raise PreflightError(msg)
    admin = inspector.admin
    scope = unmanaged_scope(inspector, names, kinds, table_owners, database)
    access = role_access(
        inspector.conn, [scope.database_owner, scope.schema_owner, *table_owners]
    )
    if "migrations" in kinds:
        _require_migrations_grantable(inspector.conn, names, admin, scope, access)
    needed = [scope.database_owner]
    if scope.grantees:
        needed.extend([scope.schema_owner, *scope.table_owners])
    require_can_set(admin, needed, access, "to grant on their objects")
    return scope


def unmanaged_scope(
    inspector: Inspector,
    names: Names,
    kinds: tuple[str, ...],
    table_owners: tuple[str, ...],
    database: DatabaseState,
) -> Scope:
    """Read an existing database's schema and check the table owners cover it.

    Raises:
        PreflightError: The admin cannot connect, the schema is missing, a
            table owner is missing or unlisted, or migrations has more than one.
    """
    schema_owner, objects = _read_schema(inspector, names, database)
    _require_table_owners(names, kinds, table_owners, objects)
    access = role_access(inspector.conn, table_owners)
    missing = [owner for owner in table_owners if owner not in access]
    if missing:
        msg = f"--table-owner names {', '.join(missing)}, which does not exist."
        raise PreflightError(msg)
    return Scope(
        mode=Mode.UNMANAGED,
        kinds=kinds,
        database_exists=True,
        database_owner=database.owner,
        schema_owner=(
            database.owner if schema_owner == _DATABASE_OWNER_ROLE else schema_owner
        ),
        table_owners=table_owners,
        objects=tuple(objects),
    )


def _read_schema(
    inspector: Inspector, names: Names, database: DatabaseState
) -> tuple[str, list[SchemaObject]]:
    """The schema's owner and objects, read as the admin."""
    admin = inspector.admin
    if not database.allow_connections:
        msg = f"Database {names.database} does not allow connections."
        raise PreflightError(msg)
    row = inspector.conn.execute(
        catalog.DATABASE_PRIVILEGE, {"role": admin, "database": names.database}
    ).fetchone()
    if not row or not row.held:
        msg = (
            f"{admin} cannot connect to {names.database}. As its owner or a "
            f"superuser, run: GRANT CONNECT ON DATABASE {names.database} TO {admin}"
        )
        raise PreflightError(msg)
    with inspector.connector.connect(names.database) as target:
        schema = target.execute(
            catalog.SCHEMA_OWNER, {"schema": names.schema}
        ).fetchone()
        if schema is None:
            msg = (
                f"Schema {names.schema} does not exist in {names.database}. Pass "
                "--schema with the schema that holds the tables, such as public."
            )
            raise PreflightError(msg)
        return schema.owner, schema_objects(target, names.schema)


def _require_table_owners(
    names: Names,
    kinds: Sequence[str],
    table_owners: Sequence[str],
    objects: Sequence[SchemaObject],
) -> None:
    """`--table-owner` is given when needed and lists every owner in the schema."""
    found = sorted({obj.owner for obj in objects})
    needs_owners = bool(set(kinds) & {"migrations", *GRANTEE_KINDS})
    if needs_owners and not table_owners:
        listed = f" ({', '.join(found)} own objects there now)" if found else ""
        msg = (
            f"--table-owner is required for {names.database}, which "
            "ess-postgres-provision did not create. Name the role that owns, and "
            f"creates, the tables in {names.schema}{listed}."
        )
        raise PreflightError(msg)
    unlisted = [owner for owner in found if owner not in table_owners]
    if unlisted:
        msg = (
            f"Schema {names.schema} holds objects owned by {', '.join(unlisted)}, "
            "which --table-owner does not list. List every role that owns objects "
            "there, so none is missed."
        )
        raise PreflightError(msg)
    if "migrations" in kinds and len(table_owners) != 1:
        msg = (
            "--role migrations needs exactly one --table-owner: the migrations "
            "login switches to that role, and Django's assume_role takes one role."
        )
        raise PreflightError(msg)


def _require_migrations_grantable(
    conn: psycopg.Connection,
    names: Names,
    admin: str,
    scope: Scope,
    access: Mapping[str, RoleAccess],
) -> None:
    table_owner = scope.table_owners[0]
    _require_no_superuser_reach(conn, table_owner)
    if not access[table_owner].can_admin:
        msg = _admin_option_message(admin, table_owner, names.migrations)
        raise PreflightError(msg)


def _require_no_superuser_reach(conn: psycopg.Connection, table_owner: str) -> None:
    """The table owner is no superuser, and cannot become or inherit one.

    `SET ROLE` follows a chain of `SET` grants, so a migrations login that may
    switch to the table owner reaches every role the table owner can: through
    any mix of `SET` grants followed by `INHERIT` grants, and through any role
    it holds `ADMIN OPTION` on, which it can grant to itself.

    Raises:
        PreflightError: Naming the superuser roles within reach.
    """
    rows = conn.execute(
        catalog.SUPERUSER_REACH,
        {"role": table_owner, "equivalents": SUPERUSER_EQUIVALENT_ROLES},
    ).fetchall()
    reached = [row.rolname for row in rows]
    if not reached:
        return
    if reached == [table_owner]:
        detail = f"{table_owner} is a superuser"
    else:
        detail = (
            f"{table_owner} can become or inherits from {', '.join(reached)}, "
            "which act as superusers"
        )
    msg = (
        f"Refusing: {detail}, so a migrations login that can switch to it would "
        "be a superuser too."
    )
    raise PreflightError(msg)


def quoted_search_path(conn: psycopg.Connection, names: Names) -> str:
    """`names.search_path` as PostgreSQL stores and shows it, quoted where needed."""
    if names.schema == "public":
        return "public"
    quoted = conn.execute(catalog.QUOTE_IDENT, {"name": names.schema}).fetchone().quoted
    return f"{quoted}, public"


def schema_objects(conn: psycopg.Connection, schema: str) -> list[SchemaObject]:
    """The schema's tables, sequences, and routines that no extension owns."""
    rows = conn.execute(
        catalog.SCHEMA_OBJECTS, {"schema": schema, "relkinds": OBJECT_RELKINDS}
    ).fetchall()
    return [SchemaObject(row.owner, row.kind, row.name, row.arguments) for row in rows]


# === What the admin can do ===


@dataclass(frozen=True)
class RoleAccess:
    """What the admin may do with one role."""

    superuser: bool
    can_set: bool
    can_admin: bool


def role_access(
    conn: psycopg.Connection, roles: Iterable[str]
) -> dict[str, RoleAccess]:
    """For each existing role: superuser, and whether the admin may SET or grant it."""
    rows = conn.execute(
        catalog.ROLE_ACCESS, {"roles": list(dict.fromkeys(roles))}
    ).fetchall()
    return {
        row.rolname: RoleAccess(row.rolsuper, row.can_set, row.can_admin)
        for row in rows
    }


def require_can_set(
    admin: str, roles: Iterable[str], access: Mapping[str, RoleAccess], why: str
) -> None:
    """The admin may `SET ROLE` to each role.

    Raises:
        PreflightError: Naming each missing grant.
    """
    missing = [
        role
        for role in dict.fromkeys(roles)
        if role not in access or not access[role].can_set
    ]
    if not missing:
        return
    grants = "; ".join(
        f"GRANT {role} TO {admin} WITH SET TRUE, INHERIT FALSE" for role in missing
    )
    msg = (
        f"{admin} must be a superuser, or able to SET ROLE to {', '.join(missing)} "
        f"{why}. As a superuser, run: {grants}"
    )
    raise PreflightError(msg)


def require_admin_option(
    conn: psycopg.Connection, admin: str, role: str, grantee: str
) -> None:
    """The admin may grant `role` to `grantee`.

    Raises:
        PreflightError: The admin is neither a superuser nor holds ADMIN OPTION.
    """
    access = role_access(conn, [role]).get(role)
    if access is None or not access.can_admin:
        raise PreflightError(_admin_option_message(admin, role, grantee))


def _admin_option_message(admin: str, role: str, grantee: str) -> str:
    return (
        f"{admin} cannot grant {role} to {grantee}: that needs SUPERUSER or ADMIN "
        f"OPTION on {role}. As a superuser, run: GRANT {role} TO {admin} WITH "
        "ADMIN TRUE, SET FALSE, INHERIT FALSE"
    )
