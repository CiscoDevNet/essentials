"""`teardown --role`: drop individual roles and leave the database alone.

`DROP ROLE` fails while a role holds any privilege, and `DROP OWNED` needs
the role's own privileges, which a `CREATEROLE` admin does not hold. So each
privilege the catalog records is revoked explicitly, as the role that granted
it, before the drop: a `REVOKE` removes only the issuing role's own grants.
`DROP ROLE` itself removes the role's memberships and per-database settings.
Everything runs in one transaction, so a failure leaves every role as it was.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

import psycopg
from psycopg import sql

from .connection import MAINTENANCE_DATABASE, Connector, ssl_description
from .exceptions import PreflightError
from .interrupts import sigterm_raises
from .naming import ROLE_KINDS, Names, ordered_kinds
from .preflight import acquire_lock, admin_facts, header, require_version
from .scope import (
    DatabaseState,
    Inspector,
    Mode,
    RoleState,
    classify,
    inspect_database,
    inspect_roles,
    require_admin_option,
    require_can_set,
    require_marked,
    role_access,
)
from .sql import Phase, Statement, catalog, render, run_phase
from .sql.lifecycle import (
    drop_roles,
    revoke_columns,
    revoke_connect,
    revoke_defaults,
    revoke_objects,
    revoke_schema,
)
from .sql.maintenance import grant_owner_to_admin, revoke_owner_from_admin
from .ui import Ui

_DATABASE_OWNER_ROLE = "pg_database_owner"


@dataclass
class _Removal:
    """The statements that remove the selected roles, by kind."""

    in_database: list[Statement] = field(default_factory=list)
    database_level: list[Statement] = field(default_factory=list)
    drops: list[Statement] = field(default_factory=list)
    needs_owner: bool = False

    def phase(self, names: Names, admin: str) -> Phase:
        """Every statement, in one transaction on one connection.

        Database privileges, role grants, and `DROP ROLE` change cluster-wide
        catalogs, so they run from the target database as well. A role with
        nothing granted inside it is removed from the maintenance database.
        """
        before = [grant_owner_to_admin(names, admin)] if self.needs_owner else []
        after = [revoke_owner_from_admin(names, admin)] if self.needs_owner else []
        return Phase(
            names.database if self.in_database else MAINTENANCE_DATABASE,
            [*before, *self.in_database, *self.database_level, *after, *self.drops],
            transaction=True,
        )


def remove_roles(
    connector: Connector, names: Names, kinds: Sequence[str], ui: Ui
) -> list[str]:
    """Revoke every privilege the selected roles hold, then drop them.

    Returns:
        One line per role dropped; empty for a dry run or when none exists.

    Raises:
        PreflightError: The owner, or a managed migrations role, was selected;
            a role owns objects or holds privileges elsewhere; or the admin
            cannot act as an object's owner.
        ProvisioningError: A revoke or drop failed.
    """
    selected = ordered_kinds(kinds)
    target = connector.target
    with connector.connect(MAINTENANCE_DATABASE) as maintenance:
        acquire_lock(maintenance, names)
        facts = admin_facts(maintenance, ssl_description(maintenance))
        require_version(facts)
        roles = inspect_roles(maintenance, names)
        database = inspect_database(maintenance, names)
        mode = classify(names, database, roles)
        _require_removable(names, selected, mode, database)
        present = {kind: roles[kind] for kind in selected if kind in roles}
        if not present:
            listed = ", ".join(names.roles_of(selected))
            ui.note(f"Nothing to do: {listed} does not exist.")
            return []
        require_marked(names, present.values())
        inspector = Inspector(maintenance, connector, facts.user)
        removal = _Planner(inspector, names, mode, database).plan(present)
        dropped = [state.name for state in present.values()]
        ui.note(
            header(
                target,
                facts,
                names.base,
                [("Will drop:", _will_drop(names, dropped, database))],
            )
        )
        phase = removal.phase(names, facts.user)
        if ui.dry_run:
            ui.echo(render([phase], names.owner, facts.user))
            return []
        ui.confirm(f"Drop {', '.join(dropped)} on {target.display}?")
        with sigterm_raises():
            _run(connector, maintenance, phase, names.owner)
    return [f"role {role}" for role in dropped]


def _require_removable(
    names: Names, kinds: Sequence[str], mode: Mode, database: DatabaseState | None
) -> None:
    if "owner" in kinds:
        msg = (
            f"{names.owner} goes only with its database. Run teardown "
            f"{names.base} without --role to drop the database and every role."
        )
        raise PreflightError(msg)
    if mode is Mode.MANAGED and database is not None and "migrations" in kinds:
        msg = (
            f"{names.migrations} owns the tables in {names.database}, so it goes "
            f"only with the database. Run teardown {names.base} without --role."
        )
        raise PreflightError(msg)


@dataclass
class _Planner:
    """Builds the revokes and drops, refusing what revokes cannot clear."""

    inspector: Inspector
    names: Names
    mode: Mode
    database: DatabaseState | None
    removal: _Removal = field(default_factory=_Removal)
    acting_roles: list[str] = field(default_factory=list)
    acts_as_migrations: bool = False

    def plan(self, present: Mapping[str, RoleState]) -> _Removal:
        """Every statement that removes `present`, in order."""
        conn = self.inspector.conn
        rows = conn.execute(
            catalog.ROLE_DEPENDENCIES,
            {"roles": [state.name for state in present.values()]},
        ).fetchall()
        dependencies: dict[str, list[NamedTuple]] = defaultdict(list)
        for row in rows:
            dependencies[row.rolname].append(row)
        order = [present[kind].name for kind in reversed(ROLE_KINDS) if kind in present]
        for role in order:
            self._revoke_all(role, dependencies[role])
        self.removal.drops = drop_roles(order)
        admin = self.inspector.admin
        if self.removal.needs_owner:
            require_admin_option(conn, admin, self.names.owner, admin)
        if self.acts_as_migrations:
            _require_migrations_reachable(conn, self.names)
        if self.acting_roles:
            require_can_set(
                admin,
                self.acting_roles,
                role_access(conn, self.acting_roles),
                "to revoke privileges on their objects",
            )
        return self.removal

    def acting(self, grantor: str) -> tuple[str, bool]:
        """Whom to act as for `grantor`'s grants, and whether that is the owner role.

        A `REVOKE` run as a member of the grantor may count as that member's
        own, so it runs as the grantor exactly. In a managed database the admin
        reaches migrations through the owner it is granted for the run.
        """
        database = self.database
        role = (
            database.owner if database and grantor == _DATABASE_OWNER_ROLE else grantor
        )
        managed = self.mode is Mode.MANAGED and role in {
            self.names.owner,
            self.names.migrations,
        }
        if managed:
            self.removal.needs_owner = True
            self.acts_as_migrations |= role == self.names.migrations
        else:
            self.acting_roles.append(role)
        return role, managed and role == self.names.owner

    def _revoke_all(self, role: str, rows: Sequence[NamedTuple]) -> None:
        database = self.database
        if database is None:
            if rows:
                raise PreflightError(_outside_message(self.names, role))
            return
        connect, inside = _classify_dependencies(self.names, role, rows, database)
        if inside:
            granted = _granted_objects(
                self.inspector.connector, self.names, role, database, inside
            )
            self.removal.in_database.extend(_revokes(role, granted, self.acting))
        if connect:
            rows = self.inspector.conn.execute(
                catalog.DATABASE_GRANTORS,
                {"database": self.names.database, "role": role},
            ).fetchall()
            for grantor in [row.grantor for row in rows] or [database.owner]:
                actor, as_owner = self.acting(grantor)
                self.removal.database_level.append(
                    revoke_connect(self.names.database, role, actor, managed=as_owner)
                )


def _require_migrations_reachable(conn: psycopg.Connection, names: Names) -> None:
    """The admin can `SET ROLE` to migrations, itself or through the owner.

    `SET ROLE` follows only `SET` grants, so the owner the admin is granted
    for the run must hold `SET` on migrations.

    Raises:
        PreflightError: Neither the admin nor the owner can.
    """
    access = role_access(conn, [names.migrations]).get(names.migrations)
    if access is not None and access.can_set:
        return
    row = conn.execute(
        catalog.ROLE_CAN_SET, {"member": names.owner, "role": names.migrations}
    ).fetchone()
    if row is not None and row.can_set:
        return
    msg = (
        f"Refusing: {names.owner} cannot SET ROLE to {names.migrations}, so the "
        "admin cannot act as it to revoke the privileges it granted. Restore it "
        f"with: GRANT {names.migrations} TO {names.owner} WITH INHERIT TRUE, "
        "SET TRUE."
    )
    raise PreflightError(msg)


def _classify_dependencies(
    names: Names, role: str, rows: Sequence[NamedTuple], database: DatabaseState
) -> tuple[bool, int]:
    """Whether the role holds `CONNECT`, and how many grants it holds inside.

    Raises:
        PreflightError: The role owns objects, or holds privileges outside
            the database.
    """
    owned = [row for row in rows if row.deptype != "a"]
    if owned:
        msg = (
            f"Refusing: {role} owns {len(owned)} object(s) or other dependencies. "
            "Reassign or drop them first. In a database this tool did not "
            "create, objects owned by migrations mean a migration ran without "
            "Django's assume_role."
        )
        raise PreflightError(msg)
    connect = False
    inside = 0
    for row in rows:
        if row.class_name == "pg_database" and row.objid == database.oid:
            connect = True
        elif row.dbid == database.oid:
            inside += 1
        else:
            raise PreflightError(_outside_message(names, role))
    return connect, inside


def _outside_message(names: Names, role: str) -> str:
    return (
        f"Refusing: {role} holds privileges outside {names.database}. Revoke them "
        "first."
    )


class _Granted(NamedTuple):
    kind: str
    schema_name: str | None
    name: str
    arguments: str | None
    column_name: str | None
    owner: str
    grantors: tuple[str, ...]

    @property
    def revokers(self) -> tuple[str, ...]:
        """Whom to revoke as: each grantor, or the owner if none is recorded."""
        return self.grantors or (self.owner,)


def _granted_objects(
    connector: Connector,
    names: Names,
    role: str,
    database: DatabaseState,
    expected: int,
) -> list[_Granted]:
    """The objects in the database the role holds privileges on.

    Raises:
        PreflightError: Connections are blocked, or the role holds privileges
            on objects this tool cannot revoke, such as types or large objects.
    """
    if not database.allow_connections:
        msg = (
            f"Database {names.database} does not allow connections, so the "
            f"privileges {role} holds there cannot be revoked."
        )
        raise PreflightError(msg)
    with connector.connect(names.database) as target:
        rows = target.execute(catalog.ROLE_GRANTED_OBJECTS, {"role": role}).fetchall()
    granted = [
        _Granted(
            row.kind,
            row.schema_name,
            row.name,
            row.arguments,
            row.column_name,
            row.owner,
            tuple(row.grantors),
        )
        for row in rows
    ]
    if len(granted) != expected:
        msg = (
            f"Refusing: {role} holds privileges on objects in {names.database} "
            "other than tables, columns, sequences, routines, schemas, and "
            "default privileges. Revoke them first."
        )
        raise PreflightError(msg)
    return granted


def _revokes(
    role: str,
    granted: Sequence[_Granted],
    acting: Callable[[str], tuple[str, bool]],
) -> list[Statement]:
    """One role's revokes: objects by kind and grantor, columns, schemas, defaults."""
    statements = [
        *_object_revokes(role, granted, acting),
        *_column_revokes(role, granted, acting),
    ]
    for item in granted:
        if item.kind == "schema":
            for grantor in item.revokers:
                actor, as_owner = acting(grantor)
                statements.append(
                    revoke_schema(role, item.name, actor, managed=as_owner)
                )
    for item in granted:
        if item.kind == "default":
            _, as_owner = acting(item.owner)
            statements.append(
                revoke_defaults(
                    role, item.owner, item.schema_name, item.name, managed=as_owner
                )
            )
    return statements


