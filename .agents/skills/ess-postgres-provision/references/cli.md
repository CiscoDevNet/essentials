# ess-postgres-provision CLI reference

Give it a base name, get a Postgres database, a dedicated schema, and four
separated login roles with generated passwords, verified before it reports
success. Works for Django or any other app that keeps its data in Postgres.

```bash
$ ess-postgres-provision --dry-run create billing \
    --host db.example.com --admin-user db_provisioner
Connecting as:   db_provisioner  (superuser: no, createdb: yes, createrole: yes)
Target:          billing @ db.example.com:5432  (SSL: TLSv1.3)
Will create:     billing_owner, billing_migrations, billing_app, billing_reader
Credentials to:  ~/.local/share/ess-postgres-provision/db.example.com/billing.env
-- Connected to postgres as db_provisioner
BEGIN;
CREATE ROLE "billing_owner" LOGIN NOSUPERUSER ... PASSWORD '***';
...

$ ess-postgres-provision create billing \
    --host db.example.com --admin-user db_provisioner
...
Credentials written to ~/.local/share/ess-postgres-provision/db.example.com/billing.env
```

| Role | Can |
| --- | --- |
| `billing_owner` | Own the database and schema. The project's admin credential, not a cluster superuser. |
| `billing_migrations` | Create, alter, and drop tables in schema `billing`. Point migrations here. |
| `billing_app` | Read and write rows, use sequences, call migrations' functions. No `CREATE`, no `TRUNCATE`. Point the app here. |
| `billing_reader` | Read rows. Defaults to read-only transactions with idle and statement timeouts. |

None of the four is `SUPERUSER`, `CREATEDB`, `CREATEROLE`, `REPLICATION`, or
`BYPASSRLS`. Every role's `search_path` is `billing, public` in this database
only, so the application needs no settings change.

## Running the CLI

The CLI ships in this skill's `scripts/` directory. Install the skill with
APM, which also installs the `ess-passwords` skill beside it; the CLI takes
its password generator from there. Then run it with uv, where `SKILL_DIR`
is this skill's installed directory:

```bash
uvx --from "$SKILL_DIR/scripts" ess-postgres-provision --help
```

uv builds the CLI into its own cache, so nothing is written inside the
skill. If uv reports `Distribution not found` for `ess-passwords`, the
sibling skill is missing: reinstall with `apm install`, not a manual copy.

Requires uv and PostgreSQL 16 or later. Any server where the admin has `CREATEDB`
and `CREATEROLE` should work, local or managed. Tested on local PostgreSQL 16
and 17 and Amazon RDS for PostgreSQL 17; Aurora, Azure Database for
PostgreSQL, and Cloud SQL are untested.

## Usage

`--dry-run` goes before the subcommand and applies to every write. A dry run
runs every check and prints the SQL with each password verifier shown as
`'***'`: each connection, and `BEGIN` and `COMMIT` around each transaction. The writes (`create`, `rotate`, `teardown`) prompt for
confirmation; `--yes` skips the prompt, and without a terminal it is
required.

### `ess-postgres-provision create BASE_NAME`

Creates the database and schema `BASE_NAME` and roles `BASE_NAME_owner`,
`_migrations`, `_app`, and `_reader`. It verifies the result by logging in as
each role, then delivers the passwords.

