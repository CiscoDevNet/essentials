import os
from pathlib import Path

import click
import pytest

from ess_dev_clean import actions as actions_module
from ess_dev_clean.actions import (
    Action,
    Kind,
    Status,
    apply_action,
    confirm_or_abort,
    skipped,
    summarize,
)
from ess_dev_clean.conftest import FakeTools, make_tree


def _preview(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    planned: list[Action],
) -> str:
    """Stderr printed before the prompt, which is stubbed to accept."""
    monkeypatch.setattr(actions_module, "check_can_confirm", lambda **_kw: None)
    seen: list[str] = []

    def fake_confirm(*_args: object, **_kwargs: object) -> bool:
        seen.append(capsys.readouterr().err)
        return True

    monkeypatch.setattr(click, "confirm", fake_confirm)
    confirm_or_abort(planned, yes=False, dry_run=False)
    (before_prompt,) = seen
    return before_prompt


def test_confirm_lists_targets_and_commands_before_prompting(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = [
        Action("node-modules", Kind.DIR, "/h/app/node_modules", 1),
        Action("uv", Kind.UV_PRUNE, "/c/uv", 1, command=("/b/uv", "cache", "prune")),
        skipped("npm", Kind.NPM_CACHE_CLEAN, "/c/npm", "npm not installed"),
    ]
    err = _preview(capsys, monkeypatch, planned)
    assert "/h/app/node_modules" in err
    assert "/c/uv  [uv cache prune]" in err
    assert "/c/npm" not in err


def test_confirm_caps_a_long_target_list(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = [Action("node-modules", Kind.DIR, f"/h/app{n}", 1) for n in range(25)]
    err = _preview(capsys, monkeypatch, planned)
    assert "/h/app19\n" in err
    assert "/h/app20" not in err
    assert "... and 5 more (use --dry-run for the full list)" in err


def test_record_has_every_key_and_short_command() -> None:
    action = Action(
        "uv", Kind.UV_PRUNE, "/c/uv", 5, command=("/opt/bin/uv", "cache", "prune")
    )
    assert action.record(Status.PLANNED) == {
        "cleaner": "uv",
        "kind": "uv_prune",
        "target": "/c/uv",
        "command": "uv cache prune",
        "size_kb": 5,
        "status": "planned",
        "reason": None,
    }


def test_apply_deletes_a_directory(tmp_path: Path) -> None:
    make_tree(tmp_path, "proj/node_modules/a/b.js")
    target = tmp_path / "proj" / "node_modules"
    action = Action("node-modules", Kind.DIR, str(target), 1, root=tmp_path)
    assert apply_action(action) == (Status.DELETED, None)
    assert not target.exists()


def test_apply_refuses_a_directory_outside_its_root(tmp_path: Path) -> None:
    make_tree(tmp_path, "outside/x", "root/y")
    action = Action(
        "act", Kind.DIR, str(tmp_path / "outside"), 1, root=tmp_path / "root"
    )
    status, reason = apply_action(action)
    assert status is Status.FAILED
    assert reason is not None
    assert (tmp_path / "outside").exists()


def test_apply_refuses_a_symlink(tmp_path: Path) -> None:
    make_tree(tmp_path, "real/x")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    action = Action("act", Kind.DIR, str(tmp_path / "link"), 1, root=tmp_path)
    assert apply_action(action) == (Status.FAILED, "no longer a directory")
    assert (tmp_path / "real" / "x").exists()


def test_apply_runs_the_planned_command(tools: FakeTools) -> None:
    action = Action(
        "npm", Kind.NPM_CACHE_CLEAN, "/c", 1, command=("/b/npm", "cache", "clean")
    )
    assert apply_action(action) == (Status.RAN, None)
    assert tools.runs == [["/b/npm", "cache", "clean"]]


def test_failed_command_reports_its_stderr(tools: FakeTools) -> None:
    tools.fail_runs = True
    action = Action("uv", Kind.UV_PRUNE, "/c", 1, command=("/b/uv", "cache", "prune"))
    assert apply_action(action) == (Status.FAILED, "boom")


def test_a_wrapped_error_becomes_one_line(tools: FakeTools) -> None:
    tools.fail_runs = True
    tools.stderr = (
        "error: Timeout (10s) when waiting for lock on `/c`, is\n"
        "       another uv process running? You can set `UV_LOCK_TIMEOUT`.\n"
    )
    action = Action("uv", Kind.UV_PRUNE, "/c", 1, command=("/b/uv", "cache", "prune"))
    assert apply_action(action) == (
        Status.FAILED,
        "error: Timeout (10s) when waiting for lock on `/c`, is "
        "another uv process running? You can set `UV_LOCK_TIMEOUT`.",
    )


def test_a_command_runs_with_its_extra_environment(tools: FakeTools) -> None:
    action = Action(
        "uv",
        Kind.UV_PRUNE,
        "/c",
        command=("/b/uv", "cache", "prune"),
        env=(("UV_LOCK_TIMEOUT", "10"),),
    )
    assert apply_action(action) == (Status.RAN, None)
    (env,) = tools.envs
    assert env is not None
    assert env["UV_LOCK_TIMEOUT"] == "10"
    assert env["HOME"] == os.environ["HOME"]


def test_summary_counts_runnable_actions_per_cleaner() -> None:
    actions = [
        Action("node-modules", Kind.DIR, "/a", 1024),
        Action("node-modules", Kind.DIR, "/b", 1024),
        skipped(
            "docker", Kind.DOCKER_BUILDER_PRUNE, "build cache", "docker not installed"
        ),
    ]
    assert summarize(actions) == [
        "  node-modules: 2 item(s), 2.0 MB",
        "  total: 2 item(s), 2.0 MB",
        "  skipped: 1 item(s), 0.0 KB",
    ]
