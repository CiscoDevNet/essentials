"""The `teardown` and `rotate` command lines that a run prints for a person to run."""

from __future__ import annotations

import shlex
from collections.abc import Sequence

from .connection import Target
from .naming import ROLE_KINDS, Names


def recovery_command(
    command: str, target: Target, names: Names, extra: Sequence[str] = ()
) -> str:
    """The exact `rotate` or `teardown` command line to print, ending with `extra`.

    `--database` is echoed whenever it overrides the base name. Neither
    command takes `--schema`.
    """
    existing: list[str] = []
    if names.database_name is not None:
        existing.extend(["--database", names.database_name])
    return shlex.join(
        [
            "ess-postgres-provision",
            command,
            names.base,
            "--host",
            target.host,
            "--port",
            str(target.port),
            "--admin-user",
            target.admin_user,
            *existing,
            *extra,
        ]
    )


def role_flags(kinds: Sequence[str]) -> list[str]:
    """`--role` per kind, or nothing when all four are selected, as by default."""
    if set(kinds) == set(ROLE_KINDS):
        return []
    return [flag for kind in kinds for flag in ("--role", kind)]
