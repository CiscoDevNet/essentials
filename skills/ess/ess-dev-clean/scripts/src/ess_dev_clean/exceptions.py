"""Domain exceptions, each carrying the exit code and error code the CLI reports."""

from __future__ import annotations

EXIT_FAILED = 1
EXIT_USAGE = 2


class EssDevCleanError(Exception):
    """Base class for every error raised by this package."""

    exit_code = EXIT_FAILED
    code = "error"
    hint: str | None = None
    allowed: list[str] | None = None


class OutsideHomeError(EssDevCleanError):
    """A path to scan or delete is not inside the home directory."""

    exit_code = EXIT_USAGE
    code = "outside_home"


class UnknownCleanerError(EssDevCleanError):
    """A cleaner name is not one this tool provides."""

    exit_code = EXIT_USAGE
    code = "unknown_cleaner"
    hint = "ess-dev-clean list"

    def __init__(self, name: str, allowed: list[str]) -> None:
        super().__init__(f"Unknown cleaner {name!r}.")
        self.allowed = allowed
