---
name: ess-dev-clean
description: >-
  Free disk space on a developer machine by removing regenerable artifacts:
  node_modules, Python bytecode and tool caches, virtualenvs, framework build
  output, and the caches of uv, pre-commit, npm, Docker, Puppeteer, act,
  Selenium, and Hugging Face. Previews with sizes first and deletes only after
  confirmation. Use when the user asks to free disk space, clean or delete
  node_modules, clear caches, prune Docker, shrink the uv cache, or clean up
  duplicate files that turn out to be development artifacts.
license: Apache-2.0
compatibility: >-
  macOS or Linux. Requires uv to install the CLI; the first install fetches
  click from PyPI. Each tool cleaner needs its tool (uv, pre-commit, npm,
  docker) on PATH and is skipped without it.
metadata:
  author: Matt Norris
  version: "0.1.0"
---

# Dev clean

Finds regenerable development artifacts under the home directory, shows what
each cleaner would remove and how much space that frees, and deletes only
what the user approves. Records go to stdout (JSON Lines when piped), and
progress and totals go to stderr.

`SKILL_DIR` below is the absolute path of the directory containing this
`SKILL.md`. Do not use a repo-relative path; the skill may be installed
outside the repo.

## Install

Install the CLI as a uv tool, then run it directly:

```bash
uv tool install --reinstall "$SKILL_DIR/scripts"
ess-dev-clean list
```

Do not run it through `uvx` or `uv run`. Those keep the CLI's environment
inside the uv cache, which the `uv` cleaner prunes, so the `uv` cleaner skips
itself when it detects it was started by uv.

## Where to start

Start with `node-modules`. In duplicate-file scans, `node_modules` folders
are the largest and easiest-to-spot source of duplicates, and they are safe
to delete: `npm install` (or `pnpm` or `yarn`) restores each one exactly from
the project's lockfile. The scan only matches a `node_modules` that has a
`package.json` beside it and no hidden folder in its path, so plugins that
apps install under folders like `.opencode` or `.obsidian` are left alone.

`clean` has no default cleaner. With none named, it prints its help and exits
2. `all` runs every cleaner, including `venvs` and downloaded Hugging Face
models, so always preview it with `--dry-run` first.

## Procedure

1. Preview the cleaners the user asked for. Use `all` only when they ask for
   everything:

   ```bash
   ess-dev-clean clean --dry-run node-modules python-caches \
     | jq -s 'group_by(.cleaner) | map({cleaner: .[0].cleaner, n: length, kb: (map(.size_kb // 0) | add)})'
   ```

2. Show the user the count and size per cleaner, any `skipped` records with
   their reasons, and the stderr line counting directories the scan left
   alone.
3. Only after the user approves, run the same command with `--yes` in place
   of `--dry-run`. Report the `failed` records, if any; the command exits 1
   when an action fails.

A dry run lists only what `clean` deletes. Directories the scan leaves alone
(hidden folders anywhere, venvs without a lockfile, recently modified
directories) are only counted on stderr. To list them, run the read-only
`audit`. It reports every match as `planned` or `skipped` with the reason and
size, and audits every cleaner when none is named:

```bash
ess-dev-clean audit node-modules \
  | jq -r 'select(.status == "skipped") | [.reason, .target] | @tsv'
```

Agent shells have no terminal on stdin, so a run without `--dry-run` or
`--yes` exits 2 before scanning. That is the guard working; do not add
`--yes` without the user's approval.

## Cleaners

Run `ess-dev-clean list` for the current set. Scan cleaners walk `--root`
(the home directory by default); tool cleaners run the tool's own cleanup
command; folder cleaners delete specific cache directories.

| Cleaner | Removes | Restored by |
| --- | --- | --- |
| `node-modules` | `node_modules` beside a `package.json`, outside hidden folders | `npm install` |
| `python-caches` | `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.hypothesis`, `.tox`, `.nox` | the next run |
| `venvs` | `.venv`/`venv` beside `uv.lock` or `poetry.lock` | `uv sync`, `poetry install` |
| `builds` | `.next`, `.nuxt`, `.svelte-kit`, `.turbo`, `.parcel-cache`, `.angular`, Rust `target`, `htmlcov` | the next build |
| `uv` | `uv cache prune` | the next install |
| `pre-commit` | `pre-commit gc` | the next hook run |
| `npm` | `npm cache clean --force` | the next install |
| `docker` | `docker builder prune -f`, then `docker rmi` per dangling image | the next build |
| `puppeteer` | every downloaded browser version except the newest | Puppeteer's install |
| `act` | `~/.cache/act`, `~/.cache/actcache` | the next `act` run |
| `selenium` | Selenium Manager's downloads | the next session |
| `huggingface` | `hub/` and `xet/` downloads; `token` files stay | the next download |

## Gotchas

- **Venvs without a lockfile are left alone** because they may not be
  reproducible; `audit venvs` lists them with the reason `no lockfile`.
  Delete those by hand if the user confirms.
- **Deleting venvs means re-syncing each project** with `uv sync` or
  `poetry install` before its tools work again.
- **Planned sizes overstate what is freed.** On APFS, uv clones files from
  its cache into venvs and into its own `uvx` environments, and a clone's
  blocks are counted in full everywhere they appear; deleting one copy frees
  nothing while another remains. A uv cache reported as 85 GB freed about
  20 GB. For tool cleaners, `size_kb` is the cache's current size. After a
  real run, `clean` reports the measured change in free space on the home
  volume beside the planned size; report that figure to the user. Other
  writes during the run skew it, and `docker` frees space inside Docker's
  VM disk, which the host does not see until the disk image shrinks.
- **The uv cleaner is skipped while any other uv process runs**, because uv
  will not prune a cache another process holds. The skip reason lists the
  processes by PID; MCP servers that editors start with `uvx` are the usual
  ones. Stop them, run `clean uv`, then restart them. The prune itself gives
  up after 10 seconds (`UV_LOCK_TIMEOUT=10`) instead of uv's default 5 minutes.
- **Never delete `~/.cache` as a whole.** Tools keep sign-in tokens beside
  their caches; this CLI only touches the directories listed above.
- **`clean` never scans hidden directories directly under the home directory**
  (`~/.nvm`, editor extensions, `~/.cargo`, `~/.local`). Their `node_modules`
  and venvs belong to installed tools; `audit` lists them as skipped.
  Neither command scans `~/Library`, `~/Applications`, the media folders, or
  any directory holding a `CACHEDIR.TAG` file, which marks a tool-managed
  cache such as uv's.

Read [references/cli.md](references/cli.md) for every flag, the record
schema, and exit codes.
