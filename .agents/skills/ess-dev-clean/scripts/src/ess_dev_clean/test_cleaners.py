from pathlib import Path

import pytest

from ess_dev_clean.actions import Kind, Status
from ess_dev_clean.cleaners import (
    CLEANER_NAMES,
    CleanContext,
    clean_act,
    clean_docker,
    clean_huggingface,
    clean_npm,
    clean_pre_commit,
    clean_puppeteer,
    clean_selenium,
    clean_uv,
    select_cleaners,
)
from ess_dev_clean.conftest import FakeTools, make_tree
from ess_dev_clean.exceptions import UnknownCleanerError
from ess_dev_clean.scan import ScanOptions


def _ctx(home: Path, **env: str) -> CleanContext:
    return CleanContext(home=home, env=env, scan=ScanOptions(root=home, home=home))


def test_all_selects_every_cleaner_once_in_registry_order() -> None:
    assert select_cleaners(["all"]) == list(CLEANER_NAMES)
    assert select_cleaners(["all", "node-modules"]) == list(CLEANER_NAMES)
    assert select_cleaners(["docker", "node-modules", "docker"]) == [
        "node-modules",
        "docker",
    ]


def test_unknown_cleaner_lists_allowed_names() -> None:
    with pytest.raises(UnknownCleanerError) as caught:
        select_cleaners(["node_modules"])
    assert caught.value.allowed == [*CLEANER_NAMES, "all"]


def test_uv_plans_prune_with_cache_size(home: Path, tools: FakeTools) -> None:
    tools.probes[("cache", "dir")] = "/cache/uv\n"
    tools.probes[("cache", "size", "--preview-features", "cache-size")] = "2048\n"
    (action,) = clean_uv(_ctx(home))
    assert (action.kind, action.target, action.size_kb) == (
        Kind.UV_PRUNE,
        "/cache/uv",
        2,
    )
    assert action.command == ("/fake/bin/uv", "cache", "prune")


def test_uv_prune_fails_fast_on_a_held_lock(home: Path, tools: FakeTools) -> None:
    (action,) = clean_uv(_ctx(home))
    assert action.env == (("UV_LOCK_TIMEOUT", "10"),)
    assert (
        action.record(Status.PLANNED)["command"] == "UV_LOCK_TIMEOUT=10 uv cache prune"
    )


def test_uv_skips_while_other_uv_processes_run(home: Path, tools: FakeTools) -> None:
    tools.probes[("cache", "size", "--preview-features", "cache-size")] = "2048\n"
    tools.probes[("-ww", "-Ao", "pid=,command=")] = (
        "  101 /bin/zsh -l\n"
        "67295 /opt/homebrew/bin/uv tool uvx mcp-proxy-for-aws@1.7.0 https://x --a\n"
        "  202 uvx ruff check .\n"
        "  303 /usr/bin/uvicorn app:main\n"
    )
    (action,) = clean_uv(_ctx(home))
    assert (action.skipped, action.size_kb) == (True, 2)
    assert action.reason == (
        "other uv processes hold the cache lock; stop them first: "
        "67295 uv tool uvx mcp-proxy-for-aws@1.7.0; 202 uvx ruff check ."
    )


def test_uv_skips_when_started_by_uv(home: Path, tools: FakeTools) -> None:
    (action,) = clean_uv(_ctx(home, UV="/fake/bin/uv"))
    assert action.reason is not None
    assert action.reason.startswith("running under uv")
    assert not tools.runs


def test_missing_tool_is_skipped(home: Path, tools: FakeTools) -> None:
    tools.installed.clear()
    for clean in (clean_uv, clean_npm, clean_pre_commit, clean_docker):
        (action,) = clean(_ctx(home))
        assert action.reason is not None
        assert action.reason.endswith("not installed")


def test_pre_commit_honors_pre_commit_home(home: Path, tools: FakeTools) -> None:
    make_tree(home, "pc/repo1/x")
    (action,) = clean_pre_commit(_ctx(home, PRE_COMMIT_HOME=str(home / "pc")))
    assert action.target == str(home / "pc")
    assert action.command == ("/fake/bin/pre-commit", "gc")
    assert not tools.runs


def test_npm_cleans_the_configured_cache(home: Path, tools: FakeTools) -> None:
    make_tree(home, "npmcache/_cacache/index-v5/a")
    tools.probes[("config", "get", "cache")] = f"{home / 'npmcache'}\n"
    (action,) = clean_npm(_ctx(home))
    assert action.target == str(home / "npmcache" / "_cacache")
    assert action.command == ("/fake/bin/npm", "cache", "clean", "--force")


def test_npm_with_empty_cache_is_skipped(home: Path, tools: FakeTools) -> None:
    tools.probes[("config", "get", "cache")] = f"{home / 'npmcache'}\n"
    (action,) = clean_npm(_ctx(home))
    assert action.reason == "nothing to clean"


def test_docker_skips_when_daemon_is_down(home: Path, tools: FakeTools) -> None:
    (action,) = clean_docker(_ctx(home))
    assert action.reason == "docker daemon not running"


