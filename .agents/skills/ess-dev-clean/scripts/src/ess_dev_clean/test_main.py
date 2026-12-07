import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

import ess_dev_clean.__main__ as cli_module
from ess_dev_clean.__main__ import main
from ess_dev_clean.cleaners import CLEANERS
from ess_dev_clean.conftest import FakeTools, make_tree
from ess_dev_clean.exceptions import EXIT_FAILED, EXIT_USAGE


def _invoke(*args: str, stdin: str | None = None) -> Result:
    return CliRunner().invoke(main, list(args), input=stdin)


def _records(result: Result) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture
def project(home: Path) -> Path:
    make_tree(home, "code/app/package.json", "code/app/node_modules/left-pad/index.js")
    return home / "code" / "app" / "node_modules"


@pytest.mark.parametrize("command", [[], ["list"], ["audit"], ["clean"]])
def test_every_help_has_examples(command: list[str]) -> None:
    result = _invoke(*command, "--help")
    assert result.exit_code == 0
    assert "Examples:" in result.stdout


def test_run_without_a_cleaner_prints_help_and_exits_2(home: Path) -> None:
    result = _invoke("clean")
    assert result.exit_code == EXIT_USAGE
    assert result.stdout == ""
    assert "Examples:" in result.stderr
    assert "ess-dev-clean clean --dry-run node-modules" in result.stderr


def test_unknown_cleaner_is_a_json_usage_error(home: Path) -> None:
    result = _invoke("--json", "clean", "--dry-run", "nodemodules")
    assert result.exit_code == EXIT_USAGE
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "unknown_cleaner"
    assert "node-modules" in error["allowed"]
    assert "all" in error["allowed"]


def test_json_and_plain_conflict() -> None:
    assert _invoke("--json", "--plain", "list").exit_code == EXIT_USAGE


def test_list_is_json_lines_when_piped() -> None:
    records = _records(_invoke("list"))
    assert [record["cleaner"] for record in records] == [
        cleaner.name for cleaner in CLEANERS
    ]
    assert set(records[0]) == {"cleaner", "group", "description"}


def test_dry_run_deletes_nothing_and_runs_no_command(
    home: Path, project: Path, tools: FakeTools
) -> None:
    tools.probes[("cache", "dir")] = "/cache/uv\n"
    result = _invoke("clean", "--dry-run", "node-modules", "uv")
    assert result.exit_code == 0, result.stderr
    assert project.exists()
    assert not tools.runs
    records = _records(result)
    assert {(record["cleaner"], record["status"]) for record in records} == {
        ("node-modules", "planned"),
        ("uv", "planned"),
    }
    assert "Dry run" in result.stderr
    assert "Dry run" not in result.stdout


def test_yes_deletes_and_runs_each_command(
    home: Path, project: Path, tools: FakeTools
) -> None:
    tools.probes[("info", "--format", "{{.ServerVersion}}")] = "29\n"
    tools.probes[
        ("images", "-f", "dangling=true", "--format", "{{.ID}}\t{{.Size}}")
    ] = "abc\t1MB\n"
    result = _invoke("clean", "--yes", "node-modules", "docker")
    assert result.exit_code == 0, result.stderr
    assert not project.exists()
    assert tools.runs == [
        ["/fake/bin/docker", "builder", "prune", "-f"],
        ["/fake/bin/docker", "rmi", "abc"],
    ]
    assert [record["status"] for record in _records(result)] == [
        "deleted",
        "ran",
        "ran",
    ]


@pytest.mark.parametrize(
    ("before_kb", "after_kb", "expected"),
    [
        (1_000, 3_048, "Disk free space rose by 2.0 MB"),
        (3_048, 1_000, "Disk free space fell by 2.0 MB"),
        (1_000, 1_000, "Disk free space did not change"),
    ],
)
def test_a_real_run_reports_the_measured_change_in_free_space(  # noqa: PLR0913 -- pytest fixtures plus parameters
    home: Path,
    project: Path,
    tools: FakeTools,
    monkeypatch: pytest.MonkeyPatch,
    before_kb: int,
    after_kb: int,
    expected: str,
) -> None:
    readings = iter([before_kb, after_kb])
    monkeypatch.setattr(cli_module, "_free_kb", lambda: next(readings))
    result = _invoke("clean", "--yes", "node-modules")
    assert result.exit_code == 0, result.stderr
    assert f"{expected} (planned: up to " in result.stderr
    assert "Disk free space" not in result.stdout


