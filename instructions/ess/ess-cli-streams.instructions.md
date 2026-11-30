---
description: CLIs write only data to stdout, everything else to stderr, and report the outcome through a documented exit code, so they pipe into each other and agents can trust them
applyTo: "**/tools/**,**/cli.py,**/commands/**,**/*.sh,**/__main__.py,**/scripts/**"
---

# CLI Streams and Exit Codes

Applies to **every command-line tool produced in this repo**: Click groups, `argparse`
scripts, skill `scripts/`, Django management commands, TypeScript `bin` entries, and shell
scripts. Companion rules: `ess-cli-json-output` (what goes on stdout),
`ess-cli-input-and-help` (what comes in), and `ess-cli-write-safety` (writes and prompts).

A pipe connects one program's stdout to the next program's stdin, and nothing else. The
caller, whether a shell, a script, or an agent, judges the result by the exit code before it
reads a byte of output. Both channels are an API.

## stdout carries only data

- **Data goes to stdout; everything else goes to stderr.** That includes logs, progress,
  warnings, "Fetching...", summaries for a human, and prompts. One stray line on stdout
  breaks `jq` and every parser downstream.
- **Python:** configure `logging` with `stream=sys.stderr` (the `logging` default) and
  print diagnostics with `click.echo(..., err=True)`. Never `print()` a log line.
- **Shell:** `echo "..." >&2` for anything that is not the result.
- **Prompts go to stderr too** (`click.confirm(..., err=True)`), so `tool cmd > out.json`
  still shows the question.

## Decoration only on a terminal

- **Colors, spinners, and progress bars appear only when the stream they are written to is
  a terminal.** Click's `echo` already strips ANSI codes from a non-terminal stream, and
  `click.progressbar` draws only on a terminal.
- **Honor `NO_COLOR`.** When it is set and not empty, emit no color even on a terminal.
  Agent shells commonly set it. Click does not read it, so set the context once in the root
  group:

  ```python
  if os.environ.get("NO_COLOR"):
      ctx.color = False
  ```

- **Offer `-q`/`--quiet`** to suppress non-essential stderr when a tool is chatty. It never
  suppresses errors or data.

## Exit codes

| Code | Meaning | Required |
| ---- | ------- | -------- |
| `0` | Success. Every requested operation completed. | Yes |
| `1` | Failure. | Yes |
| `2` | Usage error: bad flag, missing argument, invalid value. Click's `UsageError` already exits `2`. | Yes |
| `3` | Not found. | Optional |
| `4` | Authentication or authorization failed. | Optional |
| `5` | Transient failure; the same command may succeed if retried later. | Optional |

- **Never exit `0` after a partial failure.** A batch that updates 9 of 10 targets exits
  non-zero, and its stdout still reports the per-target results. An agent builds on a `0`.
- **Codes 3 to 5 are opt-in, but fixed once used.** List the ones a tool uses in its root
  `--help` epilog, and never change a published code's meaning. Do not invent codes above
  `5` without adding them to this table.
- **Raise, don't `sys.exit()`, in Click commands.** `click.ClickException` (or a subclass
  with `exit_code` set, see `ess-cli-json-output`) prints to stderr and exits with its code.
  Reserve `sys.exit(code)` for a computed outcome, such as a report whose verdict maps to a
  code.
- **Ctrl-C** exits non-zero without a traceback. Click already does this (`Aborted!`, exit
  `1`). An `argparse` script catches `KeyboardInterrupt` and exits `130`.

## Survive a closed pipe

`tool list | head -1` closes the pipe after one line. The next write raises
`BrokenPipeError`, and an unhandled one prints a traceback to stderr.

- **Click** handles this in standalone mode: it exits `1` quietly.
- **`argparse` and plain Python** wrap the entry point, as the
  [Python `signal` docs](https://docs.python.org/3/library/signal.html#note-on-sigpipe)
  recommend:

  ```python
  def main() -> None:
      try:
          run()
          sys.stdout.flush()
      except BrokenPipeError:
          devnull = os.open(os.devnull, os.O_WRONLY)
          os.dup2(devnull, sys.stdout.fileno())
          sys.exit(1)
  ```

## Shell scripts

- Start with `set -euo pipefail`, so a failure anywhere in a pipeline fails the script
  instead of being masked by the last command's `0`.
- `pipefail` also reports the producer's non-zero exit in `producer | head -1`. When an
  early close is expected, end that pipeline with `|| true` deliberately, not by dropping
  `pipefail`.

## Tests

For Click CLIs, `CliRunner` captures stdout and stderr separately (`result.stdout`,
`result.stderr`). Assert at least once per command that diagnostics are absent from
`result.stdout`, and assert the exit code of each failure path, not only that it is non-zero.

## Sources

- [Command Line Interface Guidelines](https://clig.dev/), "The Basics", "Output", and
  "Errors".
- [NO_COLOR](https://no-color.org/).
- Daniel Saiz, [Designing CLIs for AI agents](https://dsaiztc.com/blog/posts/designing-clis-for-ai-agents.html),
  "Output" and "Failure".
- Riley Hilliard, [How to design a CLI for AI agents](https://steamfield.io/blog/design-cli-for-ai-agents),
  Steamfield, November 5, 2026: one next action per exit code.
- Python documentation, [Note on SIGPIPE](https://docs.python.org/3/library/signal.html#note-on-sigpipe).