def _object_revokes(
    role: str,
    granted: Sequence[_Granted],
    acting: Callable[[str], tuple[str, bool]],
) -> list[Statement]:
    """One revoke per object kind and grantor, naming every such object."""
    groups: dict[tuple[str, str], list[_Granted]] = defaultdict(list)
    for item in granted:
        if item.kind in ("table", "sequence", "function", "procedure"):
            for grantor in item.revokers:
                groups[(item.kind, grantor)].append(item)
    statements: list[Statement] = []
    for (kind, grantor), items in groups.items():
        actor, as_owner = acting(grantor)
        objects = sql.SQL(", ").join(_qualified(item) for item in items)
        statements.append(revoke_objects(role, kind, objects, actor, managed=as_owner))
    return statements


def _column_revokes(
    role: str,
    granted: Sequence[_Granted],
    acting: Callable[[str], tuple[str, bool]],
) -> list[Statement]:
    """One revoke per grantor and table, naming every column it granted."""
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for item in granted:
        if item.kind == "column":
            for grantor in item.revokers:
                groups[(grantor, str(item.schema_name), item.name)].append(
                    str(item.column_name)
                )
    statements: list[Statement] = []
    for (grantor, schema, table), columns in groups.items():
        actor, as_owner = acting(grantor)
        statements.append(
            revoke_columns(role, (schema, table), columns, actor, managed=as_owner)
        )
    return statements


def _qualified(item: _Granted) -> sql.Composable:
    name = sql.Identifier(str(item.schema_name), item.name)
    if item.arguments is None:
        return name
    # The arguments are PostgreSQL's own pg_get_function_identity_arguments output.
    return sql.SQL("{}({})").format(name, sql.SQL(item.arguments))


def _will_drop(
    names: Names, roles: Sequence[str], database: DatabaseState | None
) -> str:
    listed = ", ".join(roles)
    if database is None:
        return listed
    return f"{listed} (revoking their privileges in {names.database} first)"


def _run(
    connector: Connector, maintenance: psycopg.Connection, phase: Phase, owner: str
) -> None:
    """Run the one transaction, so a failure anywhere leaves everything as it was."""
    if phase.database == MAINTENANCE_DATABASE:
        run_phase(maintenance, phase, owner)
        return
    with connector.connect(phase.database) as conn:
        run_phase(conn, phase, owner)
