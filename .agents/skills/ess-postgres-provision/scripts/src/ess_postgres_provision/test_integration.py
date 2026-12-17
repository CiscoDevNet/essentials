"""The real CLI against a real server.

Skipped unless `ESS_POSTGRES_PROVISION_TEST_DSN` names a superuser connection.
Every test uses a fresh random base name, and cleans up after itself as that
superuser even when it fails. The superuser also creates the non-superuser
provisioners, so their paths run for real.

Local servers usually authenticate with `trust`, so a wrong password still
logs in there; the password tests read the stored verifiers instead.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from click.testing import CliRunner, Result
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from ess_postgres_provision import lifecycle
from ess_postgres_provision.__main__ import main
from ess_postgres_provision.naming import ROLE_KINDS
from ess_postgres_provision.preflight import lock_key
from ess_postgres_provision.sinks import data_directory

_DSN = os.environ.get("ESS_POSTGRES_PROVISION_TEST_DSN", "")

pytestmark = pytest.mark.skipif(
    not _DSN, reason="set ESS_POSTGRES_PROVISION_TEST_DSN to a superuser DSN"
)

_SUPERUSER = "superuser"
_CREATEROLE = "createrole"
_NOINHERIT = "noinherit"
_ADMIN_ATTRIBUTES = {
    _CREATEROLE: "LOGIN NOSUPERUSER CREATEDB CREATEROLE INHERIT",
    _NOINHERIT: "LOGIN NOSUPERUSER CREATEDB CREATEROLE NOINHERIT",
}


def _superuser_connect(dbname: str = "postgres") -> psycopg.Connection:
    return psycopg.connect(_DSN, dbname=dbname, autocommit=True)


@dataclass
class Env:
    """One test's server, provisioner, and base name."""

    su: psycopg.Connection
    host: str
    port: int
    admin: str
    kind: str
    base: str

    def run(self, command: str, *args: str, dry_run: bool = False) -> Result:
        """Invoke the CLI in-process, exactly as an operator would."""
        argv = [
            *(["--dry-run"] if dry_run else []),
            command,
            self.base,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--admin-user",
            self.admin,
            *args,
        ]
        return CliRunner().invoke(main, argv)

    def ok(self, command: str, *args: str) -> Result:
        """Run a command that must succeed."""
        result = self.run(command, *args)
        assert result.exit_code == 0, result.output
        return result

    def credentials_file(self) -> Path:
        """Where `create` wrote this base's credentials."""
        return data_directory(self.host) / f"{self.base}.env"

    def passwords(self, path: Path | None = None) -> dict[str, str]:
        """Each role kind's password, from a credentials file."""
        text = (path or self.credentials_file()).read_text(encoding="utf-8")
        values = dict(
            line.split("=", 1)
            for line in text.splitlines()
            if line and not line.startswith("#")
        )
        return {
            kind: values[f"{self.base}_{kind}_DATABASE_PASSWORD".upper()]
            for kind in ROLE_KINDS
            if f"{self.base}_{kind}_DATABASE_PASSWORD".upper() in values
        }

    def delivered_passwords(self) -> dict[str, str]:
        """Each role kind's password, from the created and every added file."""
        directory = data_directory(self.host)
        paths = [
            path
            for path in [
                self.credentials_file(),
                *sorted(directory.glob(f"{self.base}.added-*.env")),
            ]
            if path.exists()
        ]
        found: dict[str, str] = {}
        for path in paths:
            found.update(self.passwords(path))
        return found

    def connect(self, kind: str, dbname: str | None = None) -> psycopg.Connection:
        """Log in as one of the provisioned roles with its delivered password."""
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=f"{self.base}_{kind}",
            password=self.delivered_passwords()[kind],
            dbname=dbname or self.base,
            autocommit=True,
        )

    def scalar(self, query: str, *params: Any) -> Any:
        """One value, read as the superuser."""
        row = self.su.execute(query, params).fetchone()
        return row[0] if row else None

    def exists(self) -> tuple[bool, list[str]]:
        """Whether the database exists, and which derived roles do."""
        database = self.scalar(
            "SELECT 1 FROM pg_database WHERE datname = %s", self.base
        )
        rows = self.su.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname",
            [[f"{self.base}_{kind}" for kind in ROLE_KINDS]],
        ).fetchall()
        return database is not None, [name for (name,) in rows]

    def verifiers(self) -> dict[str, str]:
        """The stored password hash of each derived role."""
        rows = self.su.execute(
            "SELECT rolname, rolpassword FROM pg_authid WHERE rolname = ANY(%s)",
            [[f"{self.base}_{kind}" for kind in ROLE_KINDS]],
        ).fetchall()
        return dict(rows)