def test_audit_shows_skipped_folders_and_deletes_nothing(
    home: Path, project: Path, tools: FakeTools
) -> None:
    make_tree(home, ".tool/package.json", ".tool/node_modules/x/index.js")
    result = _invoke("audit", "node-modules")
    assert result.exit_code == 0, result.stderr
    assert project.exists()
    assert not tools.runs
    statuses = {
        Path(r["target"]).relative_to(home).as_posix(): r["status"]
        for r in _records(result)
    }
    assert statuses == {
        "code/app/node_modules": "planned",
        ".tool/node_modules": "skipped",
    }
    assert "Audit only" in result.stderr


def test_audit_without_a_cleaner_audits_all_without_prompting(
    home: Path, tools: FakeTools
) -> None:
    result = _invoke("audit")
    assert result.exit_code == 0, result.stderr
    assert not tools.runs
    folder_cleaners = {c.name for c in CLEANERS if c.group != "scan"}
    assert {record["cleaner"] for record in _records(result)} == folder_cleaners


def test_without_yes_or_a_terminal_exits_2_before_scanning(
    home: Path, project: Path, tools: FakeTools
) -> None:
    result = _invoke("clean", "node-modules")
    assert result.exit_code == EXIT_USAGE
    assert "--yes" in result.stderr
    assert result.stdout == ""
    assert project.exists()


def test_explicit_json_requires_yes(home: Path, project: Path) -> None:
    result = _invoke("--json", "clean", "node-modules")
    assert result.exit_code == EXIT_USAGE
    assert "--json requires --yes" in result.stderr


@pytest.mark.parametrize("extra", [[], ["--quiet"]])
def test_a_failed_action_exits_1_with_a_json_error_on_stderr(
    home: Path, tools: FakeTools, extra: list[str]
) -> None:
    tools.fail_runs = True
    tools.probes[("cache", "dir")] = "/cache/uv\n"
    result = _invoke("clean", "--yes", *extra, "uv")
    assert result.exit_code == EXIT_FAILED
    assert result.stdout == ""
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["code"] == "actions_failed"
    assert "1 action(s) failed" in error["message"]
    assert "/cache/uv: boom" in error["message"]
    if extra:
        assert len(result.stderr.splitlines()) == 1


def test_failures_are_not_stdout_records_but_successes_are(
    home: Path, project: Path, tools: FakeTools
) -> None:
    tools.fail_runs = True
    tools.probes[("cache", "dir")] = "/cache/uv\n"
    result = _invoke("clean", "--yes", "node-modules", "uv")
    assert result.exit_code == EXIT_FAILED
    (record,) = _records(result)
    assert (record["cleaner"], record["status"]) == ("node-modules", "deleted")


def test_list_piped_into_run_selects_the_same_cleaners(
    home: Path, tools: FakeTools
) -> None:
    listed = _invoke("list").stdout
    folders = "\n".join(
        line for line in listed.splitlines() if '"group": "folder"' in line
    )
    result = _invoke("clean", "--dry-run", "-", stdin=folders)
    assert result.exit_code == 0, result.stderr
    expected = {cleaner.name for cleaner in CLEANERS if cleaner.group == "folder"}
    assert {record["cleaner"] for record in _records(result)} == expected


def test_stdin_accepts_plain_names(home: Path, tools: FakeTools) -> None:
    result = _invoke("clean", "--dry-run", "-", stdin="selenium\n\nact\n")
    assert {record["cleaner"] for record in _records(result)} == {"selenium", "act"}


def test_stdin_bad_json_is_a_usage_error(home: Path) -> None:
    result = _invoke("clean", "--dry-run", "-", stdin='{"cleaner": \n')
    assert result.exit_code == EXIT_USAGE
    assert "stdin line 1" in result.stderr


@pytest.mark.parametrize(
    "value", ["30", "P1M", "7D", "1.5h", "0d", "PT0S", "yesterday"]
)
def test_until_rejects_values_outside_the_time_rule(home: Path, value: str) -> None:
    result = _invoke("clean", "--dry-run", "--until", value, "node-modules")
    assert result.exit_code == EXIT_USAGE
    assert "--until" in result.stderr


def test_until_reports_the_resolved_utc_time(home: Path, project: Path) -> None:
    result = _invoke("audit", "--until", "2026-11-24T05:00:00Z", "node-modules")
    assert result.exit_code == 0, result.stderr
    assert "modified before 2026-11-24T05:00:00Z" in result.stderr


def test_root_outside_home_is_refused(home: Path, tmp_path: Path) -> None:
    result = _invoke("clean", "--dry-run", "--root", str(tmp_path), "node-modules")
    assert result.exit_code == EXIT_USAGE
    assert "inside" in result.stderr


def test_plain_output_is_tab_separated(home: Path, project: Path) -> None:
    result = _invoke("--plain", "clean", "--dry-run", "node-modules")
    (line,) = result.stdout.splitlines()
    fields = line.split("\t")
    assert fields[:3] == ["node-modules", "dir", str(project)]
    assert fields[5] == "planned"
