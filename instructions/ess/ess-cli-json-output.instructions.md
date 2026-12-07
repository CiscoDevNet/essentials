---
description: CLIs emit JSON automatically when stdout is not a terminal, one object per record and JSON Lines for collections, with stable keys and machine-readable errors on stderr
applyTo: "**/tools/**,**/cli.py,**/commands/**,**/*.sh,**/__main__.py,**/scripts/**"
---

# CLI JSON Output

Applies to **every command-line tool produced in this repo** that prints results. Read with
`ess-cli-streams` (stdout is data only), `ess-cli-input-and-help` (consuming this output),
and `ess-cli-write-safety`.

A pipe carries bytes, not a format. Tools interoperate only when they agree on one, and
agents parse rather than read. So every CLI here speaks the same format: JSON, one record per
line.

## Choosing the output mode

| Situation | Output |
| --------- | ------ |
| stdout is a terminal | Human-readable text |
| stdout is a pipe, file, or captured (`sys.stdout.isatty()` is false) | JSON |
| `--json` | JSON, even on a terminal |
| `--plain` | Plain text, even when piped |

- **Both flags live on the root group**, so `tool --json <cmd>` works the same in every
  tool. Passing both is a usage error (exit `2`).
- **`--plain` means one record per line, tab-separated**, with no wrapped tables, borders,
  or color. It exists for `grep`, `cut`, and `awk`, not for looks.
- **Decide once, in the root callback**, and store the result on `ctx.obj`. Commands ask
  `json_mode()`; they never test the TTY themselves.

## Shape is fixed per command

The shape depends on the command, never on how many results there are.

- **A single-record command** (`show`, `get`, `create`) prints one JSON object.
- **A collection command** (`list`, `search`, or `show` given several targets) prints
  **JSON Lines**: one compact object per line, UTF-8, each line ending in `\n`. Zero
  results means empty stdout and exit `0`.
- **Never switch between an object and an array** depending on the count. A consumer that
  works for one result must work for many.
- **Compact, not pretty.** Do not pass `indent=`. Each record must sit on one line, and a
  person can run `| jq .` to pretty-print.

Consumers handle the stream with `jq`. Show these in a collection command's help examples:

```bash
tool list | jq -c 'select(.status == "active")'   # filter; output is still JSON Lines
tool list | jq -s 'length'                         # slurp into one array when needed
tool list | head -5                                # the first five records
```

## No envelope

- **Print the data, not `{"status": "ok", "data": ...}`.** The exit code is the status;
  wrapping it says the same thing twice.
- **Pagination, truncation, and totals go to stderr** as a human note or a hint for the next
  command (`showing 100 of 2,340; pass --limit or --status to narrow`). Never append a
  metadata line to a JSON Lines stream: every line must be a record.
- **Keep the default output narrow.** A `list` that dumps every field of every record costs
  an agent tokens. Return the useful fields, and offer `--limit` and filters.

## Stable keys

The JSON is a public interface. Other tools and agents depend on it.

- `snake_case` keys.
- Timestamps in ISO 8601 UTC (`2026-11-30T18:15:00Z`). Durations as integers with the unit
  in the key (`age_seconds`); see `ess-cli-time`.
- IDs as strings, even when they look numeric.
- A field with no value is `null`. Do not omit it, so every record of a type has the same
  keys.
- Adding a field is compatible. Renaming, removing, or changing a field's type is a
  breaking change: call it out in the PR and update every caller in the repo in the same
  change.

## Errors in JSON mode

In JSON mode, a failure writes **one JSON object to stderr** and exits non-zero (see
`ess-cli-streams` for codes). stdout stays empty, or holds only the records that succeeded.

```json
{"error": {"code": "not_found", "message": "Group 9 not found.", "hint": "tool list", "allowed": ["1", "2"]}}
```

- `code`: a stable `snake_case` identifier the caller can branch on.
- `message`: one sentence for a person.
- `hint`: a correct command to run next, or `null`.
- `allowed`: the valid values when the input was out of range, or `null`. Listing them lets
  an agent fix its call in one retry instead of parsing `--help`.

