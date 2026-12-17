"""`create`: lock, preflight, write, verify, deliver."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import psycopg

from .connection import (
    MAINTENANCE_DATABASE,
    Connector,
    Target,
    ssl_description,
    url_sslmode,
)
from .credentials import Delivery, LiveFlag, role_secrets, run_and_deliver
from .exceptions import ProvisioningError
from .interrupts import interrupts_ignored
from .naming import Names
from .options import CreateOptions, DeliveryOptions, VerifyOptions
from .passwords import RolePassword, generate_role_passwords
from .preflight import (
    AdminFacts,
    acquire_lock,
    admin_facts,
    check_sinks,
    header,
    preflight_create,
)
from .recovery import recovery_command, role_flags
from .scope import Scope
from .sinks import (
    DeliveryReport,
    Outcome,
    SinkContext,
    build_failed_sinks,
    build_sinks,
    describe,
    env_names,
)
from .sql import Phase, Statement, execute, render, run_phase
from .sql.database import database_statements
from .sql.maintenance import (
    connect_statements,
    create_database_statement,
    revoke_owner_from_admin,
    role_statements,
)
from .ui import Ui
from .verify import Check, render_table, require_passed, verify_catalog, verify_logins

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CreateResult:
    """What a successful `create` produced."""

    report: DeliveryReport
    checks: list[Check]
    entropy_bits: float


def table_owner_flags(table_owners: Sequence[str]) -> list[str]:
    """`--table-owner` per role."""
    return [flag for owner in table_owners for flag in ("--table-owner", owner)]


def create_phases(
    names: Names,
    scope: Scope,
    admin: str,
    roles: Sequence[Statement],
    in_database: Sequence[Statement],
) -> list[Phase]:
    """Every statement `create` sends, grouped by connection, in order.

    In a managed database the last phase gives the owner back to the admin;
    an unmanaged database never grants the admin anything to give back.

    Args:
        names: The derived names.
        scope: What the run acts on.
        admin: The provisioning role.
        roles: Connection 1's role transaction, from `role_statements`.
        in_database: Connection 2's statements, from `database_statements`.
    """
    connect = connect_statements(names, scope, admin)
    if not scope.database_exists:
        connect = [create_database_statement(names), *connect]
    phases = [
        Phase(MAINTENANCE_DATABASE, roles, transaction=True),
        Phase(MAINTENANCE_DATABASE, connect),
        Phase(names.database, in_database),
    ]
    if scope.managed:
        phases.append(
            Phase(MAINTENANCE_DATABASE, [revoke_owner_from_admin(names, admin)])
        )
    return phases


def create(
    connector: Connector, names: Names, options: CreateOptions, ui: Ui
) -> CreateResult | None:
    """Provision the database, schema, and four roles, then verify and deliver.

    Returns:
        None for a dry run, otherwise what was delivered and verified.

    Raises:
        PreflightError: A check refused; nothing was written.
        ProvisioningError: A write failed. Credentials were still delivered
            if they may be live.
        VerificationError: The result does not match the design.
        DeliveryError: No sink received the credentials.
    """
    target = connector.target
    with connector.connect(MAINTENANCE_DATABASE) as maintenance:
        acquire_lock(maintenance, names)
        facts = admin_facts(maintenance, ssl_description(maintenance))
        scope, extensions = preflight_create(
            maintenance, connector, names, facts, options
        )
        delivery = _create_delivery(target, names, scope, options.delivery)
        passwords = generate_role_passwords(
            maintenance, names, scope.kinds, options.delivery.digits
        )
        phases = create_phases(
            names,
            scope,
            facts.user,
            role_statements(
                names,
                scope,
                {kind: password.verifier for kind, password in passwords.items()},
                delivery.context.run_id,
                facts.user,
            ),
            database_statements(names, scope, extensions, options.guards),
        )
        ui.note(_create_header(target, facts, names, scope, describe(delivery.sinks)))
        if ui.dry_run:
            ui.echo(render(phases, names.owner, facts.user))
            return None
        ui.confirm(_confirmation(names, scope, target))

        checks: list[Check] = []
        verify_options = VerifyOptions(
            options.extensions,
            options.guards.read_only,
            kinds=scope.kinds,
            table_owners=scope.table_owners,
        )

        def work(flag: LiveFlag) -> None:
            if scope.managed:
                _run_phases(connector, maintenance, phases, names.owner, flag)
            else:
                _run_steps(connector, maintenance, phases, names.owner, flag)
            checks.extend(
                _verify_new(connector, names, scope, passwords, verify_options)
            )
            ui.echo(render_table(checks))
            require_passed(checks)

        report = run_and_deliver(
            work,
            role_secrets(passwords, target, names, url_sslmode(maintenance, target)),
            delivery,
        )
    entropy = min(password.entropy_bits for password in passwords.values())
    return CreateResult(report, checks, entropy)


def _create_delivery(
    target: Target, names: Names, scope: Scope, options: DeliveryOptions
) -> Delivery:
    """The checked sinks for this run: `created`, or `added` to an existing database."""
    context = SinkContext(
        base=names.base,
        host=target.host,
        target=target.display,
        run_id=uuid4().hex,
        outcome=Outcome.ADDED if scope.database_exists else Outcome.CREATED,
        timestamp=datetime.now(UTC),
        notes=_sink_notes(names, scope),
    )
    sinks = build_sinks(options.sink_names, options.sink_paths, context)
    failed_sinks = build_failed_sinks(options.sink_names, options.sink_paths, context)
    check_sinks([*sinks, *failed_sinks])
    return Delivery(
        sinks=sinks,
        failed_sinks=failed_sinks,
        context=context,
        recovery=_create_recovery(target, names, scope),
    )


def _sink_notes(names: Names, scope: Scope) -> tuple[str, ...]:
    """Tell an unmanaged migrations login which role to switch to.

    The table owner comes from `--table-owner`, and a role name can hold
    newlines, so it is quoted and escaped to keep the note on one line.
    """
    if scope.managed or "migrations" not in scope.kinds:
        return ()
    _, url_name = env_names(names.base, "migrations")
    table_owner = json.dumps(scope.table_owners[0])
    return (
        f'{url_name}: set OPTIONS {{"assume_role": {table_owner}}} in '
        "Django's DATABASES (or SET ROLE "
        f"{table_owner} first); without it, migrations fail with permission denied.",
    )


def _create_recovery(target: Target, names: Names, scope: Scope) -> str:
    """Undo a failed run: everything, or only the roles added to an existing database.

    A managed migrations role comes off only with its database.
    """
    if not scope.database_exists or (scope.managed and "migrations" in scope.kinds):
        return f"{recovery_command('teardown', target, names)}, then rerun create"
    command = recovery_command("teardown", target, names, role_flags(scope.kinds))
    return f"{command}, then rerun create"


def _create_header(
    target: Target, facts: AdminFacts, names: Names, scope: Scope, destinations: str
) -> str:
    return header(
        target,
        facts,
        names.base,
        [
            ("Will create:", _will_create(names, scope)),
            ("Credentials to:", destinations),
        ],
    )


def _will_create(names: Names, scope: Scope) -> str:
    """The roles, then the database and mode unless this is the default run.

    For example: `myapp_reader in myapp (unmanaged; table owners: myapp_django)`.
    """
    roles = ", ".join(names.roles_of(scope.kinds))
    if scope.everything:
        return roles
    if not scope.database_exists:
        detail = "new database"
    elif scope.managed:
        detail = "managed"
    else:
        parts = ["unmanaged"]
        if names.schema_name is not None:
            parts.append(f"schema {names.schema}")
        parts.append(f"table owners: {', '.join(scope.table_owners)}")
        detail = "; ".join(parts)
    return f"{roles} in {names.database} ({detail})"


def _confirmation(names: Names, scope: Scope, target: Target) -> str:
    if scope.everything:
        return (
            f"Create database {names.database}, schema {names.schema}, and four "
            f"roles on {target.display}?"
        )
    roles = ", ".join(names.roles_of(scope.kinds))
    if not scope.database_exists:
        return (
            f"Create database {names.database}, schema {names.schema}, and {roles} "
            f"on {target.display}?"
        )
    return f"Add {roles} to {names.database} on {target.display}?"


def _run_phases(
    connector: Connector,
    maintenance: psycopg.Connection,
    phases: Sequence[Phase],
    owner: str,
    flag: LiveFlag,
) -> None:
    """Run each phase in order; the last, on Connection 1, gives the owner back.

    Once the roles may exist, the owner is given back even when an earlier
    phase fails, so a failed run never leaves the admin able to become it.
    """
    *steps, give_back = phases
    try:
        _run_steps(connector, maintenance, steps, owner, flag)
    except BaseException:
        if flag.may_be_live:
            _give_back_after_failure(maintenance, give_back, owner)
        raise
    run_phase(maintenance, give_back, owner)


def _give_back_after_failure(
    maintenance: psycopg.Connection, give_back: Phase, owner: str
) -> None:
    with interrupts_ignored():
        for statement in give_back.statements:
            try:
                execute(maintenance, statement, owner)
            except ProvisioningError:
                logger.exception(
                    "Could not %s after a failed create", statement.purpose
                )


def _run_steps(
    connector: Connector,
    maintenance: psycopg.Connection,
    phases: Sequence[Phase],
    owner: str,
    flag: LiveFlag,
) -> None:
    """Run each phase on its connection; close Connection 2 before returning to 1."""
    database_conn: psycopg.Connection | None = None
    try:
        for phase in phases:
            if phase.database == MAINTENANCE_DATABASE:
                if database_conn is not None:
                    database_conn.close()
                    database_conn = None
                conn = maintenance
            else:
                database_conn = database_conn or connector.connect(phase.database)
                conn = database_conn
            run_phase(
                conn,
                phase,
                owner,
                before_commit=flag.mark if phase.transaction else None,
            )
    finally:
        if database_conn is not None:
            database_conn.close()


def _verify_new(
    connector: Connector,
    names: Names,
    scope: Scope,
    passwords: Mapping[str, RolePassword],
    options: VerifyOptions,
) -> list[Check]:
    with connector.connect(names.database) as conn:
        checks = verify_catalog(conn, names, scope, options)
    plaintext = {kind: password.password for kind, password in passwords.items()}
    checks.extend(verify_logins(connector, names, plaintext, options))
    return checks
