# ess-dev-clean CLI reference

```bash
$ ess-dev-clean clean --dry-run node-modules
Scanning /home/ada ...
  412.3 MB  planned  node-modules   /home/ada/code/web/node_modules
    1.9 GB  planned  node-modules   /home/ada/code/chat/node_modules
  node-modules: 2 item(s), 2.3 GB
  total: 2 item(s), 2.3 GB
Dry run: nothing deleted.
```

## Running the CLI

Install it from this skill's `scripts/` directory as a uv tool:

```bash
uv tool install --reinstall "$SKILL_DIR/scripts"
```

`--reinstall` picks up an updated skill. Running through `uvx` or `uv run`
works for every cleaner except `uv`, which skips itself under uv; see
[SKILL.md](../SKILL.md).

## Root options

| Option | Effect |
| --- | --- |
| `--json` | Print JSON Lines, even on a terminal. |
| `--plain` | Print tab-separated text, even when piped. |
| `--version` | Print the version and exit. |

Output is JSON Lines automatically when stdout is not a terminal. `--json`
and `--plain` together are a usage error. `NO_COLOR` is honored.

## `ess-dev-clean list`

Lists every cleaner. Read-only, so it takes no `--dry-run` or `--yes`.

```bash
ess-dev-clean list | jq -r .cleaner
```

Each record: `{"cleaner": "node-modules", "group": "scan", "description": "..."}`.
`group` is `scan`, `tool`, or `folder`.

## `ess-dev-clean audit [CLEANER ... | all | -]`

Read-only, so it takes no `--dry-run` or `--yes`. Plans exactly as `clean`
does, with three differences:

- Directories the scan claims but leaves alone are reported as `skipped`
  records with the reason: `inside a hidden folder`, `no lockfile`, and
  `modified at or after --until`. A dry run of `clean` only counts them on
  stderr.
- It also walks hidden directories directly under the home directory, and
  reports matches there as `skipped` (`in a hidden folder under home`).
- With no cleaner named, it audits every cleaner.

Every record has `status` `planned` (what `clean` would delete) or `skipped`,
with the reason and size. It takes the same `--root`, `--exclude`,
`--until`, `--field`, and `--quiet` options as `clean`.

```bash
ess-dev-clean audit node-modules | jq -r 'select(.status == "skipped") | [.reason, .target] | @tsv'
```

## `ess-dev-clean clean [CLEANER ... | all | -]`

Plans every action for the named cleaners, then previews, confirms, and
applies them. After a real run, it prints the measured change in free space
on the home volume to stderr, beside the planned size:

```text
Disk free space rose by 20.3 GB (planned: up to 93.5 GB).
```

The planned size counts APFS clone blocks in full wherever they appear, so
the measured change is the figure to trust; other writes during the run
skew it.

| Argument or option | Effect |
| --- | --- |
| `CLEANER ...` | One or more names from `list`. Required; with none, help is printed and the exit code is 2. |
| `all` | Every cleaner. Combines with other names; duplicates are dropped. |
| `-` | Read names from stdin: one per line, or JSON Lines records with a `cleaner` key. |
| `--field KEY` | Key holding the name in JSON lines read from stdin. Default `cleaner`. |
| `--dry-run` | Print the plan; delete nothing. Wins over `--yes`. |
| `-y`, `--yes` | Skip the confirmation prompt. Required when stdin is not a terminal or `--json` was passed. |
| `--root DIR` | Directory the scan cleaners walk. Must be inside the home directory. Default: home. |
| `--exclude DIR` | Skip `DIR` and everything under it. Repeatable. |
| `--until TIME` | Scan cleaners only take directories last modified before this time (exclusive). A duration counts back from now: `30d`, `4w`, `P30D`. A date without an offset is local midnight (`2026-11-24`); a timestamp is RFC 3339 (`2026-11-24T05:00:00Z`). Lowercase units only; no months, years, zero, or bare numbers. The resolved UTC time is printed to stderr. |
| `-q`, `--quiet` | Suppress progress lines on stderr. Errors still print. |

Pipe `list` into `clean` to pick cleaners by group:

```bash
ess-dev-clean list | jq -c 'select(.group == "folder")' | ess-dev-clean clean --dry-run -
```

### Records

One record per action, on stdout:

```json
{"cleaner": "docker", "kind": "docker_image", "target": "3f1c2a", "command": "docker rmi 3f1c2a", "size_kb": 12345, "status": "planned", "reason": null}
```

| Key | Meaning |
| --- | --- |
| `cleaner` | The cleaner that planned the action. |
| `kind` | `dir`, `uv_prune`, `pre_commit_gc`, `npm_cache_clean`, `docker_builder_prune`, or `docker_image`. |
| `target` | The directory deleted, or what the command cleans. |
| `command` | The command run, or `null` for a directory. |
| `size_kb` | Space expected to be freed, or `null` when unknown. For a command, the cache's current size, an upper bound. |
| `status` | `planned` (dry run), `skipped`, `deleted`, `ran`, or `failed`. |
| `reason` | Why it was skipped or failed, else `null`. Skip reasons include `nothing to clean` and `<tool> not installed`, and, in `audit` only, `inside a hidden folder` and `no lockfile`. |

`--plain` prints the same fields tab-separated, in that order.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Every action succeeded or was skipped. |
| `1` | At least one action failed; stdout still reports every action. |
| `2` | Usage error: no cleaner, an unknown cleaner, a bad `--until` value, a root outside home, or a real run without `--yes` and no terminal. |

In JSON mode, errors go to stderr as one object:

```json
{"error": {"code": "unknown_cleaner", "message": "Unknown cleaner 'nodemodules'.", "hint": "ess-dev-clean list", "allowed": ["node-modules", "...", "all"]}}
```

## Environment variables

Cleaners honor the variables that relocate each tool's cache:
`XDG_CACHE_HOME`, `PRE_COMMIT_HOME`, `PUPPETEER_CACHE_DIR`, `SE_CACHE_PATH`,
and `HF_HOME`. The npm cache comes from `npm config get cache`, and the uv
cache from `uv cache dir`. Folder cleaners refuse any path outside the home
directory.

## Tests

```bash
uv run pytest skills/ess/ess-dev-clean/scripts
```
