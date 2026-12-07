"""Tests for ess_cli: output modes, JSON errors, stdin targets, and the write guard."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import click
import pytest
from click.testing import CliRunner

from ess_cli import (
    CliError,
    ExitCode,
    configure_output,
    confirm_write,
    emit_plain,
    emit_records,
    error_for_http_status,
    exit_codes_epilog,
    json_mode,
    output_options,
    read_targets,
    to_json,
)


@click.group()
@output_options
@click.pass_context
def _cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    configure_output(ctx, as_json=as_json, plain=plain)


@_cli.command("list")
def _list() -> None:
    rows = [{"id": "1", "name": "alpha"}, {"id": "2", "name": "beta"}]
    if json_mode():
        emit_records(rows)
        return
    for row in rows:
        emit_plain(row["id"], row["name"])


@_cli.command("show")
@click.argument("targets", nargs=-1, required=True)
@click.option("--field", default="id", show_default=True)
def _show(targets: tuple[str, ...], field: str) -> None:
    emit_records({"id": target} for target in read_targets(targets, field))


@_cli.command("fail")
def _fail() -> None:
    raise CliError(
        "Group 9 not found.",
        code="not_found",
        hint="tool list",
        allowed=["1", "2"],
        exit_code=ExitCode.NOT_FOUND,
    )


@_cli.command("write")
@click.option("--dry-run", is_flag=True)
@click.option("--yes", "-y", is_flag=True)
def _write(dry_run: bool, yes: bool) -> None:
    confirm_write("Write?", yes=yes, dry_run=dry_run)
    click.echo("wrote" if not dry_run else "planned", err=True)


def test_piped_output_is_json_lines() -> None:
    result = CliRunner().invoke(_cli, ["list"])

    assert result.exit_code == 0
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records == [{"id": "1", "name": "alpha"}, {"id": "2", "name": "beta"}]


def test_plain_is_tab_separated() -> None:
    result = CliRunner().invoke(_cli, ["--plain", "list"])

    assert result.stdout.splitlines() == ["1\talpha", "2\tbeta"]


def test_json_and_plain_together_is_usage_error() -> None:
    result = CliRunner().invoke(_cli, ["--json", "--plain", "list"])

    assert result.exit_code == ExitCode.USAGE
    assert result.stdout == ""


def test_error_in_json_mode_writes_error_object_to_stderr() -> None:
    result = CliRunner().invoke(_cli, ["fail"])

    assert result.exit_code == ExitCode.NOT_FOUND
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error == {
        "code": "not_found",
        "message": "Group 9 not found.",
        "hint": "tool list",
        "allowed": ["1", "2"],
    }


def test_error_in_plain_mode_prints_hint() -> None:
    result = CliRunner().invoke(_cli, ["--plain", "fail"])

    assert result.exit_code == ExitCode.NOT_FOUND
    assert "Error: Group 9 not found." in result.stderr
    assert "Try: tool list" in result.stderr


def test_show_reads_its_own_list_output() -> None:
    runner = CliRunner()
    listed = runner.invoke(_cli, ["list"])
    shown = runner.invoke(_cli, ["show", "-"], input=listed.stdout)

    assert [json.loads(line)["id"] for line in shown.stdout.splitlines()] == ["1", "2"]


def test_show_accepts_plain_lines_and_skips_blanks() -> None:
    result = CliRunner().invoke(_cli, ["show", "-"], input="a\n\n  b  \n")

    assert [json.loads(line)["id"] for line in result.stdout.splitlines()] == [
        "a",
        "b",
    ]


def test_show_malformed_json_is_usage_error_with_line_number() -> None:
    result = CliRunner().invoke(_cli, ["show", "-"], input='a\n{"id":\n')

    assert result.exit_code == ExitCode.USAGE
    assert "stdin line 2" in result.stderr


def test_show_missing_field_lists_available_keys() -> None:
    result = CliRunner().invoke(_cli, ["show", "-"], input='{"name": "x"}\n')

    assert result.exit_code == ExitCode.USAGE
    assert "name" in result.stderr


def test_write_without_terminal_requires_yes() -> None:
    result = CliRunner().invoke(_cli, ["write"])

    assert result.exit_code == ExitCode.USAGE
    assert "--yes" in result.stderr


def test_write_with_explicit_json_requires_yes() -> None:
    result = CliRunner().invoke(_cli, ["--json", "write"])

    assert result.exit_code == ExitCode.USAGE
    assert "--json requires --yes" in result.stderr


def test_write_yes_skips_prompt() -> None:
    result = CliRunner().invoke(_cli, ["write", "--yes"])

    assert result.exit_code == 0
    assert "wrote" in result.stderr


def test_dry_run_needs_no_confirmation() -> None:
    result = CliRunner().invoke(_cli, ["--json", "write", "--dry-run"])

    assert result.exit_code == 0
    assert "planned" in result.stderr


def test_to_json_renders_datetimes_as_utc_z() -> None:
    eastern = timezone(timedelta(hours=-5))
    record = {"at": datetime(2026, 11, 30, 13, 15, tzinfo=eastern)}

    assert to_json(record) == '{"at": "2026-11-30T18:15:00Z"}'


@pytest.mark.parametrize(
    ("status", "code", "exit_code"),
    [
        (401, "auth_required", ExitCode.AUTH),
        (403, "auth_required", ExitCode.AUTH),
        (404, "not_found", ExitCode.NOT_FOUND),
        (429, "transient", ExitCode.TRANSIENT),
        (503, "transient", ExitCode.TRANSIENT),
        (400, "http_error", ExitCode.FAILURE),
    ],
)
def test_error_for_http_status(status: int, code: str, exit_code: ExitCode) -> None:
    error = error_for_http_status(status, "boom")

    assert (error.code, error.exit_code) == (code, exit_code)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [((), "2  usage error"), ((ExitCode.AUTH,), "4  authentication")],
)
def test_exit_codes_epilog(extra: tuple[ExitCode, ...], expected: str) -> None:
    assert expected in exit_codes_epilog(*extra)
