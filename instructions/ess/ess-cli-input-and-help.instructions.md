---
description: CLIs take every input as a flag or argument, read stdin only through an explicit -, accept another CLI's JSON Lines output, and ship --help with runnable examples
applyTo: "**/tools/**,**/cli.py,**/commands/**,**/*.sh,**/__main__.py,**/scripts/**"
---

# CLI Input and Help

Applies to **every command-line tool produced in this repo**. Read with `ess-cli-streams`,
`ess-cli-json-output` (the format this rule consumes), and `ess-cli-write-safety`.

The goal: `tool-a list | tool-b show -` works with no `xargs`, `awk`, or glue, and an agent
that has never seen a tool can learn it from `--help` in two calls.

## Every input is a flag or an argument

- **Nothing requires a prompt.** Every value a command needs can be passed as a flag or an
  argument. A prompt is only a fallback for a human: use it only when stdin is a terminal.
- **Fail fast when a required value is missing** and stdin is not a terminal. Exit `2` with
  a message that includes a correct invocation:

  ```text
  Error: Missing --group.
    tool members add --group <name> --user <user-id>
    List groups with: tool groups list
  ```

- **Confirmation prompts follow `ess-cli-write-safety`**: writes need `--yes` when they
  cannot prompt.

## stdin through an explicit `-`

- **A file argument accepts `-` for stdin**, and an output-file option accepts `-` for
  stdout. `click.File` and `argparse.FileType` already do this.
- **A command that takes targets** (IDs, names, keys) accepts them as arguments, or reads
  them from stdin when the only argument is `-`.
- **Never read stdin implicitly** because an argument was omitted. Agent shells run commands
  with a stdin that is not a terminal: often `/dev/null`, which makes the command silently do
  nothing, and sometimes a pipe that never closes, which hangs it. Requiring `-` makes the
  intent explicit. The exception is a pure filter whose only possible input is stdin, such
  as a formatter. It still prints help and exits `2` when stdin is a terminal, rather than
  waiting for typed input.

## Read what other CLIs write

Each line of stdin is either a plain value or a JSON object, so both of these work:

```bash
printf '%s\n' alpha beta | tool show -
tool list | jq -c 'select(.status == "active")' | tool show -
```

- **A line that starts with `{` is a JSON Lines record.** Take the target from its `id`
  key, or from the key named by `--field`.
- **Any other non-blank line is the value itself**, with surrounding whitespace stripped.
  Skip blank lines.
- **Malformed JSON and a missing key are usage errors** (exit `2`), never a traceback. The
  message names the stdin line number, and for a missing key, the keys the record has.

```python
def read_targets(targets: tuple[str, ...], field: str) -> Iterator[str]:
    """Yield targets from arguments, or from stdin when the only argument is ``-``."""
    if targets != ("-",):
        yield from targets
        return
    for number, raw in enumerate(click.get_text_stream("stdin"), start=1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("{"):
            yield line
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise click.UsageError(f"stdin line {number} is not valid JSON: {exc.msg}") from exc
        if field not in record:
            raise click.UsageError(
                f"stdin line {number} has no {field!r} key; "
                f"pass --field with one of: {', '.join(record)}"
            )
        yield str(record[field])
```

Declare the argument as `@click.argument("targets", nargs=-1, required=True)` with a
`--field` option that defaults to `id`.

## Secrets never travel as arguments

Arguments show up in `ps`, shell history, and CI logs. Take a secret from stdin (`-`), from
a `--<name>-file` option, or from an environment variable, never as a flag value. When this
CLI calls another tool that needs a secret, pipe it in the same way.

## Help is the documentation an agent reads

- **Every command and subcommand has `--help`**, and every `--help` ends with an
  `Examples:` section of real, copy-pasteable invocations. Include at least one pipe:

  ```python
  @cli.command()
  def show(...):
      """Show groups by ID.

      \b
      Examples:
        tool show alpha beta
        tool list | tool show -
        tool show alpha | jq -r .owner
      """
  ```

  The `\b` line stops Click from rewrapping the examples.
- **Layered, not dumped.** The root `--help` lists subcommands with one line each.
  Subcommand details live in each subcommand's `--help`, so an agent loads only what it
  needs.
- **The root command supports `--version`** (`@click.version_option()`).
- **List the exit codes** a tool uses beyond `0`, `1`, and `2` in the root `--help` epilog
  (see `ess-cli-streams`).
- **Name valid values.** Use `click.Choice` for enumerations, so both `--help` and the
  usage error list them.

## Predictable command shape

- **Resource, then verb:** `tool groups list`, `tool members add`. When one resource has
  `list`, `show`, `add`, and `remove`, the others use the same verbs, not `get-all`,
  `describe`, or `delete`.
- **Same flag, same meaning** across subcommands and across tools: `--json`, `--plain`,
  `--dry-run`, `--yes`, `--limit`, `--quiet`, `--verbose`.
- **Idempotent where possible.** Adding a member who is already present reports "already a
  member" and exits `0`, so an agent's retry is harmless.

## Tests

- Pipe the tool's own output back in: invoke `list`, then pass its stdout as
  `CliRunner().invoke(cli, ["show", "-"], input=listed.stdout)` and assert the same records
  come back.
- Assert that a missing required value with no terminal exits `2` and does not wait for
  input.
- Assert that `--help` for each command contains `Examples:`.

## Sources

- [Command Line Interface Guidelines](https://clig.dev/), "Arguments and flags",
  "Interactivity", and "Help": `-` for stdin, prompts only on a terminal, secrets out of
  arguments, examples first.
- Cursor, [cli-for-agents `SKILL.md`](https://github.com/cursor/plugins/blob/main/cli-for-agent/skills/cli-for-agents/SKILL.md):
  non-interactive first, layered help with examples, errors that include a correct
  invocation, idempotency, resource-verb structure.
- Daniel Saiz, [Designing CLIs for AI agents](https://dsaiztc.com/blog/posts/designing-clis-for-ai-agents.html),
  "Interaction".
