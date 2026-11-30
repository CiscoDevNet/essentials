---
name: ess-cli-audit
description: >-
  Audit a command-line tool for pipe-friendliness and agent use: data-only
  stdout, exit codes, automatic JSON and JSON Lines output, machine-readable
  errors, stdin through "-", --help with examples, and write safety (--dry-run,
  --yes). Runs safe probes against the tool, reads its source, and returns a
  PASS/FAIL report per check with evidence. Use for /ess-cli-audit, "audit this
  CLI", "is this tool agent-friendly", "can I pipe this into that", or before
  merging a new or changed CLI.
license: Apache-2.0
compatibility: >-
  macOS or Linux with bash or zsh. Probes need jq and the tool's own runtime
  (for Python tools, usually uv). Commands that call remote services may need
  the user's credentials.
metadata:
  version: "1.0"
---

# CLI Audit

A CLI is an API with two channels: bytes on stdout and a number on exit. This skill
checks both, plus the input and help conventions that let one tool feed another and let an
agent learn a tool from `--help`. The output is a verdict per check, with the command or
source line that proves it.

**When not to use:** to design a new CLI from scratch, follow the checklist directly while
writing it. This skill reviews a tool that exists.

## Inputs

- **The tool**: an invocation that runs it, such as `uv run my-tool` or `./scripts/my-tool.sh`.
- **Its source**: the directory with the entry point and its tests.
- **Safe targets** (optional): an ID that exists and one that does not, for read probes.
  Ask the user for them if the tool needs real data.

## Procedure

1. **Read the checklist.** Open [references/checklist.md](references/checklist.md). It
   defines every check ID used in the report (S streams, J JSON, I input and help, W write
   safety).

2. **Map the tool, starting from the source.** Find the entry point and confirm that
   `--help` and `--version` exit before any other code runs. That means a Click or argparse
   parser that exits on help, with nothing at import time or in the root callback that logs
   in, switches context or calls a service. Only then run the root `--help`, then `--help`
   for each group and subcommand. Where you can't confirm it, read the help text and
   command list from the source instead. Examples are a script that treats its first
   argument as a target, or setup work done before parsing. List each command as **read**
   or **write**. A write command changes local or remote
   state, deletes, or rotates a credential. Note which flags live on the root group.

3. **Wrap the invocation in a shell function**, never a variable. zsh does not word-split
   an unquoted variable, so `T="uv run my-tool"; $T list` fails with "no such file":

   ```bash
   t() { uv run my-tool "$@"; }
   ```

   An environment prefix on a function call (`NO_COLOR=1 t list`) is not exported to the
   tool in zsh. Use `env NO_COLOR=1 uv run my-tool list` for environment probes.

4. **Probe the read commands that print no secrets.** First mark any read command whose
   output can hold a secret, such as credentials, tokens, connection strings or generated
   passwords. Don't run those live. Check them from the source, or against fake data the
   user supplies, and never keep or quote a live secret as audit evidence. For every other
   read command, capture stdout and stderr separately and record every exit code. The core
   probes:

   ```bash
   t <list-cmd> > out.txt 2> err.txt; echo "exit=$?"     # S1, J1, J5
   jq -c . out.txt                                        # J1, J4: every line parses
   t --plain <list-cmd> | cat -v | head -5                # J2, J3, S2
   t --json --plain <list-cmd>; echo "exit=$?"            # J2: expect 2
   t <list-cmd> --no-such-flag; echo "exit=$?"            # S4: expect 2
   t <show-cmd> <missing-id> 2>&1 >/dev/null | jq .error  # J8, S5
   t <list-cmd> | head -1                                  # S7: no Traceback
   t <list-cmd> | t <show-cmd> -                           # I3, I4: round trip
   printf '{"id":\n' | t <show-cmd> -; echo "exit=$?"      # I4: expect 2, no Traceback
   t <cmd-with-required-flag> < /dev/null; echo "exit=$?"  # I2: expect 2, no hang
   t --version                                             # I7
   ```

   The agent's own shell is not a terminal, so step 4 exercises the piped path. Terminal
   behavior (human text by default) is verified by reading the mode check in the source.

5. **Check write commands without writing.** A tool under audit can be missing the very
   guards you are checking for, so `--dry-run` can write just as a missing prompt can.
   - **Read before you probe.** For each write command, trace every call that changes
     state (API writes, file writes, deletes, subprocesses) and confirm that `--dry-run`
     returns before each one. Cite the `file:line` of the early return and of each write.
     This settles W1.
   - **Probe `--dry-run` only for commands where that trace is complete.** Confirm it exits
     `0` and reports what it would change. Where the trace is incomplete or unclear (a
     write behind a helper you could not follow, or a dry-run check after the first
     write), do not run it: report W1 from the source, unless the user points the tool at
     an isolated backend or approves the possible write.
   - Read the confirmation guard in the source for W2 and W4.
   - **STOP: never run a write command without `--dry-run`** unless the user names a target
     that is safe to change and says to run it.

6. **Read the source** for the checks that probes cannot settle: S3, S6, S8, J7, J9, I1,
   I5, I8, I10, W2 to W6. Cite `file:line` for each finding.

7. **Write the report** in the format below. Do not change the tool unless the user asks.

## Report

Lead with one line: how many checks passed, failed, and did not apply. Then a table, in
checklist order, with failures first within each section:

```markdown
**my-tool: 21 pass, 6 fail, 4 N/A**

| Check | Verdict | Evidence |
| ----- | ------- | -------- |
| J4 | FAIL | `t generate --count 1` prints an object; `--count 3` prints an array (`src/my_tool/__main__.py:112`). |
| S7 | PASS | `t list \| head -1` exits 1 with empty stderr. |
| W1 | N/A | No write commands. |
```

After the table, list the failures as fixes in priority order:

1. Anything that corrupts a pipe or lies about success: S1, S4, S6, J1, J4, J8.
2. Write safety: W1 to W6.
3. Everything else.

Each fix names the file and what to change, in one or two sentences.

## Gotchas

- **Auth errors are not failures of the tool.** If a probe fails for missing credentials,
  stop and ask the user to authenticate or supply the environment. Do not mark the check
  `FAIL`.
- **Click handles some checks for you.** Click exits `2` on usage errors, exits `1` quietly
  on a closed pipe, and strips ANSI codes from non-terminal streams. It does not read
  `NO_COLOR`, and it prints its own usage errors as text, not JSON. Text usage errors are
  acceptable when the exit code is `2`.
- **`CliRunner` is not a terminal.** A test suite that passes while matching human text
  either forces text with `--plain`, or the tool does not emit JSON automatically (J1).
- **An empty result is not an error.** A collection command with no results prints nothing
  and exits `0`.
