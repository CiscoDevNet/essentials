"""The cleaner registry and the tool and folder cleaners.

Every cleaner returns the actions it plans and never deletes anything
itself; `actions.apply_action` does that after confirmation. Tool cleaners
run the tool's own cleanup command, which knows what is still in use.
Folder cleaners delete specific cache directories, never a whole cache root,
because tools keep sign-in tokens beside their caches.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .actions import Action, Kind, skipped
from .exceptions import UnknownCleanerError
from .scan import (
    MATCHERS,
    ScanOptions,
    dir_size_kb,
    overlaps_exclude,
    plan_scan,
    resolved_excludes,
)

ALL = "all"

_OVERLAPS_EXCLUDE = "overlaps --exclude"

_KB = 1024
_DOCKER_UNITS = {
    "B": 1,
    "kB": 10**3,
    "KB": 10**3,
    "MB": 10**6,
    "GB": 10**9,
    "TB": 10**12,
}
_DOCKER_SIZE = re.compile(r"^([\d.]+)\s*([kKMGT]?B)$")

# uv's own default is 300 seconds; fail fast instead when the lock is taken.
_UV_LOCK_TIMEOUT_SECONDS = "10"
_UV_NAMES = frozenset({"uv", "uvx"})
_SHOWN_ARGS = 4
_SHOWN_HOLDERS = 3


@dataclass(frozen=True)
class Cleaner:
    """A named cleaner as shown by ``list``."""

    name: str
    group: str
    description: str

    def record(self) -> dict[str, str]:
        """The JSON record printed by ``list``."""
        return {
            "cleaner": self.name,
            "group": self.group,
            "description": self.description,
        }


CLEANERS: tuple[Cleaner, ...] = (
    Cleaner(
        "node-modules",
        "scan",
        "node_modules beside a package.json, outside hidden folders; "
        "npm, pnpm, or yarn install restores it",
    ),
    Cleaner(
        "python-caches",
        "scan",
        "__pycache__, .pytest_cache, .mypy_cache, .ruff_cache, .hypothesis, .tox, .nox",
    ),
    Cleaner(
        "venvs",
        "scan",
        ".venv and venv beside uv.lock or poetry.lock; "
        "uv sync or poetry install restores them",
    ),
    Cleaner(
        "builds",
        "scan",
        ".next, .nuxt, .svelte-kit, .turbo, .parcel-cache, .angular, "
        "Rust target, htmlcov",
    ),
    Cleaner("uv", "tool", "uv cache prune: cache entries nothing references"),
    Cleaner("pre-commit", "tool", "pre-commit gc: hook environments no config uses"),
    Cleaner("npm", "tool", "npm cache clean --force: the npm download cache"),
    Cleaner(
        "docker", "tool", "docker builder prune, and docker rmi for each dangling image"
    ),
    Cleaner(
        "puppeteer", "folder", "Puppeteer browser downloads except the newest of each"
    ),
    Cleaner("act", "folder", "act's cached actions and action cache"),
    Cleaner("selenium", "folder", "Selenium Manager's browser and driver downloads"),
    Cleaner(
        "huggingface", "folder", "Hugging Face hub and xet downloads; tokens are kept"
    ),
)

CLEANER_NAMES: tuple[str, ...] = tuple(cleaner.name for cleaner in CLEANERS)


@dataclass(frozen=True)
class CleanContext:
    """What every cleaner needs to know about the machine.

    Attributes:
        home: The home directory; folder cleaners only delete inside it.
        env: Environment variables that relocate tool caches.
        scan: Options for the scan cleaners.
    """

    home: Path
    env: Mapping[str, str]
    scan: ScanOptions

    @property
    def cache_home(self) -> Path:
        """``$XDG_CACHE_HOME``, or ``~/.cache``."""
        return self.env_path("XDG_CACHE_HOME") or self.home / ".cache"

    def env_path(self, name: str) -> Path | None:
        value = self.env.get(name)
        return Path(value).expanduser() if value else None


def select_cleaners(names: Iterable[str]) -> list[str]:
    """Expand ``all``, drop duplicates, and return names in registry order.

    Raises:
        UnknownCleanerError: A name is neither a cleaner nor ``all``.
    """
    wanted: set[str] = set()
    for name in names:
        if name == ALL:
            wanted.update(CLEANER_NAMES)
        elif name in CLEANER_NAMES:
            wanted.add(name)
        else:
            raise UnknownCleanerError(name, [*CLEANER_NAMES, ALL])
    return [name for name in CLEANER_NAMES if name in wanted]


def plan(names: list[str], ctx: CleanContext) -> list[Action]:
    """Plan every action for the named cleaners, scan cleaners first."""
    scan_names = [name for name in names if name in MATCHERS]
    actions = plan_scan(scan_names, ctx.scan) if scan_names else []
    for name in names:
        if name in _OTHER_CLEANERS:
            actions.extend(_OTHER_CLEANERS[name](ctx))
    return actions


# === Tool cleaners ===


def clean_uv(ctx: CleanContext) -> list[Action]:
    """``uv cache prune``, unless this process was started by uv.

    Under ``uvx`` or ``uv run``, the prune could remove this CLI's own
    environment from the cache or wait on uv's cache lock. uv sets ``UV`` in
    the environment of every process it starts.
    """
    uv = shutil.which("uv")
    if uv is None:
        return [skipped("uv", Kind.UV_PRUNE, "uv cache", "uv not installed")]
    if ctx.env.get("UV"):
        reason = (
            "running under uv; run the installed ess-dev-clean instead of uvx or uv run"
        )
        return [skipped("uv", Kind.UV_PRUNE, "uv cache", reason)]
    probed_dir = (_probe([uv, "cache", "dir"]) or "").strip()
    cache_dir = probed_dir or "uv cache"
    if probed_dir and overlaps_exclude(Path(probed_dir), resolved_excludes(ctx.scan)):
        return [skipped("uv", Kind.UV_PRUNE, cache_dir, _OVERLAPS_EXCLUDE)]
    size_bytes = _probe([uv, "cache", "size", "--preview-features", "cache-size"])
    size_kb = (
        int(size_bytes) // _KB if size_bytes and size_bytes.strip().isdigit() else None
    )
    return [
        Action(
            "uv",
            Kind.UV_PRUNE,
            cache_dir,
            size_kb,
            reason=_uv_lock_reason(_uv_processes()),
            command=(uv, "cache", "prune"),
            env=(("UV_LOCK_TIMEOUT", _UV_LOCK_TIMEOUT_SECONDS),),
        ),
    ]


def _uv_processes() -> list[str]:
    """Other running uv processes as ``<pid> <command>``.

    uv blocks cache-modifying commands while any other uv process runs, and
    a long-lived one, such as an MCP server started with ``uvx``, never lets go.
    """
    listing = _probe(["ps", "-ww", "-Ao", "pid=,command="]) or ""
    holders = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        argv = command.split()
        if not argv or pid == str(os.getpid()):
            continue
        name = Path(argv[0]).name
        if name in _UV_NAMES:
            holders.append(" ".join([pid, name, *argv[1:_SHOWN_ARGS]]))
    return holders


def _uv_lock_reason(holders: list[str]) -> str | None:
    if not holders:
        return None
    shown = "; ".join(holders[:_SHOWN_HOLDERS])
    extra = len(holders) - _SHOWN_HOLDERS
    more = f"; and {extra} more" if extra > 0 else ""
    return f"other uv processes hold the cache lock; stop them first: {shown}{more}"


def clean_pre_commit(ctx: CleanContext) -> list[Action]:
    """``pre-commit gc``, which drops hook environments no known config uses."""
    pre_commit = shutil.which("pre-commit")
    cache = ctx.env_path("PRE_COMMIT_HOME") or ctx.cache_home / "pre-commit"
    if pre_commit is None:
        return [
            skipped(
                "pre-commit", Kind.PRE_COMMIT_GC, str(cache), "pre-commit not installed"
            )
        ]
    if overlaps_exclude(cache, resolved_excludes(ctx.scan)):
        return [
            skipped("pre-commit", Kind.PRE_COMMIT_GC, str(cache), _OVERLAPS_EXCLUDE)
        ]
    size = dir_size_kb(cache) if cache.is_dir() else None
    return [
        Action(
            "pre-commit",
            Kind.PRE_COMMIT_GC,
            str(cache),
            size,
            command=(pre_commit, "gc"),
        ),
    ]


def clean_npm(ctx: CleanContext) -> list[Action]:
    """``npm cache clean --force``, which empties npm's download cache."""
    npm = shutil.which("npm")
    if npm is None:
        return [skipped("npm", Kind.NPM_CACHE_CLEAN, "npm cache", "npm not installed")]
    configured = (_probe([npm, "config", "get", "cache"]) or "").strip()
    cache = Path(configured).expanduser() if configured else ctx.home / ".npm"
    content = cache / "_cacache"
    if not content.is_dir():
        return [skipped("npm", Kind.NPM_CACHE_CLEAN, str(content), "nothing to clean")]
    if overlaps_exclude(cache, resolved_excludes(ctx.scan)):
        return [skipped("npm", Kind.NPM_CACHE_CLEAN, str(content), _OVERLAPS_EXCLUDE)]
    command = (npm, "cache", "clean", "--force")
    return [
        Action(
            "npm",
            Kind.NPM_CACHE_CLEAN,
            str(content),
            dir_size_kb(content),
            command=command,
        )
    ]