def _drop_everything(su: psycopg.Connection, base: str) -> None:
    su.execute(
        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(base))
    )
    for kind in ROLE_KINDS:
        su.execute(
            sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(f"{base}_{kind}"))
        )


@pytest.fixture(scope="module")
def su() -> Iterator[psycopg.Connection]:
    with _superuser_connect() as conn:
        if not conn.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()[0]:
            pytest.fail("ESS_POSTGRES_PROVISION_TEST_DSN must connect as a superuser")
        yield conn


@pytest.fixture
def admin(
    request: pytest.FixtureRequest,
    su: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[str, str]]:
    """The provisioning role: the DSN's superuser, or a fresh non-superuser."""
    kind = getattr(request, "param", _SUPERUSER)
    dsn_password = conninfo_to_dict(_DSN).get("password")
    if kind == _SUPERUSER:
        if dsn_password:
            monkeypatch.setenv("PGPASSWORD", str(dsn_password))
        yield su.info.user, kind
        return
    name = f"it_prov_{uuid4().hex[:10]}"
    password = uuid4().hex
    su.execute(
        sql.SQL("CREATE ROLE {} {} PASSWORD {}").format(
            sql.Identifier(name),
            sql.SQL(_ADMIN_ATTRIBUTES[kind]),
            sql.Literal(password),
        )
    )
    monkeypatch.setenv("PGPASSWORD", password)
    try:
        yield name, kind
    finally:
        su.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))


@pytest.fixture
def env(su: psycopg.Connection, admin: tuple[str, str]) -> Iterator[Env]:
    base = f"it_{uuid4().hex[:12]}"
    try:
        yield Env(su, su.info.host, su.info.port, admin[0], admin[1], base)
    finally:
        _drop_everything(su, base)


_EVERY_ADMIN = pytest.mark.parametrize(
    "admin", [_SUPERUSER, _CREATEROLE, _NOINHERIT], indirect=True
)
_NON_SUPERUSERS = pytest.mark.parametrize(
    "admin", [_CREATEROLE, _NOINHERIT], indirect=True
)


# === The end-to-end scenario ===


@_EVERY_ADMIN
def test_create_migrate_use_and_teardown(env: Env) -> None:
    env.ok("create", "--yes")
    env.ok("verify")

    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (id serial PRIMARY KEY, name text)")
    with env.connect("app") as conn:
        conn.execute("INSERT INTO widgets (name) VALUES ('first')")
        assert conn.execute("SELECT name FROM widgets").fetchall() == [("first",)]
    with env.connect("reader") as conn:
        assert conn.execute("SELECT count(*) FROM widgets").fetchone() == (1,)
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO widgets (name) VALUES ('second')")
    env.ok("verify")

    if env.kind != _SUPERUSER:
        can_become_owner = env.scalar(
            "SELECT pg_has_role(%s, %s, 'SET')", env.admin, f"{env.base}_owner"
        )
        assert can_become_owner is False

    with env.connect("migrations") as conn:
        conn.execute("DROP TABLE widgets")
    env.ok("teardown", "--yes")

    assert env.exists() == (False, [])


def test_dry_run_creates_nothing(env: Env) -> None:
    result = env.run("create", dry_run=True)

    assert result.exit_code == 0, result.output
    assert "PASSWORD '***'" in result.output
    assert env.exists() == (False, [])
    assert not env.credentials_file().exists()


def test_verify_catches_privileges_granted_after_create(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (id int)")
        conn.execute(f"GRANT UPDATE ON widgets TO {env.base}_reader")
        conn.execute(f"GRANT TRUNCATE ON widgets TO {env.base}_app")

    result = env.run("verify")

    assert result.exit_code == 1
    assert "reader cannot write any table" in result.output
    assert "app cannot truncate any table" in result.output


def test_verify_catches_a_role_without_its_own_connect_grant(env: Env) -> None:
    env.ok("create", "--yes")
    env.su.execute(
        sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
            sql.Identifier(env.base), sql.Identifier(f"{env.base}_reader")
        )
    )

    result = env.run("verify")

    assert result.exit_code == 1
    assert f"no CONNECT: {env.base}_reader" in result.output


def test_verify_does_not_count_connect_through_public(env: Env, legacy: Legacy) -> None:
    env.ok("create", "--yes", *legacy.flags("app", "reader"))
    env.su.execute(
        sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
            sql.Identifier(legacy.database), sql.Identifier(f"{env.base}_reader")
        )
    )
    assert env.scalar(
        "SELECT has_database_privilege('public', %s, 'CONNECT')", legacy.database
    )

    result = env.run("verify", *legacy.flags())

    assert result.exit_code == 1
    assert f"no CONNECT: {env.base}_reader" in result.output