Click's own usage errors (unknown flag, missing argument) stay as Click prints them, with
exit `2`. The exit code tells the caller what kind of failure it was.

## Reference implementation (Click)

```python
import json
import os
import sys
from collections.abc import Iterable
from typing import Any

import click


def json_mode() -> bool:
    """Whether the current command should print JSON."""
    ctx = click.get_current_context(silent=True)
    return bool(ctx and ctx.find_root().obj and ctx.find_root().obj["json"])


def emit_record(record: dict[str, Any]) -> None:
    click.echo(json.dumps(record, ensure_ascii=False, default=str))


def emit_records(records: Iterable[dict[str, Any]]) -> None:
    for record in records:
        emit_record(record)


class CliError(click.ClickException):
    """A failure the caller can act on: a stable code, a hint, and the valid values."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        hint: str | None = None,
        allowed: list[str] | None = None,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.allowed = allowed
        self.exit_code = exit_code
        # show() runs after Click has torn down the context, so read the mode now.
        self.as_json = json_mode()

    def show(self, file: Any = None) -> None:
        if not self.as_json:
            super().show(file)
            if self.hint:
                click.echo(f"Try: {self.hint}", err=True)
            return
        error = {
            "code": self.code,
            "message": self.format_message(),
            "hint": self.hint,
            "allowed": self.allowed,
        }
        click.echo(json.dumps({"error": error}), err=True)


@click.group()
@click.version_option()
@click.option("--json", "as_json", is_flag=True, help="Print JSON, even on a terminal.")
@click.option("--plain", is_flag=True, help="Print plain text, even when piped.")
@click.pass_context
def cli(ctx: click.Context, as_json: bool, plain: bool) -> None:
    if as_json and plain:
        raise click.UsageError("--json and --plain cannot be combined.")
    if os.environ.get("NO_COLOR"):
        ctx.color = False
    ctx.obj = {"json": as_json or (not plain and not sys.stdout.isatty())}
```

A command then branches once:

```python
@cli.command("list")
def list_groups() -> None:
    groups = client.list_groups()
    if json_mode():
        emit_records(group.to_dict() for group in groups)
        return
    for group in groups:
        click.echo(f"{group.id}\t{group.name}")
```

Domain exceptions still convert at the boundary, now with a code:
`raise CliError(str(exc), code="not_found", hint="tool list", exit_code=3) from exc`.

When several CLIs in one package need these helpers, put them in a module named for its
purpose (for example `output.py`), not `utils.py`.

## `argparse` scripts

The same contract applies. Add `--json` and `--plain` as a mutually exclusive group, compute
the mode from `sys.stdout.isatty()`, print records with `json.dumps(record)`, and in JSON
mode write the error object with `print(json.dumps({"error": ...}), file=sys.stderr)` before
exiting with the code.

## Tests

- **`CliRunner` is not a terminal**, so a test that invokes a command without `--plain`
  gets JSON. Parse it (`[json.loads(line) for line in result.stdout.splitlines()]`) instead
  of matching text, and pass `--plain` in tests that check the human format.
- Cover each collection command with zero, one, and several results, and assert that each
  case is JSON Lines.
- Cover at least one failure in JSON mode: stdout is empty, `json.loads(result.stderr)` has
  `error.code`, and the exit code is the documented one.

## Existing tools

Apply this rule to a CLI when you touch its output code; do not rewrite every tool at once.
Tools that print `json.dumps(..., indent=2)` arrays today move to JSON Lines when changed,
and the change is noted in the PR because it alters what consumers parse.

## Sources

- [Command Line Interface Guidelines](https://clig.dev/), "Output": `--json`, `--plain`,
  and line-based output.
- Daniel Saiz, [Designing CLIs for AI agents](https://dsaiztc.com/blog/posts/designing-clis-for-ai-agents.html):
  JSON when stdout is not a terminal, no status wrapper, enumerated valid values in errors.
- [JSON Lines](https://jsonlines.org/) and [NDJSON](https://github.com/ndjson/ndjson-spec):
  one UTF-8 JSON value per line, terminated by `\n`.
- [jq manual](https://jqlang.org/manual/): `-c` and `-s`.