def clean_docker(_ctx: CleanContext) -> list[Action]:
    """``docker builder prune`` and ``docker rmi`` for each dangling image."""
    docker = shutil.which("docker")
    if docker is None:
        return [
            skipped(
                "docker",
                Kind.DOCKER_BUILDER_PRUNE,
                "build cache",
                "docker not installed",
            )
        ]
    if _probe([docker, "info", "--format", "{{.ServerVersion}}"]) is None:
        reason = "docker daemon not running"
        return [skipped("docker", Kind.DOCKER_BUILDER_PRUNE, "build cache", reason)]
    reclaimable = _docker_reclaimable_kb(_probe([docker, "builder", "du"]) or "")
    actions = [
        Action(
            "docker",
            Kind.DOCKER_BUILDER_PRUNE,
            "build cache",
            reclaimable,
            command=(docker, "builder", "prune", "-f"),
        ),
    ]
    listing = _probe(
        [docker, "images", "-f", "dangling=true", "--format", "{{.ID}}\t{{.Size}}"]
    )
    for line in (listing or "").splitlines():
        image_id, _, size = line.partition("\t")
        if image_id.strip():
            actions.append(
                Action(
                    "docker",
                    Kind.DOCKER_IMAGE,
                    image_id.strip(),
                    _docker_size_kb(size),
                    command=(docker, "rmi", image_id.strip()),
                ),
            )
    return actions