def test_verify_catches_a_table_the_owner_created(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("owner") as conn:
        conn.execute("CREATE TABLE stray (id int)")

    result = env.run("verify")

    assert result.exit_code == 1
    assert f"lacks access: {env.base}.stray" in result.output


def test_verify_the_owner_alone(env: Env) -> None:
    env.ok("create", "--yes")

    result = env.ok("verify", "--role", "owner")

    assert "memberships: owner in migrations at most" in result.output


@pytest.mark.parametrize("missing", ["schema", "reader"])
def test_verify_reports_a_missing_schema_or_role_in_its_table(
    env: Env, missing: str
) -> None:
    env.ok("create", "--yes")
    reader = sql.Identifier(f"{env.base}_reader")
    with _superuser_connect(env.base) as conn:
        if missing == "schema":
            conn.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(env.base))
            )
        else:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(reader))
            conn.execute(sql.SQL("DROP ROLE {}").format(reader))
    absent = f"schema {env.base}" if missing == "schema" else f"{env.base}_reader"

    result = env.run("verify")

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"FAIL  skipped: {absent} missing" in result.output


# === The lock ===


@pytest.mark.parametrize("command", ["create", "rotate", "teardown"])
def test_a_run_in_progress_refuses_every_write(env: Env, command: str) -> None:
    with _superuser_connect() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", [lock_key(env.base)])
        result = env.run(command, "--yes")

    assert result.exit_code == 3
    assert "Another run is provisioning" in result.output


# === Extensions ===


def _require_extension(env: Env, name: str) -> None:
    if (
        env.scalar("SELECT 1 FROM pg_available_extensions WHERE name = %s", name)
        is None
    ):
        pytest.skip(f"{name} is not available on this server")


@pytest.mark.parametrize("admin", [_SUPERUSER, _CREATEROLE], indirect=True)
def test_trusted_extension_installs_for_any_admin(env: Env) -> None:
    _require_extension(env, "pg_trgm")

    env.ok("create", "--yes", "--extension", "pg_trgm")
    env.ok("verify", "--extension", "pg_trgm")


@pytest.mark.parametrize("admin", [_SUPERUSER, _CREATEROLE], indirect=True)
def test_untrusted_extension_needs_a_superuser(env: Env) -> None:
    _require_extension(env, "pageinspect")

    result = env.run("create", "--yes", "--extension", "pageinspect")

    if env.kind == _SUPERUSER:
        assert result.exit_code == 0, result.output
    else:
        assert result.exit_code == 3
        assert "'pageinspect' is not trusted" in result.output
        assert env.exists() == (False, [])


# === Teardown from partial states ===


def test_teardown_drops_roles_left_without_a_database(env: Env) -> None:
    env.ok("create", "--yes")
    env.su.execute(
        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(env.base))
    )

    env.ok("teardown", "--yes")

    assert env.exists() == (False, [])