`BASE_NAME` is 1 to 41 lowercase letters, digits, and underscores, starting
with a letter. It may not be `public`, `postgres`, `template0`, `template1`,
or `information_schema`, or start with `pg_`.

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | required | Server host, IP, or Unix socket directory |
| `--port` | `5432` | Server port |
| `--admin-user` | required | A superuser, or a role with `CREATEDB` and `CREATEROLE` (an RDS master qualifies). Its password comes from `PGPASSWORD`, `~/.pgpass`, or a prompt, never a flag |
| `--allow-insecure` | off | Allow a non-local host without SSL. Without it, a non-local connection requires SSL before it authenticates: `PGSSLMODE` is used when it is `require`, `verify-ca`, or `verify-full`, and any weaker value becomes `require`. `PGSSLROOTCERT` is respected. With `PGSERVICE` set, set `PGSSLMODE` to one of those three as well: a weaker or missing one exits 3, since the service file's `sslmode` cannot be checked |
| `--role KIND` | all four | `owner`, `migrations`, `app`, or `reader`; repeatable. Create only these roles. See [Adding roles](#adding-roles) |
| `--database NAME` | `BASE_NAME` | An existing database this tool did not create, when its name differs from `BASE_NAME` |
| `--schema NAME` | `BASE_NAME` | The schema holding that database's tables, such as `public` |
| `--table-owner ROLE` | none | The role that owns, and creates, that database's tables; repeatable. Required for a database this tool did not create |
| `--extension NAME` | none | Create an extension in schema `public`; repeatable. Only when the database is created. Trusted extensions work with any admin; untrusted ones need a superuser or a member of `rds_superuser`, `azure_pg_admin`, or `cloudsqlsuperuser` |
| `--sink NAME` | `file` | `file` or `terminal`; repeatable. `terminal` works only with an interactive terminal |
| `--sink-path PATH` | see below | Write the credentials file here instead; repeatable. Inside a git work tree, the path must be ignored |
| `--digits N` | `4` | Digits appended to each password (at least 4) |
| `--reader-read-only` / `--no-reader-read-only` | on | Default the reader's transactions to read-only. A mistake guard: the grants are the boundary |
| `--reader-idle-timeout` | `60s` | Reader's `idle_in_transaction_session_timeout`; `0` leaves it unset |
| `--reader-statement-timeout` | `5min` | Reader's `statement_timeout`; `0` leaves it unset |
| `--yes` / `-y` | off | Skip the confirmation prompt |

`create` refuses if any selected role already exists, or, with the owner
selected, the database. It never adopts them. Recovery is the `teardown`
command the error prints, then `create`.

### Adding roles

`create --role` adds some roles instead of all four, to a new database or an
existing one. Which roles it can add depends on who created the database.

| Mode | Database | Can add |
| --- | --- | --- |
| managed | Missing, or created by this tool (owned by `BASE_NAME_owner`, which carries this tool's marker) | Any role; `owner` only together with a new database |
| unmanaged | Exists, with any other owner | `migrations`, `app`, `reader`; never `owner`, which would have to take the database over |

Each role needs some others first. Every check exits 3 and writes nothing:

- **A base name serves one database.** Once any of its roles was created
  for one database, `create` refuses to add the others to a different one;
  use another base name there.
- **owner** comes only with a new database, so `--role reader` alone on a
  missing database is refused.
- **migrations**, managed: the owner must exist or be selected. Unmanaged:
  exactly one `--table-owner`, and an admin that is a superuser or holds
  `ADMIN OPTION` on it (see [Migrations in an unmanaged database](#migrations-in-an-unmanaged-database)).
- **app and reader**, managed: migrations must exist or be selected, since
  their grants are default privileges on the tables migrations creates.
  Unmanaged: `--table-owner` is required.

```bash
# A database this tool created: add the reader later.
ess-postgres-provision create billing --role reader \
    --host db.example.com --admin-user db_provisioner

# An existing app's database: add the app and reader logins.
ess-postgres-provision create shop --role app --role reader \
    --database shop --schema public --table-owner shop_django \
    --host db.example.com --admin-user db_provisioner
```

On an existing database, `app` and `reader` get the same access as in a
new one, on the tables that exist now and on those created later:

- **Existing objects** are granted by name, each by its own owner. A
  reader can read the existing tables as soon as `create` finishes.
- **Later tables** are covered by default privileges `FOR ROLE` each table
  owner: migrations in managed mode, each `--table-owner` in unmanaged mode.

`--database`, `--schema`, and `--table-owner` are accepted only in unmanaged
mode. A managed database takes its schema and table owner from the base
name. In unmanaged mode:

- **`--table-owner` must list every role** that owns tables, sequences, or
  functions in the schema, so no existing table is silently missed. The
  refusal names the owners it found.
- **The admin must be able to act as each owner.** That means a superuser,
  or able to `SET ROLE` to the database owner, the schema owner, and every
  table owner: `ALTER DEFAULT PRIVILEGES FOR ROLE X` needs membership in `X`.
  The refusal names the grant to run, for example
  `GRANT shop_django TO db_provisioner WITH SET TRUE, INHERIT FALSE`.
- **Existing settings are left alone.** No `REVOKE CONNECT ... FROM PUBLIC`,
  no `REVOKE CREATE ON SCHEMA public`, no change to who may execute
  functions, and the admin is never given the database's owner. `verify`
  reports those settings as `info` instead of failing on them.

#### Migrations in an unmanaged database

An unmanaged migrations login holds no privileges of its own. It is granted
its table owner `WITH INHERIT FALSE, SET TRUE`, so it can switch to that
role and nothing else. Every table a migration creates then belongs to the
table owner, as the app's existing login expects. In Django, set the switch
in that connection's `DATABASES` entry:

```python
"OPTIONS": {"assume_role": "shop_django"},
```

The credentials file carries the same note. Without it, `migrate` fails with
`permission denied`. That is deliberate: a login that inherited the owner's
privileges would instead create tables it owns itself, which the app cannot
read and which block `teardown --role migrations`.

This was tested against PostgreSQL 17.11 and Django 6.1.4, with tables owned
by an app role and a migration that adds a column and a table:

| Membership | `assume_role` | Result |
| --- | --- | --- |
| `INHERIT TRUE, SET TRUE` | none | Column added; the new table belongs to the migrations login |
| `INHERIT TRUE, SET TRUE` | table owner | The new table belongs to the table owner |
| `INHERIT FALSE, SET TRUE` | none | Fails: `permission denied for table django_migrations` |
| `INHERIT FALSE, SET TRUE` | table owner | Succeeds; the new table belongs to the table owner |

Granting a role needs `ADMIN OPTION` on it; `SET` is not enough. So
a `CREATEDB CREATEROLE` admin needs, from a superuser:
`GRANT shop_django TO db_provisioner WITH ADMIN TRUE, SET FALSE, INHERIT FALSE`.
A table owner that is a superuser is refused, since a login that can switch
to it would be one too. So is one that can reach a superuser, or
`rds_superuser`, `azure_pg_admin`, `cloudsqlsuperuser`,
`pg_execute_server_program`, `pg_read_server_files`, or
`pg_write_server_files`, by any path: `SET` grants followed by `INHERIT`
grants, or `ADMIN OPTION`, which lets a role grant itself the other role.
`SET ROLE` follows a chain of `SET` grants, so the migrations login reaches
every role its table owner can.

### Credentials file

By default the passwords go to
`$XDG_DATA_HOME/ess-postgres-provision/<host>/<base>.env`, or under
`~/.local/share` when `XDG_DATA_HOME` is unset. The directory is `0700` and
the file `0600`. It is created exclusively, so an existing file is never
overwritten. Each role gets two lines:

```bash
BILLING_APP_DATABASE_PASSWORD=<password>
BILLING_APP_DATABASE_URL=postgresql://billing_app:<password>@db.example.com:5432/billing?sslmode=require
```

There is no single `DATABASE_URL`. Point migrations at the migrations URL and
the app at the app URL; mixing them up hands the app the power to drop
tables.

Roles added to an existing database go to a new
`<base>.added-<timestamp>.env`, holding only those roles, so the original
file is never touched.

If a sink fails, the passwords go to a new `<base>.failed-<timestamp>.env`
in the same data directory.

If the run itself fails after the roles may exist, the passwords go to a
`failed` file instead of the usual one: beside each `--sink-path`, as
`<name>.failed-<timestamp><suffix>`, or without one, in the data directory.
Other `--sink` destinations still receive them, labelled as a failed run.

### `ess-postgres-provision verify BASE_NAME`

Read-only. Checks the catalog against the design: role attributes and
memberships, provenance markers and the database each names, ownership,
each role's own `CONNECT` grant (not one through `PUBLIC` or a group),
schema privileges, `search_path`, default privileges, and extensions. Rerun it after
migrations: it also fails if the reader can write any table, the app can
truncate one, or `PUBLIC` can execute a function in the schema, and it lists
any `SECURITY DEFINER` function the reader can execute.

It also checks that the reader can read, and the app read and write, every
table in the schema, whoever owns it. That catches a table created without
the default privileges, such as one the owner role created.

Takes `--host`, `--port`, `--admin-user`, `--allow-insecure`, `--extension`,
and `--no-reader-read-only` (for a database created with that flag).
`--role` checks only those roles: by default all four in a managed
database, and the roles this tool added in an unmanaged one. For an
unmanaged database, pass the same `--database`, `--schema`, and
`--table-owner` as `create`.

### `ess-postgres-provision rotate BASE_NAME`

Sets new passwords for `--role owner|migrations|app|reader` (repeatable;
default all four, or in an unmanaged database the roles this tool added)
and writes them to a new `<base>.rotated-<timestamp>.env`. The earlier
file's lines for those roles are then stale. Takes the connection, sink,
`--digits`, `--database`, and `--yes` flags.

Roles are cluster-wide, so each role's marker names the database `create`
made it for, and `rotate` refuses a role marked for any other database.
`create` never reuses an existing role, so a role belongs to exactly one
database. Settings or grants added by hand in another database do not
change that.

The marker records the database by name, so a database restored under the
same name keeps its roles working if the restore brings back each role as
it was, with its comment, and the database with its settings and grants.
PostgreSQL's [Backup and Restore](https://www.postgresql.org/docs/current/backup.html)
covers how. Afterward, run `verify`. It checks each role's `LOGIN`
attribute, marker, memberships, and its own `CONNECT` grant, along with
`search_path`, the reader's read-only default, and the schema and table
privileges, and names anything missing. It reads the catalog and never logs
in as the roles, so it cannot tell whether the old passwords still work; if
they don't, `rotate` sets new ones. It does not check the reader's timeouts
either.

After `ALTER DATABASE ... RENAME`, every command refuses the roles.
Renaming the database back restores everything. Otherwise, update each
role's marker with `COMMENT ON ROLE`; the marker is its comment, ending in
`:<database>`. Then pass `--database` with the new name, and `rotate`,
`verify`, and `teardown` work again. A managed database still can't get new
roles from `create --role`, which takes the database name from the base
name. Earlier credentials files keep the old database name in their URLs
until `rotate` writes new ones.

### `ess-postgres-provision teardown BASE_NAME`

Drops the database and roles that `create` made, from whatever state a run
left. With `--role`, it drops only those roles and leaves the database and
its data alone; see [teardown --role](#teardown---role). It refuses if a role lacks this tool's marker, the database has
another owner, or the database holds any data: dropping a database with
data stays a manual step. An extension's own tables are not data, but a row
in one of its configuration tables that `pg_dump` would dump is, and so is
a configuration table the admin cannot read. It blocks new connections
first, and refuses if other sessions are still connected unless
`--terminate-sessions` is passed, which needs superuser or
`pg_signal_backend`. If it fails partway, it leaves the database accepting
connections.

#### `teardown --role`

`teardown --role app --role reader` revokes every privilege those roles hold
in the database, then drops them. Each revoke runs as the role that made the
grant, usually the object's owner, since a `REVOKE` removes only the issuing
role's own grants. In a managed database, that means the owner or
migrations. Column grants are revoked column by column, since a role that
granted only columns cannot revoke on the whole table.
`DROP ROLE` removes their memberships and per-database settings. Every
revoke and drop runs in one transaction on one connection to the database,
so if any statement fails, every role is left as it was. The dry run prints
that transaction. Pass `--database` for an unmanaged database. It refuses,
writing nothing, when:

- **the role is `owner`**, which goes only with its database;
- **a role's marker names another database**, so it was created for that
  one;
- **the role is a managed `migrations`**, which owns the tables;
- **a role owns any object.** For an unmanaged migrations login, that is
  the trace of a migration run without `assume_role`;
- **a role holds privileges** outside the database, or on objects other
  than tables, columns, sequences, routines, schemas, and default
  privileges;
- **the admin cannot act as an object's owner**, or as another role that
  granted one of the privileges. In a managed database, that includes an
  owner that cannot `SET ROLE` to migrations.

`--terminate-sessions` applies only to a full teardown.

### Exit codes

| Exit | Meaning | Recovery |
| --- | --- | --- |
| 0 | Done and verified | None |
| 1 | Failed after roles may exist, or `verify` failed. Credentials are still delivered, labelled as a failed run | The printed `teardown` command (with `--role` for roles added to an existing database), then `create` |
| 2 | Usage error | Fix the arguments |
| 3 | A check refused; nothing was written | Read the named check |
| 4 | No sink received the credentials, fallback included | `rotate` |
| 130, 143 | Interrupted after roles may exist; credentials delivered | As for 1 |

### Things to know

- **The reader can read every table**, including password hashes and session
  data if the schema holds them. Before handing the reader credential out,
  grant it reporting views instead, or do not issue it.
- **Functions migrations creates are not executable by `PUBLIC`**, so the
  reader cannot write through a `SECURITY DEFINER` function. If the reader
  needs a read-only function, grant it in the migration that creates it:
  `GRANT EXECUTE ON FUNCTION billing.report_totals() TO billing_reader;`.
- **Django's `createsuperuser`** creates a row in `auth_user` over the app
  connection. It is not a Postgres role and is unrelated to these four.
- **A pooler or BI tool that overrides `search_path`** must include
  `billing`.
- **The roles can still connect to other databases** that grant `PUBLIC`
  `CONNECT`, such as `postgres`. Closing that is a cluster-wide decision.

## Running tests

From a checkout of the repo that hosts this skill, with its uv workspace
synced:

```bash
uv run pytest skills/ess/ess-postgres-provision/scripts
```

Run this suite in its own command. This project installs a built copy of
`ess_passwords` without its tests, so in one command with the
`ess-passwords` tests, pytest's default import mode can fail to find them.
To run both suites together, add `--import-mode=importlib`.

Unit tests need no server. Integration tests run the CLI against a real
server and skip unless `ESS_POSTGRES_PROVISION_TEST_DSN` names a superuser
connection, for example:

```bash
ESS_POSTGRES_PROVISION_TEST_DSN="host=localhost dbname=postgres user=postgres" \
  uv run pytest skills/ess/ess-postgres-provision/scripts
```

To test against PostgreSQL 16 next to another local server, see
[Test against PostgreSQL 16 with Homebrew](test-postgresql-16-with-homebrew.md).

## License

Apache-2.0. See [LICENSE](../LICENSE). Passwords come from the
`ess-passwords` skill; the database driver is
[psycopg](https://www.psycopg.org/) (LGPL-3.0).
