# ess-cli

Click helpers for command-line tools that pipe into each other and into agents: JSON
Lines when stdout is not a terminal, JSON error objects on stderr, fixed exit codes,
stdin targets through an explicit `-`, and a confirmation guard for writes.

```python
import click
from ess_cli import (
    CliError, ExitCode, configure_output, emit_plain, emit_records,
    exit_codes_epilog, json_mode, output_options,
)


@click.group(epilog=exit_codes_epilog(ExitCode.NOT_FOUND))
@click.version_option(package_name="my-tool")
@output_options
@click.pass_context
def cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    configure_output(ctx, as_json=as_json, plain=plain)


@cli.command("list")
def list_items() -> None:
    items = [{"id": "1", "name": "alpha"}]
    if json_mode():
        emit_records(items)
        return
    for item in items:
        emit_plain(item["id"], item["name"])
```

```bash
my-tool list | jq -c .     # {"id": "1", "name": "alpha"}
my-tool --plain list       # 1<TAB>alpha
```

## Installation

In a `uv` workspace:

```toml
[project]
dependencies = ["ess-cli"]

[tool.uv.sources]
ess-cli = { workspace = true }
```

## API

| Name | Purpose |
| ---- | ------- |
| `output_options` | Decorator that adds `--json` and `--plain` to the root command. |
| `configure_output(ctx, *, as_json, plain)` | Resolves the output mode once: JSON when `--json` is passed or stdout is not a terminal, plain with `--plain`, human text otherwise. Honors `NO_COLOR`. Passing both flags is a usage error (exit `2`). |
| `output_mode()` / `json_mode()` | The current mode, read from the root context. |
| `emit_record(record)` / `emit_records(records)` | One compact JSON object per line; datetimes become ISO 8601 UTC (`2026-11-30T18:15:00Z`). |
| `emit_plain(*fields)` | One tab-separated line, with whitespace inside fields flattened. |
| `CliError(message, *, code, hint, allowed, exit_code)` | In JSON mode, writes `{"error": {"code", "message", "hint", "allowed"}}` to stderr; otherwise Click's `Error:` line plus `Try: <hint>`. |
| `error_for_http_status(status, message, *, auth_hint, not_found_hint)` | A `CliError` for a backend HTTP failure: 401/403 exit 4, 404 exits 3, 429/5xx exit 5, other statuses exit 1. |
| `ExitCode` | `OK` 0, `FAILURE` 1, `USAGE` 2, `NOT_FOUND` 3, `AUTH` 4, `TRANSIENT` 5. |
| `exit_codes_epilog(*extra)` | `--help` epilog listing codes 0 to 2 plus the extra ones a tool uses. |
| `read_targets(targets, field="id")` | Yields arguments, or stdin lines when the only argument is `-`. A line starting with `{` is a JSON record whose `field` is taken. |
| `read_target_records(targets, field="id")` | Same input rules, yielding `(value, record)` so a command can carry other keys of the input record through. `record` is `None` for arguments and plain lines. |
| `Duration` / `parse_duration(value)` | A positive length of time for flags such as `--expires-in` or `--timeout`: `30s`, `15m`, `12h`, `7d`, `2w`, or ISO 8601 without months or years (`P7D`, `PT1H30M`). Returns a `timedelta`; anything else is a usage error (exit `2`), or `ValueError` from `parse_duration`. |
| `time_window_options` | Adds `--since` and `--until` (type `TimeBound`) and `--verbose`. Each bound takes a duration back from now (the `Duration` forms) or a date or RFC 3339 timestamp (`2026-11-24`, `2026-11-24T05:00:00Z`; local time without an offset). Anything else exits `2`. |
| `resolve_window(since, until, *, verbose, now)` | Resolves both bounds from one "now" to UTC datetimes for `since <= t < until`. `since` not earlier than `until` exits `2`; `verbose` writes the resolved window to stderr. |
| `utc_timestamp(value)` | RFC 3339 in UTC with a `Z` suffix, for backend filters and output; a naive datetime is UTC. |
| `confirm_write(prompt, *, yes, dry_run)` | Prompts on stderr before a real write. Fails with exit `2` when there is no terminal or `--json` was passed explicitly, unless `--yes`. |

## Running Tests

```bash
uv run pytest packages/python/ess-cli/
```

## License

Apache-2.0