@_NON_SUPERUSERS
def test_open_session_refuses_and_leaves_the_app_working(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("app"):
        result = env.run("teardown", "--yes")

    assert result.exit_code == 3
    assert "other session(s)" in result.output
    assert env.scalar(
        "SELECT datallowconn FROM pg_database WHERE datname = %s", env.base
    )
    assert (
        env.scalar("SELECT pg_has_role(%s, %s, 'SET')", env.admin, f"{env.base}_owner")
        is False
    )
    with env.connect("app") as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    env.ok("verify")


def test_terminate_sessions_ends_them_and_drops(env: Env) -> None:
    env.ok("create", "--yes")
    held = env.connect("app")

    env.ok("teardown", "--yes", "--terminate-sessions")

    assert env.exists() == (False, [])
    with pytest.raises(psycopg.OperationalError):
        held.execute("SELECT 1")
    held.close()


@_NON_SUPERUSERS
def test_terminate_sessions_needs_signal_backend(env: Env) -> None:
    env.ok("create", "--yes")

    result = env.run("teardown", "--yes", "--terminate-sessions")

    assert result.exit_code == 3
    assert "pg_signal_backend" in result.output


def test_a_login_during_the_drain_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.ok("create", "--yes")
    refused: list[str] = []
    original = lifecycle._Teardown._drain

    def drain_after_trying_to_log_in(self: Any) -> None:
        with pytest.raises(psycopg.OperationalError) as raised:
            env.connect("app").close()
        refused.append(str(raised.value))
        original(self)

    monkeypatch.setattr(lifecycle._Teardown, "_drain", drain_after_trying_to_log_in)

    env.ok("teardown", "--yes")

    assert len(refused) == 1
    assert "not currently accepting connections" in refused[0]


def test_teardown_refuses_a_database_with_data(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (id int)")

    result = env.run("teardown", "--yes")

    assert result.exit_code == 3
    assert f"holds data ({env.base}.widgets)" in result.output
    with env.connect("app") as conn:
        assert conn.execute("SELECT count(*) FROM widgets").fetchone() == (0,)


def _add_config_table(env: Env) -> psycopg.Connection:
    """Give pg_trgm a configuration table, as an extension script would."""
    _require_extension(env, "pg_trgm")
    env.ok("create", "--yes", "--extension", "pg_trgm")
    conn = _superuser_connect(env.base)
    conn.execute("CREATE TABLE public.trgm_settings (builtin boolean)")
    conn.execute("ALTER EXTENSION pg_trgm ADD TABLE public.trgm_settings")
    conn.execute(
        "UPDATE pg_extension SET "
        "extconfig = ARRAY['public.trgm_settings'::regclass::oid], "
        "extcondition = ARRAY['WHERE NOT builtin'] WHERE extname = 'pg_trgm'"
    )
    return conn


def test_teardown_refuses_user_rows_in_an_extension_config_table(env: Env) -> None:
    with _add_config_table(env) as conn:
        conn.execute("INSERT INTO public.trgm_settings VALUES (false)")

    refused = env.run("teardown", "--yes")
    with _superuser_connect(env.base) as conn:
        conn.execute("UPDATE public.trgm_settings SET builtin = true")
    env.ok("teardown", "--yes")

    assert refused.exit_code == 3
    assert "holds data (public.trgm_settings)" in refused.output
    assert env.exists() == (False, [])


@_NON_SUPERUSERS
def test_teardown_refuses_config_rows_hidden_by_row_level_security(env: Env) -> None:
    with _add_config_table(env) as conn:
        conn.execute("ALTER TABLE public.trgm_settings ENABLE ROW LEVEL SECURITY")
        conn.execute("CREATE POLICY hide_all ON public.trgm_settings USING (false)")
        conn.execute("GRANT SELECT ON public.trgm_settings TO PUBLIC")
        conn.execute("INSERT INTO public.trgm_settings VALUES (false)")

    result = env.run("teardown", "--yes")

    assert result.exit_code == 3
    assert "holds data (public.trgm_settings (unreadable))" in result.output
    assert env.exists()[0]


def test_an_unmarked_role_is_never_adopted_or_dropped(env: Env) -> None:
    env.su.execute(
        sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(f"{env.base}_app"))
    )

    created = env.run("create", "--yes")
    torn_down = env.run("teardown", "--yes")

    assert created.exit_code == 3
    assert f"Already exists: role {env.base}_app" in created.output
    assert torn_down.exit_code == 3
    assert "no marker" in torn_down.output
    assert env.exists() == (False, [f"{env.base}_app"])


def test_a_database_owned_by_someone_else_is_refused(env: Env) -> None:
    env.su.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(env.base)))

    result = env.run("teardown", "--yes")

    assert result.exit_code == 3
    assert f"owned by {env.su.info.user}" in result.output
    assert env.exists() == (True, [])


# === The reader's write paths ===


