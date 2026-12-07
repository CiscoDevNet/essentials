"""Click helpers for pipe-friendly, agent-friendly command-line tools."""

from .duration import Duration, parse_duration
from .output import (
    CliError,
    ExitCode,
    OutputMode,
    configure_output,
    emit_plain,
    emit_record,
    emit_records,
    error_for_http_status,
    exit_codes_epilog,
    json_mode,
    output_mode,
    output_options,
    to_json,
    utc_timestamp,
)
from .targets import read_target_records, read_targets
from .time_window import (
    TimeBound,
    TimeBoundValue,
    resolve_window,
    time_window_options,
)
from .write_guard import confirm_write

__version__ = "0.1.0"

__all__ = [
    "CliError",
    "Duration",
    "TimeBound",
    "TimeBoundValue",
    "ExitCode",
    "OutputMode",
    "configure_output",
    "confirm_write",
    "emit_plain",
    "emit_record",
    "emit_records",
    "error_for_http_status",
    "exit_codes_epilog",
    "json_mode",
    "output_mode",
    "output_options",
    "parse_duration",
    "read_target_records",
    "read_targets",
    "resolve_window",
    "time_window_options",
    "to_json",
    "utc_timestamp",
]