def test_docker_plans_builder_prune_and_each_dangling_image(
    home: Path, tools: FakeTools
) -> None:
    tools.probes[("info", "--format", "{{.ServerVersion}}")] = "29.2.1\n"
    tools.probes[("builder", "du")] = (
        "ID\tSIZE\nabc\t1GB\nReclaimable:\t2.048MB\nTotal:\t2MB\n"
    )
    tools.probes[
        ("images", "-f", "dangling=true", "--format", "{{.ID}}\t{{.Size}}")
    ] = "1111\t1.024kB\n2222\t0B\n"
    builder, first, second = clean_docker(_ctx(home))
    assert builder.command == ("/fake/bin/docker", "builder", "prune", "-f")
    assert builder.size_kb == 2_048_000 // 1024  # docker reports SI megabytes
    assert first.command == ("/fake/bin/docker", "rmi", "1111")
    assert (first.size_kb, second.target, second.size_kb) == (1, "2222", 0)


def test_puppeteer_keeps_the_newest_version(home: Path) -> None:
    base = home / ".cache" / "puppeteer"
    make_tree(
        base,
        "chrome/mac_arm-131.0.6778.204/a",
        "chrome/mac_arm-147.0.7727.57/a",
        "chrome/mac_arm-99.0.1/a",
        "chrome-headless-shell/mac_arm-147.0.7727.57/a",
    )
    targets = sorted(Path(action.target).name for action in clean_puppeteer(_ctx(home)))
    assert targets == ["mac_arm-131.0.6778.204", "mac_arm-99.0.1"]


def test_selenium_keeps_config_files_beside_downloads(home: Path) -> None:
    base = home / ".cache" / "selenium"
    make_tree(base, "chrome/143.0.0/chromedriver", "se-config.toml")
    targets = {Path(a.target).name for a in clean_selenium(_ctx(home))}
    assert targets == {"chrome"}


def test_huggingface_keeps_token_files(home: Path) -> None:
    hf = home / ".cache" / "huggingface"
    make_tree(hf, "hub/models--gpt2/x", "xet/chunk", "token", "stored_tokens")
    targets = {action.target for action in clean_huggingface(_ctx(home))}
    assert targets == {str(hf / "hub"), str(hf / "xet")}


def test_folder_cleaners_refuse_paths_outside_home(home: Path, tmp_path: Path) -> None:
    make_tree(tmp_path, "elsewhere/hub/x")
    (hub, _xet) = clean_huggingface(_ctx(home, HF_HOME=str(tmp_path / "elsewhere")))
    assert hub.reason is not None
    assert hub.reason.startswith("outside")


def test_act_reports_missing_caches_as_skipped(home: Path) -> None:
    make_tree(home, ".cache/act/actions-checkout@v4/x")
    act, actcache = clean_act(_ctx(home))
    assert act.reason is None
    assert actcache.reason == "nothing to clean"


def _ctx_excluding(home: Path, *excludes: Path, **env: str) -> CleanContext:
    scan = ScanOptions(root=home, home=home, excludes=excludes)
    return CleanContext(home=home, env=env, scan=scan)


def test_folder_cleaners_skip_directories_overlapping_an_exclude(home: Path) -> None:
    hf = home / ".cache" / "huggingface"
    make_tree(hf, "hub/models--gpt2/x", "xet/chunk")
    hub, xet = clean_huggingface(_ctx_excluding(home, hf / "hub" / "models--gpt2"))
    assert (hub.reason, xet.reason) == ("overlaps --exclude", None)
    hub, xet = clean_huggingface(_ctx_excluding(home, hf))
    assert (hub.reason, xet.reason) == ("overlaps --exclude", "overlaps --exclude")


def test_exclude_inside_a_puppeteer_version_keeps_that_version(home: Path) -> None:
    base = home / ".cache" / "puppeteer"
    make_tree(
        base,
        "chrome/mac_arm-99.0.1/a",
        "chrome/mac_arm-131.0.1/a",
        "chrome/mac_arm-147.0.1/a",
    )
    actions = clean_puppeteer(_ctx_excluding(home, base / "chrome" / "mac_arm-99.0.1"))
    assert {Path(a.target).name: a.reason for a in actions} == {
        "mac_arm-99.0.1": "overlaps --exclude",
        "mac_arm-131.0.1": None,
    }


def test_tool_cleaners_skip_caches_overlapping_an_exclude(
    home: Path, tools: FakeTools
) -> None:
    make_tree(home, "npmcache/_cacache/index-v5/a", "pc/repo1/x")
    tools.probes[("config", "get", "cache")] = f"{home / 'npmcache'}\n"
    tools.probes[("cache", "dir")] = f"{home / 'uvcache'}\n"
    ctx = _ctx_excluding(
        home,
        home / "npmcache" / "_cacache" / "index-v5",
        home / "pc",
        home / "uvcache" / "keep",
        PRE_COMMIT_HOME=str(home / "pc"),
    )
    for clean in (clean_npm, clean_pre_commit, clean_uv):
        (action,) = clean(ctx)
        assert action.reason == "overlaps --exclude"


def test_uv_without_a_probed_cache_dir_ignores_excludes(
    home: Path, tools: FakeTools
) -> None:
    (action,) = clean_uv(_ctx_excluding(home, home / "uvcache"))
    assert action.target == "uv cache"
    assert action.reason is None