def test_reader_cannot_write_through_a_security_definer_function(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (name text)")
        conn.execute(
            sql.SQL(
                "CREATE FUNCTION add_widget(n text) RETURNS void LANGUAGE sql "
                "SECURITY DEFINER AS $$ INSERT INTO {}.widgets VALUES (n) $$"
            ).format(sql.Identifier(env.base))
        )

    with env.connect("app") as conn:
        conn.execute("SELECT add_widget('from app')")
    with env.connect("reader") as conn:
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT add_widget('from reader')")
    with env.connect("app") as conn:
        assert conn.execute("SELECT name FROM widgets").fetchall() == [("from app",)]
    env.ok("verify")


# === Passwords and settings ===


def test_md5_password_encryption_still_stores_scram(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGOPTIONS", "-c password_encryption=md5")

    env.ok("create", "--yes")

    verifiers = env.verifiers()
    assert len(verifiers) == 4
    assert all(value.startswith("SCRAM-SHA-256$") for value in verifiers.values())


def test_search_path_stays_in_the_new_database(env: Env) -> None:
    env.ok("create", "--yes")

    with env.connect("app") as conn:
        inside = conn.execute("SHOW search_path").fetchone()[0]
    with env.connect("app", dbname="postgres") as conn:
        outside = conn.execute("SHOW search_path").fetchone()[0]

    assert inside.replace('"', "") == f"{env.base}, public"
    assert outside == '"$user", public'


def test_a_session_on_template1_does_not_block_create(env: Env) -> None:
    with _superuser_connect("template1"):
        env.ok("create", "--yes")


def test_rotate_twice_in_a_row_with_the_default_sink(env: Env) -> None:
    env.ok("create", "--yes")
    created = env.verifiers()

    env.ok("rotate", "--yes", "--role", "app")
    once = env.verifiers()
    env.ok("rotate", "--yes", "--role", "app")
    twice = env.verifiers()

    rotated = sorted(data_directory(env.host).glob(f"{env.base}.rotated-*.env"))
    app = f"{env.base}_app"
    assert len(rotated) == 2
    assert len({created[app], once[app], twice[app]}) == 3
    assert {k: v for k, v in twice.items() if k != app} == {
        k: v for k, v in created.items() if k != app
    }
    assert set(env.passwords(rotated[-1])) == {"app"}


# === Adding roles to a managed database ===


@_EVERY_ADMIN
def test_a_reader_added_later_reads_existing_and_new_tables(env: Env) -> None:
    env.ok("create", "--yes", "--role", "owner", "--role", "migrations")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (id serial PRIMARY KEY, name text)")
        conn.execute("INSERT INTO widgets (name) VALUES ('before')")

    env.ok("create", "--yes", "--role", "reader")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE gadgets (id int)")

    with env.connect("reader") as conn:
        assert conn.execute("SELECT name FROM widgets").fetchall() == [("before",)]
        assert conn.execute("SELECT count(*) FROM gadgets").fetchone() == (0,)
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO widgets (name) VALUES ('reader')")
    env.ok("verify", "--role", "owner", "--role", "migrations", "--role", "reader")
    added = list(data_directory(env.host).glob(f"{env.base}.added-*.env"))
    assert len(added) == 1
    assert set(env.passwords(added[0])) == {"reader"}

    env.ok("teardown", "--yes", "--role", "reader")

    assert env.exists() == (
        True,
        [f"{env.base}_migrations", f"{env.base}_owner"],
    )
    with env.connect("migrations") as conn:
        assert conn.execute("SELECT count(*) FROM widgets").fetchone() == (1,)
        conn.execute("DROP TABLE widgets, gadgets")
    env.ok("teardown", "--yes")
    assert env.exists() == (False, [])


def test_a_role_that_needs_a_missing_one_is_refused(env: Env) -> None:
    env.ok("create", "--yes", "--role", "owner")

    result = env.run("create", "--yes", "--role", "reader")

    assert result.exit_code == 3
    assert "Add --role migrations" in result.output
    assert env.exists() == (True, [f"{env.base}_owner"])


# === Adding roles to a database this tool did not create ===


@dataclass(frozen=True)
class Legacy:
    """An existing app's database, owned and populated by its own roles."""

    database: str
    owner: str
    table_owner: str

    def flags(self, *kinds: str) -> list[str]:
        """`--role` for each kind, plus the existing database's names."""
        roles = [arg for kind in kinds for arg in ("--role", kind)]
        return [
            *roles,
            "--database",
            self.database,
            "--schema",
            "public",
            "--table-owner",
            self.table_owner,
        ]


@pytest.fixture
def legacy(env: Env) -> Iterator[Legacy]:
    """A database with a table in `public`, which the admin may SET ROLE into."""
    tag = f"lg_{uuid4().hex[:10]}"
    found = Legacy(tag, f"{tag}_owner", f"{tag}_django")
    su = env.su
    for role in (found.owner, found.table_owner):
        su.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    try:
        su.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(found.database), sql.Identifier(found.owner)
            )
        )
        with _superuser_connect(found.database) as conn:
            table_owner = sql.Identifier(found.table_owner)
            conn.execute(
                sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(table_owner)
            )
            conn.execute(sql.SQL("SET ROLE {}").format(table_owner))
            conn.execute("CREATE TABLE orders (id serial PRIMARY KEY, name text)")
            conn.execute("INSERT INTO orders (name) VALUES ('kept')")
        if env.kind != _SUPERUSER:
            for role in (found.owner, found.table_owner):
                su.execute(
                    sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
                        sql.Identifier(role), sql.Identifier(env.admin)
                    )
                )
        yield found
    finally:
        su.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(found.database)
            )
        )
        for role in (found.table_owner, found.owner):
            su.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def _orders(database: str) -> list[tuple[Any, ...]]:
    with _superuser_connect(database) as conn:
        return conn.execute("SELECT name FROM orders ORDER BY id").fetchall()


