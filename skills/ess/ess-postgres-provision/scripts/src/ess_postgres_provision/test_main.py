"""The CLI surface: write safety, argument checks, and exit codes."""

from typing import Any

import pytest
from click.testing import CliRunner

from ess_postgres_provision import __main__ as cli
from ess_postgres_provision.exceptions import (
    DeliveryError,
    PreflightError,
    ProvisioningError,
    Terminated,
    VerificationError,
)
from ess_postgres_provision.naming import ROLE_KINDS
from ess_postgres_provision.ui import Ui

_TARGET = ["--host", "localhost", "--admin-user", "db_provisioner"]


class _FakeCreate:
    """Stands in for `create`: records the `Ui`, prompts unless a dry run."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[Any, Any, Ui]] = []
        self.confirmed = False
        self._error = error

    def __call__(self, _connector: Any, names: Any, options: Any, ui: Ui) -> None:
        self.calls.append((names, options, ui))
        if self._error is not None:
            raise self._error
        if not ui.dry_run:
            ui.confirm("Create?")
            self.confirmed = True


@pytest.fixture
def fake_create(monkeypatch: pytest.MonkeyPatch) -> _FakeCreate:
    fake = _FakeCreate()
    monkeypatch.setattr(cli, "create", fake)
    return fake


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.main, list(args))


def test_dry_run_reaches_the_command_and_needs_no_consent(
    fake_create: _FakeCreate,
) -> None:
    result = _invoke("--dry-run", "create", "billing", *_TARGET)

    assert result.exit_code == 0
    ((names, _options, ui),) = fake_create.calls
    assert names.base == "billing"
    assert ui.dry_run
    assert not fake_create.confirmed


def test_yes_skips_the_prompt_without_a_tty(fake_create: _FakeCreate) -> None:
    result = _invoke("create", "billing", *_TARGET, "--yes")

    assert result.exit_code == 0
    assert fake_create.confirmed


def test_a_write_without_a_tty_or_yes_is_refused(fake_create: _FakeCreate) -> None:
    result = _invoke("create", "billing", *_TARGET)

    assert result.exit_code == 2
    assert "pass --yes" in result.stderr
    assert not fake_create.confirmed


def test_dry_run_wins_over_yes(fake_create: _FakeCreate) -> None:
    result = _invoke("--dry-run", "create", "billing", *_TARGET, "--yes")

    assert result.exit_code == 0
    assert fake_create.calls[0][2].dry_run
    assert not fake_create.confirmed


def test_options_reach_the_command(fake_create: _FakeCreate) -> None:
    _invoke(
        "create",
        "billing",
        *_TARGET,
        "--yes",
        "--extension",
        "pg_trgm",
        "--digits",
        "6",
        "--no-reader-read-only",
        "--reader-statement-timeout",
        "0",
    )
    options = fake_create.calls[0][1]

    assert options.extensions == ("pg_trgm",)
    assert options.delivery.digits == 6
    assert not options.guards.read_only
    assert options.guards.statement_timeout is None
    assert options.guards.idle_in_transaction_timeout == "60s"


@pytest.mark.parametrize(
    "args",
    [
        ["create", "Billing", *_TARGET],
        ["create", "pg_billing", *_TARGET],
        ["create", "billing", *_TARGET, "--digits", "3"],
        ["create", "billing", "--host", "localhost"],
        ["create", "billing", *_TARGET, "--sink", "keychain"],
        ["rotate", "billing", *_TARGET, "--role", "admin"],
    ],
    ids=["uppercase", "pg prefix", "few digits", "no admin", "bad sink", "bad role"],
)
def test_usage_errors_exit_2_before_connecting(
    fake_create: _FakeCreate, args: list[str]
) -> None:
    result = _invoke(*args)

    assert result.exit_code == 2
    assert fake_create.calls == []


@pytest.mark.parametrize(
    ("error", "exit_code"),
    [
        (PreflightError("refused"), 3),
        (ProvisioningError("failed"), 1),
        (VerificationError("mismatch"), 1),
        (DeliveryError("lost"), 4),
        (Terminated(), 143),
    ],
    ids=["preflight", "provisioning", "verification", "delivery", "sigterm"],
)
def test_domain_errors_map_to_their_exit_codes(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, exit_code: int
) -> None:
    monkeypatch.setattr(cli, "create", _FakeCreate(error))

    result = _invoke("create", "billing", *_TARGET, "--yes")

    assert result.exit_code == exit_code


def test_verify_offers_no_dry_run_or_yes() -> None:
    result = _invoke("verify", "billing", *_TARGET, "--yes")

    assert result.exit_code == 2
    assert "no such option" in result.stderr.lower()


# === Adding and removing roles ===


def test_create_defaults_to_all_four_roles(fake_create: _FakeCreate) -> None:
    _invoke("create", "billing", *_TARGET, "--yes")
    names, options, _ui = fake_create.calls[0]

    assert options.kinds == ROLE_KINDS
    assert options.table_owners == ()
    assert not names.overridden


def test_create_passes_roles_and_the_existing_database(
    fake_create: _FakeCreate,
) -> None:
    result = _invoke(
        "create",
        "myapp",
        *_TARGET,
        "--yes",
        "--role",
        "reader",
        "--role",
        "app",
        "--database",
        "legacy",
        "--schema",
        "public",
        "--table-owner",
        "legacy_django",
        "--table-owner",
        "legacy_etl",
    )
    names, options, _ui = fake_create.calls[0]

    assert result.exit_code == 0, result.output
    assert options.kinds == ("reader", "app")
    assert options.table_owners == ("legacy_django", "legacy_etl")
    assert (names.database, names.schema, names.reader) == (
        "legacy",
        "public",
        "myapp_reader",
    )


@pytest.mark.parametrize(
    "args",
    [
        ["create", "myapp", *_TARGET, "--database", "postgres"],
        ["create", "myapp", *_TARGET, "--schema", "pg_catalog"],
        ["create", "myapp", *_TARGET, "--role", "admin"],
        ["teardown", "myapp", *_TARGET, "--role", "reader", "--terminate-sessions"],
    ],
    ids=["reserved database", "system schema", "bad role", "role and terminate"],
)
def test_role_and_database_usage_errors_exit_2(
    fake_create: _FakeCreate, args: list[str]
) -> None:
    result = _invoke(*args)

    assert result.exit_code == 2
    assert fake_create.calls == []


def test_teardown_role_reaches_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, Any]] = []

    def fake_teardown(_connector: Any, names: Any, options: Any, _ui: Ui) -> list[str]:
        calls.append((names, options))
        return ["role myapp_reader"]

    monkeypatch.setattr(cli, "teardown", fake_teardown)

    result = _invoke(
        "teardown",
        "myapp",
        *_TARGET,
        "--yes",
        "--role",
        "reader",
        "--database",
        "legacy",
    )

    ((names, options),) = calls
    assert result.exit_code == 0, result.output
    assert options.kinds == ("reader",)
    assert names.database == "legacy"
    assert "Dropped role myapp_reader" in result.output


@pytest.mark.parametrize(
    ("args", "kinds"),
    [([], None), (["--role", "reader"], ("reader",))],
    ids=["default", "reader"],
)
def test_rotate_and_verify_default_to_the_roles_found(
    monkeypatch: pytest.MonkeyPatch, args: list[str], kinds: tuple[str, ...] | None
) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(cli, "rotate", lambda _c, _n, options, _u: seen.append(options))
    monkeypatch.setattr(
        cli, "verify", lambda _c, _n, options: seen.append(options) or []
    )

    _invoke("rotate", "billing", *_TARGET, "--yes", *args)
    _invoke("verify", "billing", *_TARGET, *args)

    assert [options.kinds for options in seen] == [kinds, kinds]
