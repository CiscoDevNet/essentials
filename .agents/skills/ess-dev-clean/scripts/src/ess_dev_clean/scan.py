"""Find regenerable artifact directories under a root with one directory walk.

Each scan cleaner has a match function that decides, from a directory and
its siblings, whether the directory belongs to it. A matched directory is
never entered, so nested ``node_modules`` are not listed twice.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .actions import Action, Kind
from .exceptions import OutsideHomeError
from .output import note
from .times import format_utc

_BLOCK_BYTES = 512
_KB = 1024
_SIZE_WORKERS = 8

_PYTHON_CACHE_NAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        ".tox",
        ".nox",
    }
)
_VENV_NAMES = frozenset({".venv", "venv"})
_VENV_LOCKFILES = ("uv.lock", "poetry.lock")
_JS_BUILD_NAMES = frozenset(
    {".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular"}
)

# Never entered, matched or not: an unmatched node_modules or venv may belong
# to an installed tool, and deleting caches inside it could break the tool.
_ALWAYS_PRUNE = frozenset({".git", "node_modules", *_VENV_NAMES})

# Directly under the home directory: system, app, and media trees that hold
# no development projects.
_HOME_EXCLUDES = ("Library", "Applications", "Pictures", "Music", "Movies", ".Trash")

# A tool marks the cache directories it manages with this file
# (https://bford.info/cachedir/); its own cleaner handles them.
_CACHEDIR_TAG = "CACHEDIR.TAG"

_HIDDEN_PARENT = "inside a hidden folder"
_HIDDEN_HOME = "in a hidden folder under home"
_RECENT = "modified at or after --until"
_HAS_EXCLUDE = "contains an --exclude path"


@dataclass(frozen=True)
class Match:
    """A directory claimed by a scan cleaner, with a reason if it is skipped."""

    cleaner: str
    reason: str | None = None


type Matcher = Callable[[Path], Match | None]


@dataclass(frozen=True)
class ScanOptions:
    """Where to scan and what to leave alone.

    Attributes:
        root: Directory to walk; must be inside ``home``.
        home: The home directory.
        excludes: Directories to skip along with everything under them.
        until: Only plan directories last modified before this time.
        audit: Also walk hidden directories directly under ``home``, and report
            matches there and recently modified ones as skipped instead of
            leaving them out.
    """

    root: Path
    home: Path
    excludes: tuple[Path, ...] = ()
    until: datetime | None = None
    audit: bool = False


def match_node_modules(path: Path) -> Match | None:
    """``node_modules`` beside a ``package.json``, so a reinstall restores it.

    One inside a hidden directory (``.opencode``, ``.obsidian``, ``.vscode``) is
    skipped: those are plugins and tools installed by an app, not projects.
    Build output such as ``.next`` is left to the ``builds`` cleaner.
    """
    if path.name != "node_modules" or not (path.parent / "package.json").is_file():
        return None
    if any(part.startswith(".") for part in path.parent.parts):
        return Match("node-modules", reason=_HIDDEN_PARENT)
    return Match("node-modules")


def match_python_caches(path: Path) -> Match | None:
    """Bytecode and tool caches, which Python and the tools recreate on demand."""
    if path.name in _PYTHON_CACHE_NAMES:
        return Match("python-caches")
    return None


def match_venvs(path: Path) -> Match | None:
    """Virtualenvs; only those beside a lockfile can be recreated exactly."""
    if path.name not in _VENV_NAMES or not (path / "pyvenv.cfg").is_file():
        return None
    if any((path.parent / lockfile).is_file() for lockfile in _VENV_LOCKFILES):
        return Match("venvs")
    return Match("venvs", reason="no lockfile")


def match_builds(path: Path) -> Match | None:
    """Framework build output beside the project file that rebuilds it."""
    name = path.name
    if name in _JS_BUILD_NAMES and (path.parent / "package.json").is_file():
        return Match("builds")
    if name == "target" and (path.parent / "Cargo.toml").is_file():
        return Match("builds")
    if name == "htmlcov" and (path.parent / "pyproject.toml").is_file():
        return Match("builds")
    return None


MATCHERS: Mapping[str, Matcher] = {
    "node-modules": match_node_modules,
    "python-caches": match_python_caches,
    "venvs": match_venvs,
    "builds": match_builds,
}


def resolve_root(root: Path, home: Path) -> Path:
    """Resolve ``root`` and require it to be inside ``home``.

    Raises:
        OutsideHomeError: ``root`` is outside ``home``.
    """
    resolved = root.expanduser().resolve()
    if not resolved.is_relative_to(home.resolve()):
        msg = f"--root must be inside {home} (got {resolved})."
        raise OutsideHomeError(msg)
    return resolved


def resolved_excludes(options: ScanOptions) -> set[Path]:
    """The user's ``--exclude`` paths, expanded and resolved."""
    return {path.expanduser().resolve() for path in options.excludes}


