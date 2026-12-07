"""Shared fixtures: a scratch home directory and fake external tools."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from ess_dev_clean import actions, cleaners

_RELOCATING_VARS = (
    "XDG_CACHE_HOME",
    "PRE_COMMIT_HOME",
    "PUPPETEER_CACHE_DIR",
    "SE_CACHE_PATH",
    "HF_HOME",
    "UV",
    "NO_COLOR",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home directory, with no variables that relocate tool caches."""
    directory = tmp_path / "home"
    directory.mkdir()
    monkeypatch.setenv("HOME", str(directory))
    for name in _RELOCATING_VARS:
        monkeypatch.delenv(name, raising=False)
    return directory.resolve()


def make_tree(root: Path, *files: str) -> None:
    """Create files (with a little content) at paths relative to ``root``."""
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x" * 100)


class FakeTools:
    """Stands in for uv, npm, pre-commit, and docker.

    ``probes`` maps a read-only command (without the executable) to its stdout;
    a command missing from it fails. ``runs`` records every write command.
    """

    def __init__(self) -> None:
        self.installed = {"uv", "npm", "pre-commit", "docker"}
        self.probes: dict[tuple[str, ...], str] = {}
        self.runs: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []
        self.fail_runs = False
        self.stderr = "boom"

    def which(self, name: str) -> str | None:
        return f"/fake/bin/{name}" if name in self.installed else None

    def probe(self, command: list[str]) -> str | None:
        return self.probes.get(tuple(command[1:]))

    def run(
        self,
        command: list[str],
        env: dict[str, str] | None = None,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        self.runs.append(command)
        self.envs.append(env)
        code = 1 if self.fail_runs else 0
        return subprocess.CompletedProcess(command, code, stdout="", stderr=self.stderr)


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeTools]:
    """Fake external tools wired into the cleaners and the action runner."""
    fake = FakeTools()
    monkeypatch.setattr(cleaners.shutil, "which", fake.which)
    monkeypatch.setattr(cleaners, "_probe", fake.probe)
    monkeypatch.setattr(actions.subprocess, "run", fake.run)
    yield fake