# === Folder cleaners ===


def clean_puppeteer(ctx: CleanContext) -> list[Action]:
    """Every downloaded browser version except the newest, per browser."""
    base = ctx.env_path("PUPPETEER_CACHE_DIR") or ctx.cache_home / "puppeteer"
    actions: list[Action] = []
    for browser in _subdirs(base):
        versions = sorted(_subdirs(browser), key=_version_key)
        actions.extend(
            _dir_action("puppeteer", version, ctx) for version in versions[:-1]
        )
    return actions or [skipped("puppeteer", Kind.DIR, str(base), "nothing to clean")]


def clean_act(ctx: CleanContext) -> list[Action]:
    """act's cached action repositories and its action cache."""
    return [
        _dir_action("act", ctx.cache_home / "act", ctx),
        _dir_action("act", ctx.cache_home / "actcache", ctx),
    ]


def clean_selenium(ctx: CleanContext) -> list[Action]:
    """Selenium Manager's downloads; loose files such as se-config.toml stay."""
    cache = ctx.env_path("SE_CACHE_PATH") or ctx.cache_home / "selenium"
    actions = [_dir_action("selenium", sub, ctx) for sub in _subdirs(cache)]
    return actions or [skipped("selenium", Kind.DIR, str(cache), "nothing to clean")]


def clean_huggingface(ctx: CleanContext) -> list[Action]:
    """Downloaded models and datasets; the ``token`` files beside them stay."""
    hf_home = ctx.env_path("HF_HOME") or ctx.cache_home / "huggingface"
    return [
        _dir_action("huggingface", hf_home / "hub", ctx),
        _dir_action("huggingface", hf_home / "xet", ctx),
    ]


_OTHER_CLEANERS: Mapping[str, Callable[[CleanContext], list[Action]]] = {
    "uv": clean_uv,
    "pre-commit": clean_pre_commit,
    "npm": clean_npm,
    "docker": clean_docker,
    "puppeteer": clean_puppeteer,
    "act": clean_act,
    "selenium": clean_selenium,
    "huggingface": clean_huggingface,
}


# === Helpers ===


def _probe(command: list[str]) -> str | None:
    """Run a read-only command and return its stdout, or ``None`` if it failed."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


def _dir_action(cleaner: str, path: Path, ctx: CleanContext) -> Action:
    if not path.is_dir() or path.is_symlink():
        return skipped(cleaner, Kind.DIR, str(path), "nothing to clean")
    home = ctx.home.resolve()
    if not path.resolve().is_relative_to(home):
        return skipped(cleaner, Kind.DIR, str(path), f"outside {home}")
    if overlaps_exclude(path, resolved_excludes(ctx.scan)):
        return skipped(cleaner, Kind.DIR, str(path), _OVERLAPS_EXCLUDE)
    return Action(cleaner, Kind.DIR, str(path), dir_size_kb(path), root=home)


def _subdirs(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        path for path in directory.iterdir() if path.is_dir() and not path.is_symlink()
    )


def _version_key(path: Path) -> tuple[int, ...]:
    """Sort ``mac_arm-131.0.6778.204`` by the numbers after the last dash."""
    version = path.name.rsplit("-", 1)[-1]
    return tuple(int(part) if part.isdigit() else -1 for part in version.split("."))


def _docker_size_kb(text: str) -> int | None:
    match = _DOCKER_SIZE.match(text.strip())
    if match is None:
        return None
    unit = match[2] if match[2] in _DOCKER_UNITS else match[2].upper()
    return int(float(match[1]) * _DOCKER_UNITS.get(unit, 1)) // _KB


def _docker_reclaimable_kb(builder_du: str) -> int | None:
    for line in builder_du.splitlines():
        label, _, value = line.partition(":")
        if label.strip() == "Reclaimable":
            return _docker_size_kb(value)
    return None