def overlaps_exclude(path: Path, excludes: set[Path]) -> bool:
    """Whether ``path`` is an exclude, inside one, or an ancestor of one.

    Deleting an ancestor of an exclude would delete the exclude too, so it
    counts as an overlap.
    """
    resolved = path.expanduser().resolve()
    return any(
        resolved.is_relative_to(exclude) or exclude.is_relative_to(resolved)
        for exclude in excludes
    )


def _root_is_excluded(options: ScanOptions) -> bool:
    return any(options.root.is_relative_to(ex) for ex in resolved_excludes(options))


def walk(options: ScanOptions, matchers: list[Matcher]) -> Iterator[tuple[Path, Match]]:
    """Yield every directory under the root that a matcher claims."""
    if _root_is_excluded(options):
        return
    home = options.home.resolve()
    excluded = {home / name for name in _HOME_EXCLUDES}
    excluded.discard(options.root)
    excluded.update(resolved_excludes(options))
    stack = [options.root]
    while stack:
        current = stack.pop()
        for path in _subdirs(current):
            if path in excluded:
                continue
            if current == home and path.name.startswith(".") and not options.audit:
                continue
            match = _first_match(path, matchers)
            if match is not None:
                yield path, match
            elif (
                path.name not in _ALWAYS_PRUNE and not (path / _CACHEDIR_TAG).is_file()
            ):
                stack.append(path)


def _subdirs(directory: Path) -> list[Path]:
    try:
        with os.scandir(directory) as entries:
            return [Path(entry.path) for entry in entries if _is_real_dir(entry)]
    except OSError:
        return []


def _is_real_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _first_match(path: Path, matchers: list[Matcher]) -> Match | None:
    for matcher in matchers:
        if (match := matcher(path)) is not None:
            return match
    return None


def dir_size_kb(path: Path) -> int:
    """Disk usage of a directory tree in KB, counted from blocks as ``du`` does."""
    total = 0
    seen: set[tuple[int, int]] = set()
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    total += _entry_bytes(entry, seen)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return total // _KB


def _entry_bytes(entry: os.DirEntry[str], seen: set[tuple[int, int]]) -> int:
    """Blocks used by one entry, counting a hard-linked file only once."""
    stat = entry.stat(follow_symlinks=False)
    if stat.st_nlink > 1:
        key = (stat.st_dev, stat.st_ino)
        if key in seen:
            return 0
        seen.add(key)
    return stat.st_blocks * _BLOCK_BYTES


def plan_scan(cleaners: list[str], options: ScanOptions) -> list[Action]:
    """Plan a deletion for every directory the named scan cleaners claim.

    In an audit, directories a cleaner claims but leaves alone come back as
    skipped actions with the reason. Otherwise they are only counted on
    stderr, so a dry run lists exactly what ``clean`` deletes.
    """
    if _root_is_excluded(options):
        note(f"{options.root} is excluded; nothing to scan.")
        return []
    matchers = [MATCHERS[name] for name in cleaners]
    found: list[Match] = []
    paths: list[Path] = []
    left_alone: Counter[str] = Counter()
    if options.until is None:
        note(f"Scanning {options.root} ...")
    else:
        until = format_utc(options.until)
        note(f"Scanning {options.root} for directories modified before {until} ...")
    for path, match in walk(options, matchers):
        reason = match.reason or _scan_reason(path, options)
        if reason and not options.audit:
            left_alone[reason] += 1
            continue
        found.append(Match(match.cleaner, reason))
        paths.append(path)
    if left_alone:
        counts = ", ".join(f"{n} {reason}" for reason, n in left_alone.items())
        note(
            f"Left {left_alone.total()} director(ies) alone ({counts}). "
            f"List them with: ess-dev-clean audit {' '.join(cleaners)}"
        )
    with ThreadPoolExecutor(max_workers=_SIZE_WORKERS) as pool:
        sizes = list(pool.map(dir_size_kb, paths))
    actions = [
        Action(
            cleaner=match.cleaner,
            kind=Kind.DIR,
            target=str(path),
            size_kb=size,
            reason=match.reason,
            root=None if match.reason else options.root,
        )
        for match, path, size in zip(found, paths, sizes, strict=True)
    ]
    return sorted(actions, key=lambda action: (action.cleaner, action.target))


def _scan_reason(path: Path, options: ScanOptions) -> str | None:
    """Why a claimed directory is left alone, or ``None`` if it can be deleted."""
    if any(ex != path and ex.is_relative_to(path) for ex in resolved_excludes(options)):
        return _HAS_EXCLUDE
    home = options.home.resolve()
    # Only an audit from home walks hidden home folders; a root chosen inside
    # one, such as ~/.config, is cleaned like any other root.
    if options.root == home and path.relative_to(home).parts[0].startswith("."):
        return _HIDDEN_HOME
    if options.until is not None and _mtime(path) >= options.until.timestamp():
        return _RECENT
    return None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