@pytest.mark.parametrize("admin", [_SUPERUSER, _CREATEROLE], indirect=True)
def test_app_and_reader_added_to_an_unmanaged_database_and_removed(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes", *legacy.flags("app", "reader"))
    with env.connect("app", legacy.database) as conn:
        conn.execute("INSERT INTO orders (name) VALUES ('from app')")
    with _superuser_connect(legacy.database) as conn:
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner)))
        conn.execute("CREATE TABLE invoices (id int)")
    with env.connect("reader", legacy.database) as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM invoices").fetchone() == (0,)
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM orders")
    env.ok("rotate", "--yes", "--database", legacy.database)
    env.ok("verify", *legacy.flags())
    public_connect = env.scalar(
        "SELECT has_database_privilege('public', %s, 'CONNECT')", legacy.database
    )

    env.ok(
        "teardown",
        "--yes",
        "--role",
        "app",
        "--role",
        "reader",
        "--database",
        legacy.database,
    )

    assert env.exists() == (False, [])
    assert public_connect is True
    assert _orders(legacy.database) == [("kept",), ("from app",)]
    assert (
        env.scalar(
            "SELECT datdba::regrole::text FROM pg_database WHERE datname = %s",
            legacy.database,
        )
        == legacy.owner
    )


def test_an_unmanaged_database_needs_its_table_owner(env: Env, legacy: Legacy) -> None:
    result = env.run(
        "create",
        "--yes",
        "--role",
        "reader",
        "--database",
        legacy.database,
        "--schema",
        "public",
    )

    assert result.exit_code == 3
    assert f"{legacy.table_owner} own objects there now" in result.output
    assert env.exists() == (False, [])


@pytest.mark.parametrize("admin", [_SUPERUSER, _CREATEROLE], indirect=True)
def test_unmanaged_migrations_creates_tables_as_the_table_owner(
    env: Env, legacy: Legacy
) -> None:
    if env.kind != _SUPERUSER:
        env.su.execute(
            sql.SQL("GRANT {} TO {} WITH ADMIN TRUE").format(
                sql.Identifier(legacy.table_owner), sql.Identifier(env.admin)
            )
        )
    env.ok("create", "--yes", *legacy.flags("migrations", "reader"))

    with env.connect("migrations", legacy.database) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM orders")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE public.stray (id int)")
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner)))
        conn.execute("ALTER TABLE orders ADD COLUMN shipped boolean")
        conn.execute("CREATE TABLE public.shipments (id int)")
        conn.execute("INSERT INTO orders (name) VALUES ('migrated')")
    with _superuser_connect(legacy.database) as conn:
        (owner,) = conn.execute(
            "SELECT tableowner FROM pg_tables WHERE tablename = 'shipments'"
        ).fetchone()
    with env.connect("reader", legacy.database) as conn:
        assert conn.execute("SELECT count(*) FROM shipments").fetchone() == (0,)
    env.ok("verify", *legacy.flags())

    env.ok("teardown", "--yes", "--role", "migrations", "--database", legacy.database)

    assert owner == legacy.table_owner
    assert env.exists() == (False, [f"{env.base}_reader"])
    assert _orders(legacy.database) == [("kept",), ("migrated",)]


@pytest.mark.parametrize("admin", [_CREATEROLE], indirect=True)
def test_unmanaged_migrations_needs_admin_option_on_the_table_owner(
    env: Env, legacy: Legacy
) -> None:
    result = env.run("create", "--yes", *legacy.flags("migrations"))

    assert result.exit_code == 3
    assert "WITH ADMIN TRUE, SET FALSE, INHERIT FALSE" in result.output
    assert env.exists() == (False, [])


@contextmanager
def _extra_role(env: Env, legacy: Legacy, attributes: str = "") -> Iterator[str]:
    """A role made for one test; its grants in the legacy database go with it."""
    name = f"{legacy.database}_extra"
    env.su.execute(
        sql.SQL("CREATE ROLE {} {}").format(sql.Identifier(name), sql.SQL(attributes))
    )
    try:
        yield name
    finally:
        with _superuser_connect(legacy.database) as conn:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
        env.su.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def test_unmanaged_migrations_refuses_a_table_owner_that_reaches_a_superuser(
    env: Env, legacy: Legacy
) -> None:
    with _extra_role(env, legacy, "SUPERUSER NOLOGIN") as superuser:
        env.su.execute(
            sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
                sql.Identifier(superuser), sql.Identifier(legacy.table_owner)
            )
        )

        result = env.run("create", "--yes", *legacy.flags("migrations"))

    assert result.exit_code == 3
    assert f"{legacy.table_owner} can become or inherits from {superuser}" in (
        result.output
    )
    assert env.exists() == (False, [])


