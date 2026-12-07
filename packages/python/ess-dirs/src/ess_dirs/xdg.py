"""Per-user directories from the XDG Base Directory Specification."""

from __future__ import annotations

import os
from pathlib import Path


def cache_dir(tool: str) -> Path:
    """Return the per-user cache directory for *tool*.

    Uses ``$XDG_CACHE_HOME/<tool>`` when ``XDG_CACHE_HOME`` is an absolute
    path, else ``~/.cache/<tool>``. The spec says a relative value is
    invalid and must be ignored. The directory is not created; writers
    such as :func:`ess_dirs.write_secure` create it on first write.

    Args:
        tool: The tool's name, used as a single directory component.

    Raises:
        ValueError: *tool* is empty or is not a single path component.
    """
    if not tool or tool in {".", ".."} or os.sep in tool or "/" in tool:
        msg = f"{tool!r} is not a valid tool directory name."
        raise ValueError(msg)
    base = os.environ.get("XDG_CACHE_HOME", "")
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".cache"
    return root / tool
