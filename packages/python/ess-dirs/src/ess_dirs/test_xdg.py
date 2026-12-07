from pathlib import Path

import pytest

from ess_dirs import cache_dir


def test_uses_absolute_xdg_cache_home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert cache_dir("tool") == tmp_path / "tool"


def test_defaults_to_home_cache(monkeypatch):
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    assert cache_dir("tool") == Path.home() / ".cache" / "tool"


def test_ignores_relative_xdg_cache_home(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    assert cache_dir("tool") == Path.home() / ".cache" / "tool"


def test_ignores_empty_xdg_cache_home(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    assert cache_dir("tool") == Path.home() / ".cache" / "tool"


def test_does_not_create_the_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert not cache_dir("tool").exists()


@pytest.mark.parametrize("tool", ["", ".", "..", "a/b", "../escape"])
def test_rejects_names_that_are_not_one_component(tool):
    with pytest.raises(ValueError, match="not a valid tool directory name"):
        cache_dir(tool)