def test_unmanaged_migrations_refuses_a_set_then_inherit_chain(
    env: Env, legacy: Legacy
) -> None:
    with _extra_role(env, legacy, "NOLOGIN") as relay:
        env.su.execute(
            sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE").format(
                sql.Identifier(relay), sql.Identifier(legacy.table_owner)
            )
        )
        env.su.execute(
            sql.SQL(
                "GRANT pg_read_server_files TO {} WITH SET FALSE, INHERIT TRUE"
            ).format(sql.Identifier(relay))
        )

        result = env.run("create", "--yes", *legacy.flags("migrations"))

    assert result.exit_code == 3
    assert "inherits from pg_read_server_files" in result.output
    assert env.exists() == (False, [])


def test_unmanaged_migrations_refuses_admin_option_on_a_superuser_equivalent(
    env: Env, legacy: Legacy
) -> None:
    env.su.execute(
        sql.SQL(
            "GRANT pg_read_server_files TO {} WITH ADMIN TRUE, SET FALSE, INHERIT FALSE"
        ).format(sql.Identifier(legacy.table_owner))
    )

    result = env.run("create", "--yes", *legacy.flags("migrations"))

    assert result.exit_code == 3
    assert "inherits from pg_read_server_files" in result.output
    assert env.exists() == (False, [])


def test_rotate_refuses_roles_created_for_another_database(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes")
    database = sql.Identifier(legacy.database)
    for kind in ROLE_KINDS:
        role = sql.Identifier(f"{env.base}_{kind}")
        env.su.execute(
            sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = public").format(
                role, database
            )
        )
        env.su.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, role)
        )
    before = env.verifiers()

    result = env.run("rotate", "--yes", "--database", legacy.database)

    assert result.exit_code == 3
    assert f"not created for database {legacy.database}" in result.output
    assert env.verifiers() == before


def test_a_renamed_database_works_again_once_each_marker_names_it(env: Env) -> None:
    env.ok("create", "--yes")
    renamed = f"{env.base}_renamed"
    env.su.execute(
        sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
            sql.Identifier(env.base), sql.Identifier(renamed)
        )
    )
    try:
        assert env.run("rotate", "--yes", "--database", renamed).exit_code == 3
        for kind in ROLE_KINDS:
            role = f"{env.base}_{kind}"
            comment = env.scalar(
                "SELECT shobj_description(oid, 'pg_authid') FROM pg_roles "
                "WHERE rolname = %s",
                role,
            )
            env.su.execute(
                sql.SQL("COMMENT ON ROLE {} IS {}").format(
                    sql.Identifier(role),
                    sql.Literal(f"{comment.rpartition(':')[0]}:{renamed}"),
                )
            )

        env.ok("rotate", "--yes", "--database", renamed)
        env.ok("verify", "--database", renamed)
        env.ok("teardown", "--yes", "--role", "reader", "--database", renamed)
        for flags in (["--database", renamed], []):
            result = env.run("create", "--yes", "--role", "reader", *flags)
            assert result.exit_code == 3, result.output
        env.ok("teardown", "--yes", "--database", renamed)

        assert env.exists() == (False, [])
        assert (
            env.scalar("SELECT 1 FROM pg_database WHERE datname = %s", renamed) is None
        )
    finally:
        env.su.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(renamed)
            )
        )


def test_create_keeps_a_base_name_to_one_database(env: Env, legacy: Legacy) -> None:
    env.ok("create", "--yes", "--role", "owner")

    result = env.run("create", "--yes", *legacy.flags("reader"))

    assert result.exit_code == 3
    assert (
        f"{env.base}_owner was created for database {env.base}. A base name "
        f"serves one database; use another base name for {legacy.database}."
    ) in result.output
    assert env.exists()[1] == [f"{env.base}_owner"]


def test_teardown_role_refuses_roles_created_for_another_database(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes")

    result = env.run(
        "teardown", "--yes", "--role", "reader", "--database", legacy.database
    )

    assert result.exit_code == 3
    assert f"{env.base}_reader for {env.base}" in result.output
    assert f"{env.base}_reader" in env.exists()[1]


def test_teardown_role_rolls_back_every_revoke_when_one_fails(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes", *legacy.flags("reader"))
    reader = f"{env.base}_reader"
    with _extra_role(env, legacy) as grantor:
        relay = sql.Identifier(grantor)
        with _superuser_connect(legacy.database) as conn:
            conn.execute(
                sql.SQL("CREATE SCHEMA extra AUTHORIZATION {}").format(
                    sql.Identifier(legacy.table_owner)
                )
            )
            conn.execute(
                sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner))
            )
            conn.execute("CREATE TABLE extra.notes (id int, body text)")
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA extra TO {}").format(relay))
            conn.execute(
                sql.SQL(
                    "GRANT SELECT (body) ON extra.notes TO {} WITH GRANT OPTION"
                ).format(relay)
            )
            conn.execute(sql.SQL("SET ROLE {}").format(relay))
            conn.execute(
                sql.SQL("GRANT SELECT (body) ON extra.notes TO {}").format(
                    sql.Identifier(reader)
                )
            )
            conn.execute(
                sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner))
            )
            conn.execute(sql.SQL("REVOKE USAGE ON SCHEMA extra FROM {}").format(relay))

        result = env.run(
            "teardown", "--yes", "--role", "reader", "--database", legacy.database
        )

        with _superuser_connect(legacy.database) as conn:
            (still_reads,) = conn.execute(
                "SELECT has_table_privilege(%s, 'public.orders', 'SELECT')", [reader]
            ).fetchone()

    assert result.exit_code != 0
    assert "permission denied for schema extra" in result.output
    assert still_reads is True
    assert env.exists() == (False, [reader])


