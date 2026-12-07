import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ess_dev_clean.conftest import make_tree
from ess_dev_clean.exceptions import OutsideHomeError
from ess_dev_clean.scan import (
    ScanOptions,
    dir_size_kb,
    overlaps_exclude,
    plan_scan,
    resolve_root,
)

ALL_SCAN = ["node-modules", "python-caches", "venvs", "builds"]


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


def _plan(
    home: Path, cleaners: list[str] = ALL_SCAN, **options: object
) -> dict[str, str]:
    """Map each planned or skipped path, relative to home, to its status."""
    scan = ScanOptions(root=home, home=home, **options)  # type: ignore[arg-type]
    return {
        str(Path(action.target).relative_to(home)): "skipped"
        if action.skipped
        else action.cleaner
        for action in plan_scan(cleaners, scan)
    }


def test_node_modules_needs_package_json(home: Path) -> None:
    make_tree(
        home,
        "app/package.json",
        "app/node_modules/left-pad/index.js",
        "app/node_modules/left-pad/node_modules/inner/index.js",
        "orphan/node_modules/tool/index.js",
    )
    assert _plan(home) == {"app/node_modules": "node-modules"}


def test_node_modules_inside_hidden_dirs_are_skipped(home: Path) -> None:
    make_tree(
        home,
        "notes/vault/.opencode/package.json",
        "notes/vault/.opencode/node_modules/plugin/index.js",
        "code/web/.next/standalone/package.json",
        "code/web/.next/standalone/node_modules/react/index.js",
        "code/web/package.json",
        "code/web/node_modules/react/index.js",
    )
    assert _plan(home, ["node-modules"]) == {"code/web/node_modules": "node-modules"}
    assert _plan(home, ["node-modules"], audit=True) == {
        "code/web/node_modules": "node-modules",
        "code/web/.next/standalone/node_modules": "skipped",
        "notes/vault/.opencode/node_modules": "skipped",
    }


