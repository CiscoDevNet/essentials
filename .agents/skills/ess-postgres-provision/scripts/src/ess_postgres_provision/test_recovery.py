"""The `teardown` and `rotate` command lines a run prints for a person to run."""

from ess_postgres_provision.conftest import ADMIN
from ess_postgres_provision.connection import Target
from ess_postgres_provision.naming import ROLE_KINDS, derive_names, with_existing
from ess_postgres_provision.recovery import recovery_command, role_flags


def test_recovery_command_echoes_database_but_not_schema() -> None:
    names = with_existing(derive_names("myapp"), "legacy", "public")
    target = Target("db.example.com", 5432, ADMIN, allow_insecure=False)

    command = recovery_command("teardown", target, names, ["--role", "reader"])

    assert command == (
        "ess-postgres-provision teardown myapp --host db.example.com --port 5432 "
        f"--admin-user {ADMIN} --database legacy --role reader"
    )


def test_role_flags_are_empty_for_all_four_roles() -> None:
    assert role_flags(ROLE_KINDS) == []
    assert role_flags(["app", "reader"]) == ["--role", "app", "--role", "reader"]
