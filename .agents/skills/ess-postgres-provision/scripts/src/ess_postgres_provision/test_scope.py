"""Which mode a run is in, which roles it may add, and what it refuses."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from ess_postgres_provision.conftest import (
    ADMIN,
    FakeConnector,
    FakeServer,
    role_rows,
    row,
)
from ess_postgres_provision.exceptions import PreflightError
from ess_postgres_provision.naming import (
    ROLE_KINDS,
    Marker,
    Names,
    derive_names,
    with_existing,
)
from ess_postgres_provision.scope import (
    DatabaseState,
    Inspector,
    Mode,
    RoleState,
    SchemaObject,
    Scope,
    classify,
    default_kinds,
    resolve_create_scope,
)
from ess_postgres_provision.sql import catalog

_BILLING = derive_names("billing")
_LEGACY = with_existing(derive_names("myapp"), "legacy", "public")


def _roles(names: Names, *kinds: str, marked: bool = True) -> dict[str, RoleState]:
    marker = Marker("0" * 32, names.database) if marked else None
    return {kind: RoleState(kind, names.role(kind), True, (), marker) for kind in kinds}


def _database_state(owner: str) -> DatabaseState:
    return DatabaseState(16384, owner, allow_connections=True, public_connect=True)


@pytest.mark.parametrize(
    ("database", "roles", "mode"),
    [
        (None, {}, Mode.MANAGED),
        (_database_state("billing_owner"), _roles(_BILLING, "owner"), Mode.MANAGED),
        (_database_state("legacy_owner"), _roles(_BILLING, "owner"), Mode.UNMANAGED),
        (
            _database_state("billing_owner"),
            _roles(_BILLING, "owner", marked=False),
            Mode.UNMANAGED,
        ),
        (_database_state("billing_owner"), {}, Mode.UNMANAGED),
    ],
    ids=["missing", "ours", "someone else's", "unmarked owner", "no owner role"],
)
def test_classify(
    database: DatabaseState | None, roles: dict[str, RoleState], mode: Mode
) -> None:
    assert classify(_BILLING, database, roles) is mode


def test_default_kinds_are_all_four_or_the_roles_already_added() -> None:
    added = _roles(_LEGACY, "reader")

    assert default_kinds(Mode.MANAGED, {}) == ROLE_KINDS
    assert default_kinds(Mode.UNMANAGED, added) == ("reader",)


# === A scripted catalog ===

# What the admin may do with one role: (superuser, set, admin).
type _Access = tuple[bool, bool, bool]


@dataclass(frozen=True)
class _FakeCatalog:
    """What the catalog reports, which `server` turns into scripted responses.

    Attributes:
        database_owner: The database's owner, or None when it does not exist.
        roles: `ROLES` rows for the derived roles that exist.
        schema_owner: The schema's owner, or None when it does not exist.
        objects: The schema's tables, sequences, and routines.
        access: What the admin may do with each role, by name.
        can_connect: Whether the admin holds `CONNECT` on the database.
        superusers: Superuser roles the table owner can reach.
    """

    database_owner: str | None = None
    roles: Sequence[Any] = ()
    schema_owner: str | None = "pg_database_owner"
    objects: Sequence[SchemaObject] = ()
    access: Mapping[str, _Access] = field(default_factory=dict)
    can_connect: bool = True
    superusers: Sequence[str] = ()

    def server(self) -> FakeServer:
        """A server that answers every catalog query scope resolution sends."""
        database_rows = (
            []
            if self.database_owner is None
            else [
                row(
                    oid=16384,
                    owner=self.database_owner,
                    datallowconn=True,
                    public_connect=True,
                )
            ]
        )
        return FakeServer(
            responses={
                catalog.DATABASE: database_rows,
                catalog.ROLES: list(self.roles),
                catalog.DATABASE_PRIVILEGE: [row(held=self.can_connect)],
                catalog.SCHEMA_OWNER: (
                    [] if self.schema_owner is None else [row(owner=self.schema_owner)]
                ),
                catalog.SCHEMA_OBJECTS: [
                    row(owner=o.owner, kind=o.kind, name=o.name, arguments=o.arguments)
                    for o in self.objects
                ],
                catalog.ROLE_ACCESS: self._answer_role_access,
                catalog.SUPERUSER_REACH: [row(rolname=n) for n in self.superusers],
            }
        )

    def _answer_role_access(self, params: dict[str, Any] | None) -> list[Any]:
        asked = (params or {}).get("roles", [])
        return [
            row(rolname=name, rolsuper=su, can_set=can_set, can_admin=can_admin)
            for name, (su, can_set, can_admin) in self.access.items()
            if name in asked
        ]


def _resolve(
    server: FakeServer,
    names: Names,
    kinds: Sequence[str],
    table_owners: Sequence[str] = (),
) -> Scope:
    inspector = Inspector(server.connect("postgres"), FakeConnector(server), ADMIN)
    return resolve_create_scope(inspector, names, kinds, table_owners)


_ORDERS = SchemaObject("legacy_django", "table", "orders")
_CAN_SET: _Access = (False, True, False)
_CAN_ADMIN: _Access = (False, True, True)
_LEGACY_ACCESS = {"legacy_owner": _CAN_SET, "legacy_django": _CAN_SET}

_BILLING_CATALOG = _FakeCatalog(
    database_owner="billing_owner",
    roles=tuple(role_rows("billing")[:2]),
    access={"billing_owner": _CAN_ADMIN},
)
_LEGACY_CATALOG = _FakeCatalog(
    database_owner="legacy_owner", objects=(_ORDERS,), access=_LEGACY_ACCESS
)
_LEGACY_MIGRATABLE = replace(
    _LEGACY_CATALOG, access={**_LEGACY_ACCESS, "legacy_django": _CAN_ADMIN}
)


# === Managed ===


def test_reader_added_to_a_managed_database_reads_its_existing_objects() -> None:
    invoice = SchemaObject("billing_migrations", "table", "invoice")
    server = replace(_BILLING_CATALOG, objects=(invoice,)).server()

    scope = _resolve(server, _BILLING, ["reader"])

    assert scope.mode is Mode.MANAGED
    assert scope.kinds == ("reader",)
    assert scope.database_exists
    assert scope.objects == (invoice,)


@pytest.mark.parametrize(
    ("database", "existing", "kinds", "message"),
    [
        (None, 0, ["migrations"], "created only together with the owner role"),
        (None, 0, ["owner", "app"], "need billing_migrations"),
        ("billing_owner", 1, ["reader"], "need billing_migrations"),
        (
            "billing_owner",
            2,
            ["owner"],
            "Already exists: database billing, role billing_owner",
        ),
        ("billing_owner", 3, ["app"], r"Already exists: role billing_app\."),
        (None, 3, ["owner", "migrations"], "Already exists: role billing_owner"),
    ],
    ids=[
        "migrations without owner",
        "app without migrations",
        "reader without migrations",
        "owner on an existing database",
        "existing role",
        "role left by an earlier run",
    ],
)
def test_managed_refusals(
    database: str | None, existing: int, kinds: list[str], message: str
) -> None:
    server = replace(
        _BILLING_CATALOG,
        database_owner=database,
        roles=tuple(role_rows("billing")[:existing]),
    ).server()

    with pytest.raises(PreflightError, match=message):
        _resolve(server, _BILLING, kinds)


# The command lines a refusal prints, for the FakeConnector's default target.
_BILLING_TEARDOWN = (
    "ess-postgres-provision teardown billing --host localhost --port 5432 "
    f"--admin-user {ADMIN}"
)
_LEGACY_TEARDOWN = (
    "ess-postgres-provision teardown myapp --host localhost --port 5432 "
    f"--admin-user {ADMIN}"
)


@pytest.mark.parametrize(
    ("fake_catalog", "names", "kinds", "message"),
    [
        (
            replace(_BILLING_CATALOG, roles=tuple(role_rows("billing")[:3])),
            _BILLING,
            ["app"],
            f"Already exists: role billing_app. create never reuses an existing "
            f"database or role. Run `{_BILLING_TEARDOWN} --role app` first; it drops "
            "only those roles, then rerun create.",
        ),
        (
            replace(_BILLING_CATALOG, roles=tuple(role_rows("billing")[:2])),
            _BILLING,
            ["migrations"],
            f"Already exists: role billing_migrations. create never reuses an existing "
            f"database or role. Run `{_BILLING_TEARDOWN}` first; it drops database "
            "billing and every role of billing, then rerun create.",
        ),
        (
            replace(
                _BILLING_CATALOG,
                database_owner=None,
                roles=tuple(role_rows("billing")[:1]),
            ),
            _BILLING,
            ["owner"],
            "Already exists: role billing_owner. create never reuses an existing "
            f"database or role. Run `{_BILLING_TEARDOWN}` first; it drops every role "
            "of billing, then rerun create.",
        ),
        (
            replace(
                _LEGACY_CATALOG, roles=tuple(role_rows("myapp", database="legacy")[2:3])
            ),
            _LEGACY,
            ["app"],
            "Already exists: role myapp_app. create never reuses an existing database "
            f"or role. Run `{_LEGACY_TEARDOWN} --database legacy --role app` first; it "
            "drops only those roles, then rerun create.",
        ),
        (
            replace(
                _LEGACY_CATALOG, roles=tuple(role_rows("myapp", database="legacy")[:1])
            ),
            _LEGACY,
            ["owner"],
            "Already exists: role myapp_owner. create never reuses an existing "
            "database or role. myapp_owner goes only with its database, which this "
            "tool did not create, so teardown cannot remove it. Use another base name, "
            "or remove it by hand.",
        ),
    ],
    ids=[
        "managed app",
        "managed migrations",
        "no database",
        "unmanaged app",
        "unmanaged owner",
    ],
)
def test_refusals_name_the_teardown_that_clears_them(
    fake_catalog: _FakeCatalog, names: Names, kinds: list[str], message: str
) -> None:
    with pytest.raises(PreflightError) as raised:
        _resolve(fake_catalog.server(), names, kinds)

    assert str(raised.value) == message


@pytest.mark.parametrize(
    ("database", "names", "owners"),
    [
        (None, with_existing(_BILLING, None, "public"), ()),
        ("billing_owner", _BILLING, ("billing_django",)),
    ],
    ids=["new database", "managed database"],
)
def test_existing_database_flags_are_refused_in_managed_mode(
    database: str | None, names: Names, owners: tuple[str, ...]
) -> None:
    server = _FakeCatalog(
        database_owner=database, roles=tuple(role_rows("billing")[:2])
    ).server()

    with pytest.raises(PreflightError, match="--database, --schema, and"):
        _resolve(server, names, ["reader"], owners)


def test_managed_objects_owned_by_another_role_are_refused() -> None:
    audit = SchemaObject("someone", "table", "audit")
    server = replace(_BILLING_CATALOG, objects=(audit,)).server()

    with pytest.raises(PreflightError, match="owned by someone"):
        _resolve(server, _BILLING, ["reader"])


# === Unmanaged ===


def test_reader_added_to_an_unmanaged_database() -> None:
    server = _LEGACY_CATALOG.server()

    scope = _resolve(server, _LEGACY, ["reader"], ["legacy_django"])

    assert scope == Scope(
        mode=Mode.UNMANAGED,
        kinds=("reader",),
        database_exists=True,
        database_owner="legacy_owner",
        schema_owner="legacy_owner",
        table_owners=("legacy_django",),
        objects=(_ORDERS,),
    )


def test_unmanaged_migrations_needs_admin_option_on_the_table_owner() -> None:
    server = _LEGACY_MIGRATABLE.server()

    scope = _resolve(server, _LEGACY, ["migrations"], ["legacy_django"])
    (reach,) = [e for e in server.log if e.text == catalog.SUPERUSER_REACH]

    assert scope.kinds == ("migrations",)
    assert reach.params is not None
    assert reach.params["role"] == "legacy_django"
    assert "pg_execute_server_program" in reach.params["equivalents"]


@pytest.mark.parametrize(
    ("kinds", "owners", "fake", "message"),
    [
        (["owner"], ["legacy_django"], _LEGACY_CATALOG, "owner role cannot be added"),
        (
            ["reader"],
            [],
            _LEGACY_CATALOG,
            r"--table-owner is required.*legacy_django own",
        ),
        (
            ["reader"],
            ["legacy_etl"],
            _LEGACY_CATALOG,
            "owned by legacy_django, which --table",
        ),
        (
            ["reader"],
            ["legacy_django", "ghost"],
            _LEGACY_CATALOG,
            "--table-owner names ghost, which does not exist",
        ),
        (
            ["reader"],
            ["legacy_django"],
            replace(
                _LEGACY_CATALOG,
                access={**_LEGACY_ACCESS, "legacy_django": (False, False, False)},
            ),
            "able to SET ROLE to legacy_django to grant on their objects",
        ),
        (
            ["migrations"],
            ["legacy_django"],
            _LEGACY_CATALOG,
            "WITH ADMIN TRUE, SET FALSE, INHERIT FALSE",
        ),
        (
            ["migrations"],
            ["legacy_django"],
            replace(_LEGACY_MIGRATABLE, superusers=("legacy_django",)),
            "legacy_django is a superuser",
        ),
        (
            ["migrations"],
            ["legacy_django"],
            replace(_LEGACY_MIGRATABLE, superusers=("postgres", "rds_superuser")),
            "legacy_django can become or inherits from postgres, rds_superuser",
        ),
        (
            ["migrations"],
            ["legacy_django", "legacy_etl"],
            replace(
                _LEGACY_CATALOG, access={**_LEGACY_ACCESS, "legacy_etl": _CAN_ADMIN}
            ),
            "exactly one --table-owner",
        ),
        (
            ["reader"],
            ["legacy_django"],
            replace(_LEGACY_CATALOG, can_connect=False),
            "cannot connect",
        ),
        (
            ["reader"],
            ["legacy_django"],
            replace(_LEGACY_CATALOG, schema_owner=None),
            "Pass --schema",
        ),
        (
            ["reader"],
            ["legacy_django"],
            replace(
                _LEGACY_CATALOG, roles=(role_rows("myapp")[2]._replace(marker=""),)
            ),
            "myapp_app exists but was not created",
        ),
    ],
    ids=[
        "owner",
        "no table owner",
        "unlisted table owner",
        "missing table owner",
        "cannot set to table owner",
        "migrations without admin option",
        "superuser table owner",
        "table owner reaches a superuser",
        "two owners for migrations",
        "no connect",
        "missing schema",
        "unmarked role",
    ],
)
def test_unmanaged_refusals(
    kinds: list[str], owners: list[str], fake: _FakeCatalog, message: str
) -> None:
    server = fake.server()

    with pytest.raises(PreflightError, match=message):
        _resolve(server, _LEGACY, kinds, owners)

    assert server.writes() == []


@pytest.mark.parametrize(
    ("fake", "names", "owners"),
    [
        (
            replace(_LEGACY_CATALOG, roles=(role_rows("myapp", database="shop")[2],)),
            _LEGACY,
            ["legacy_django"],
        ),
        (
            _FakeCatalog(roles=(role_rows("myapp", database="shop")[3],)),
            derive_names("myapp"),
            [],
        ),
    ],
    ids=["unmanaged database", "new database"],
)
def test_create_keeps_a_base_name_to_one_database(
    fake: _FakeCatalog, names: Names, owners: list[str]
) -> None:
    server = fake.server()
    kinds = ["reader"] if owners else ["owner"]

    with pytest.raises(
        PreflightError,
        match=(
            "myapp_(app|reader) was created for database shop. A base name serves "
            f"one database; use another base name for {names.database}."
        ),
    ):
        _resolve(server, names, kinds, owners)

    assert server.writes() == []