@pytest.mark.parametrize("admin", [_CREATEROLE], indirect=True)
def test_teardown_role_refuses_when_the_owner_cannot_become_migrations(
    env: Env,
) -> None:
    env.ok("create", "--yes")
    env.su.execute(
        sql.SQL("GRANT {} TO {} WITH SET FALSE GRANTED BY {}").format(
            sql.Identifier(f"{env.base}_migrations"),
            sql.Identifier(f"{env.base}_owner"),
            sql.Identifier(env.admin),
        )
    )

    result = env.run("teardown", "--yes", "--role", "reader")

    assert result.exit_code == 3
    assert f"{env.base}_owner cannot SET ROLE to {env.base}_migrations" in (
        result.output
    )
    assert f"{env.base}_reader" in env.exists()[1]
    assert (
        env.scalar("SELECT pg_has_role(%s, %s, 'SET')", env.admin, f"{env.base}_owner")
        is False
    )


@_EVERY_ADMIN
def test_teardown_role_revokes_migrations_grants_as_migrations(env: Env) -> None:
    env.ok("create", "--yes")
    with env.connect("migrations") as conn:
        conn.execute("CREATE TABLE widgets (id int)")
        conn.execute(f"GRANT ALL ON widgets TO {env.base}_owner WITH GRANT OPTION")

    env.ok("teardown", "--yes", "--role", "reader")

    assert env.exists() == (
        True,
        [f"{env.base}_{kind}" for kind in ("app", "migrations", "owner")],
    )


def test_teardown_role_revokes_column_grants_made_by_another_role(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes", *legacy.flags("reader"))
    reader = sql.Identifier(f"{env.base}_reader")
    with _extra_role(env, legacy) as grantor:
        relay = sql.Identifier(grantor)
        with _superuser_connect(legacy.database) as conn:
            conn.execute(
                sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner))
            )
            conn.execute(
                sql.SQL("GRANT SELECT (name) ON orders TO {} WITH GRANT OPTION").format(
                    relay
                )
            )
            conn.execute(sql.SQL("SET ROLE {}").format(relay))
            conn.execute(sql.SQL("GRANT SELECT (name) ON orders TO {}").format(reader))

        env.ok("teardown", "--yes", "--role", "reader", "--database", legacy.database)

    assert env.exists() == (False, [])


def test_teardown_role_revokes_grants_made_by_another_role(
    env: Env, legacy: Legacy
) -> None:
    env.ok("create", "--yes", *legacy.flags("reader"))
    reader = sql.Identifier(f"{env.base}_reader")
    with _extra_role(env, legacy) as grantor:
        relay = sql.Identifier(grantor)
        database = sql.Identifier(legacy.database)
        with _superuser_connect(legacy.database) as conn:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.owner)))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {} WITH GRANT OPTION").format(
                    database, relay
                )
            )
            conn.execute(
                sql.SQL("SET ROLE {}").format(sql.Identifier(legacy.table_owner))
            )
            conn.execute(
                sql.SQL("GRANT SELECT ON orders TO {} WITH GRANT OPTION").format(relay)
            )
            conn.execute(sql.SQL("SET ROLE {}").format(relay))
            conn.execute(sql.SQL("GRANT SELECT ON orders TO {}").format(reader))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, reader)
            )

        env.ok("teardown", "--yes", "--role", "reader", "--database", legacy.database)

    assert env.exists() == (False, [])


def test_a_schema_name_that_needs_quoting_verifies(env: Env, legacy: Legacy) -> None:
    schema = 'Odd "Schema"'
    with _superuser_connect(legacy.database) as conn:
        conn.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(schema), sql.Identifier(legacy.table_owner)
            )
        )
    flags = [
        "--role",
        "reader",
        "--database",
        legacy.database,
        "--schema",
        schema,
        "--table-owner",
        legacy.table_owner,
    ]

    env.ok("create", "--yes", *flags)
    env.ok("verify", *flags[2:])