def test_a_dry_run_counts_what_it_leaves_alone_on_stderr(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_tree(home, "vault/.opencode/package.json", "vault/.opencode/node_modules/a")
    assert _plan(home, ["node-modules"]) == {}
    err = capsys.readouterr().err
    assert "Left 1 director(ies) alone (1 inside a hidden folder)" in err
    assert "ess-dev-clean audit node-modules" in err


def test_audit_also_reports_hidden_home_folders_and_recent_dirs(home: Path) -> None:
    make_tree(
        home,
        ".config/tool/package.json",
        ".config/tool/node_modules/a/index.js",
        ".local/lib/pkg/__pycache__/a.pyc",
        "code/new/__pycache__/a.pyc",
    )
    assert _plan(home) == {"code/new/__pycache__": "python-caches"}
    reasons = {
        str(Path(action.target).relative_to(home)): action.reason
        for action in plan_scan(
            ALL_SCAN,
            ScanOptions(root=home, home=home, until=_days_ago(30), audit=True),
        )
    }
    assert reasons == {
        ".config/tool/node_modules": "inside a hidden folder",
        ".local/lib/pkg/__pycache__": "in a hidden folder under home",
        "code/new/__pycache__": "modified at or after --until",
    }


def test_scan_never_enters_a_tagged_cache_directory(home: Path) -> None:
    make_tree(home, "code/cache/CACHEDIR.TAG", "code/cache/pkg/__pycache__/a.pyc")
    assert _plan(home) == {}


def test_a_hidden_root_is_cleaned_like_any_other(home: Path) -> None:
    make_tree(home, ".config/app/__pycache__/a.pyc")
    scan = ScanOptions(root=home / ".config", home=home, audit=True)
    (action,) = plan_scan(["python-caches"], scan)
    assert action.reason is None


def test_python_caches_match_by_name(home: Path) -> None:
    make_tree(
        home, "proj/pkg/__pycache__/a.pyc", "proj/.ruff_cache/x", "proj/.pytest_cache/y"
    )
    assert _plan(home) == {
        "proj/.pytest_cache": "python-caches",
        "proj/.ruff_cache": "python-caches",
        "proj/pkg/__pycache__": "python-caches",
    }


def test_venvs_need_a_lockfile(home: Path) -> None:
    make_tree(
        home,
        "locked/uv.lock",
        "locked/.venv/pyvenv.cfg",
        "poetry/poetry.lock",
        "poetry/venv/pyvenv.cfg",
        "loose/.venv/pyvenv.cfg",
        "notvenv/.venv/readme.txt",
    )
    assert _plan(home) == {"locked/.venv": "venvs", "poetry/venv": "venvs"}
    assert _plan(home, audit=True)["loose/.venv"] == "skipped"


def test_builds_need_their_project_file(home: Path) -> None:
    make_tree(
        home,
        "web/package.json",
        "web/.next/build.js",
        "rust/Cargo.toml",
        "rust/target/debug/bin",
        "java/target/classes/A.class",
        "py/pyproject.toml",
        "py/htmlcov/index.html",
    )
    assert _plan(home) == {
        "py/htmlcov": "builds",
        "rust/target": "builds",
        "web/.next": "builds",
    }


def test_only_named_cleaners_match(home: Path) -> None:
    make_tree(
        home, "app/package.json", "app/node_modules/a/b.js", "app/src/__pycache__/c.pyc"
    )
    assert _plan(home, ["python-caches"]) == {"app/src/__pycache__": "python-caches"}


def test_skips_hidden_dirs_under_home_and_system_trees(home: Path) -> None:
    make_tree(
        home,
        ".nvm/versions/package.json",
        ".nvm/versions/node_modules/npm/index.js",
        "Library/proj/__pycache__/a.pyc",
        "code/.hidden/__pycache__/a.pyc",
    )
    assert _plan(home) == {"code/.hidden/__pycache__": "python-caches"}


def test_exclude_skips_a_tree(home: Path) -> None:
    make_tree(home, "keep/__pycache__/a.pyc", "drop/__pycache__/a.pyc")
    assert _plan(home, excludes=(home / "keep",)) == {
        "drop/__pycache__": "python-caches"
    }


def test_exclude_inside_a_matched_dir_keeps_the_whole_dir(home: Path) -> None:
    make_tree(
        home,
        "app/package.json",
        "app/node_modules/keep/x.js",
        "app/node_modules/other/y.js",
    )
    keep = home / "app" / "node_modules" / "keep"
    assert _plan(home, excludes=(keep,)) == {}
    assert _plan(home, excludes=(keep,), audit=True) == {"app/node_modules": "skipped"}
    (action,) = plan_scan(
        ["node-modules"],
        ScanOptions(root=home, home=home, excludes=(keep,), audit=True),
    )
    assert action.reason == "contains an --exclude path"
    assert action.root is None
    assert keep.is_dir()


def test_exclude_equal_to_the_root_plans_nothing(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_tree(home, "app/__pycache__/a.pyc")
    root = home / "app"
    scan = ScanOptions(root=root, home=home, excludes=(root,))
    assert plan_scan(["python-caches"], scan) == []
    assert "is excluded" in capsys.readouterr().err


def test_exclude_of_a_parent_of_the_root_plans_nothing(home: Path) -> None:
    make_tree(home, "code/app/__pycache__/a.pyc")
    scan = ScanOptions(root=home / "code" / "app", home=home, excludes=(home / "code",))
    assert plan_scan(["python-caches"], scan) == []


def test_exclude_may_use_a_tilde(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_tree(home, "keep/__pycache__/a.pyc", "drop/__pycache__/a.pyc")
    assert _plan(home, excludes=(Path("~/keep"),)) == {
        "drop/__pycache__": "python-caches"
    }


def test_overlaps_exclude_covers_equal_inside_and_ancestor(tmp_path: Path) -> None:
    excludes = {tmp_path / "a" / "b"}
    assert overlaps_exclude(tmp_path / "a" / "b", excludes)
    assert overlaps_exclude(tmp_path / "a" / "b" / "c", excludes)
    assert overlaps_exclude(tmp_path / "a", excludes)
    assert not overlaps_exclude(tmp_path / "a" / "other", excludes)


def test_until_leaves_recent_dirs(home: Path) -> None:
    make_tree(home, "old/__pycache__/a.pyc", "new/__pycache__/a.pyc")
    stale = time.time() - timedelta(days=60).total_seconds()
    os.utime(home / "old/__pycache__", (stale, stale))
    assert _plan(home, until=_days_ago(30)) == {"old/__pycache__": "python-caches"}


def test_until_is_exclusive(home: Path) -> None:
    make_tree(home, "p/__pycache__/a.pyc")
    mtime = int(time.time()) - 3600
    os.utime(home / "p/__pycache__", (mtime, mtime))
    at_mtime = datetime.fromtimestamp(mtime, UTC)
    assert _plan(home, until=at_mtime) == {}
    assert _plan(home, until=at_mtime + timedelta(seconds=1)) == {
        "p/__pycache__": "python-caches"
    }


def test_dir_actions_carry_size_and_root(home: Path) -> None:
    make_tree(home, "p/__pycache__/a.pyc")
    (action,) = plan_scan(["python-caches"], ScanOptions(root=home, home=home))
    assert action.size_kb is not None
    assert action.size_kb > 0
    assert action.root == home


def test_dir_size_counts_nested_files(tmp_path: Path) -> None:
    make_tree(tmp_path, "a/1", "a/b/2", "a/b/c/3")
    assert dir_size_kb(tmp_path / "a") >= dir_size_kb(tmp_path / "a" / "b") > 0


def test_root_must_be_inside_home(home: Path, tmp_path: Path) -> None:
    assert resolve_root(home / "code", home) == home / "code"
    with pytest.raises(OutsideHomeError, match="inside"):
        resolve_root(tmp_path, home)
