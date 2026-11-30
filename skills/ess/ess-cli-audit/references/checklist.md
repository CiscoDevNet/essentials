# CLI audit checklist

Each check has an ID, the requirement, and how to verify it. "Probe" means run a command;
"Read" means find it in the source and cite `file:line`. A check that does not apply to the
tool (for example, write checks on a read-only tool) is `N/A` with a one-line reason. A
probe assumes the command is safe to run and prints no secrets; SKILL.md steps 2 and 4
decide that first. Otherwise verify it by reading the source.

## Streams and exit codes (S)

| ID | Requirement | Verify |
| -- | ----------- | ------ |
| S1 | stdout carries only data. Logs, progress, warnings, and prompts go to stderr. | Probe: `tool <cmd> 2>/dev/null` holds only records. Read: no `print()` or `click.echo()` without `err=True` for diagnostics. |
| S2 | No color, spinner, or progress bar on a non-terminal stream. | Probe: `tool <cmd> --plain \| cat -v` shows no `^[[`. |
| S3 | `NO_COLOR` set and not empty disables color, even on a terminal. | Read: the root callback sets `ctx.color = False` (Click), or the color helper checks it. |
| S4 | Exit `0` on success, `1` on failure, `2` on a usage error. | Probe: `tool <cmd> --no-such-flag; echo $?` is `2`. A known failure exits `1` or a documented code. |
| S5 | Codes `3` (not found), `4` (auth), `5` (transient) are used only with these meanings, and listed in the root `--help` epilog. | Read and probe `tool --help`. |
| S6 | A batch that partly fails never exits `0`. | Read: the batch loop records failures and the exit path checks them. |
| S7 | A closed pipe causes no traceback. | Probe: `tool <list-cmd> \| head -1`; stderr has no `Traceback`. |
| S8 | Shell scripts use `set -euo pipefail`. | Read the first lines. |

## JSON output (J)

| ID | Requirement | Verify |
| -- | ----------- | ------ |
| J1 | JSON is emitted when stdout is not a terminal, with no flag. | Probe: `tool <cmd> \| jq -c .` parses. |
| J2 | `--json` forces JSON and `--plain` forces text; both are on the root group; passing both exits `2`. | Probe: `tool --plain <cmd> \| cat`, `tool --json --plain <cmd>; echo $?`. |
| J3 | `--plain` prints one record per line, tab-separated, with no table borders. | Probe: `tool --plain <list-cmd> \| head -3`. |
| J4 | A single-record command prints one object; a collection command prints JSON Lines. The shape never depends on the count. | Probe: a collection with one result and with several; every line is an object, and no output is a bare array. |
| J5 | Output is compact: one record per line, no `indent=`. | Probe: `tool <list-cmd> \| wc -l` equals the record count. Read: no `indent=` on stdout JSON. |
| J6 | No `{"status": "ok"}` envelope; pagination and totals go to stderr. | Probe and read. |
| J7 | Keys are `snake_case`, timestamps ISO 8601 UTC, IDs strings, absent values `null`. | Probe: `tool <cmd> \| jq -c 'keys'` over several records; keys match. |
| J8 | In JSON mode, a failure writes `{"error": {"code", "message", "hint", "allowed"}}` to stderr, leaves stdout empty, and exits non-zero. | Probe a not-found or invalid-value case: `tool <cmd> <bad> 2>&1 >/dev/null \| jq .error.code`. |
| J9 | Tests parse JSON rather than matching text, and pass `--plain` to test the human format. | Read the co-located `test_*.py`. |

## Input and help (I)

| ID | Requirement | Verify |
| -- | ----------- | ------ |
| I1 | Every required value can be passed as a flag or argument; no prompt is mandatory. | Read each prompt; each has a flag. |
| I2 | A missing required value with no terminal exits `2` with a correct example invocation, and never waits. | Probe: `tool <cmd> < /dev/null; echo $?`. |
| I3 | Commands that take targets read stdin only through an explicit `-`. Omitted arguments never trigger an implicit stdin read. | Probe: `printf 'a\n' \| tool show -`. Read: no `sys.stdin.read()` behind an optional argument. |
| I4 | `-` accepts plain lines and JSON Lines records (key `id`, or `--field`); malformed JSON or a missing key exits `2` with the stdin line number, never a traceback. | Probe: `tool list \| tool show -` and `printf '{"id":\n' \| tool show -`. |
| I5 | Secrets are never flag values; they come from stdin, `--<name>-file`, or the environment. | Read every option that carries a credential. |
| I6 | Every command's `--help` ends with an `Examples:` section, including a pipe. | Probe `--help` on the root and every subcommand. |
| I7 | The root command supports `--version`. | Probe: `tool --version`. |
| I8 | Enumerated values use a choice type, so `--help` and the usage error list them. | Read and probe an invalid value. |
| I9 | Resource-then-verb shape with consistent verbs; the same flag means the same thing everywhere. | Probe `tool --help` and each group's `--help`. |
| I10 | Retrying a successful write is harmless: a no-op or an explicit "already done", exit `0`. | Read the write paths. |

## Write safety (W)

| ID | Requirement | Verify |
| -- | ----------- | ------ |
| W1 | Every write or destroy command has `--dry-run`, which runs the same path and touches nothing. | Read first: `--dry-run` returns before every state-changing call. Probe `--dry-run` only after that trace is complete; otherwise report from the source. |
| W2 | Real writes confirm by default; `--yes` (`-y`) skips the prompt and nothing else. | Read. |
| W3 | Exact flag names `--dry-run` and `--yes`; no `--apply`, `--force`, `--commit`, `--no-confirm`. | Probe `--help`. |
| W4 | A real write without `--yes` fails fast when stdin is not a terminal or `--json` was passed explicitly. Automatic JSON from a piped stdout does not by itself require `--yes`. | Read the guard. Probe only against a target the user has approved. |
| W5 | Prompts go to stderr. | Read: `err=True` on `click.confirm` / `click.prompt`. |
| W6 | Read-only commands neither prompt nor offer `--dry-run`. | Probe `--help` on read commands. |
