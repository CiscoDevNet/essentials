# ess-outlook

Read and manage Microsoft Outlook email, and read calendars, from the
command line via Microsoft Graph.

```bash
ess-outlook list --unread-only
```

```
  2026-04-09 10:00  alice@example.com             Weekly standup
* 2026-04-09 09:30  bob@example.com               Q1 Report
```

`*` marks unread. Piped, the same command prints one JSON object per line, so
`ess-outlook list | jq -r .subject` works without a flag.

## Installation

In a `uv` workspace, declare the dependency in your `pyproject.toml`:

```toml
[project]
dependencies = ["ess-outlook"]

[tool.uv.sources]
ess-outlook = { workspace = true }
```

Then run `uv sync --all-packages` from the workspace root.

To sign in through Graph Explorer without an app registration, install the
optional `graph-explorer` extra. In this workspace `uv sync --all-packages`
already installs it; elsewhere:

```bash
uv tool install 'ess-outlook[graph-explorer]'
```

## Prerequisites

- Python 3.12+
- An app registration or a token source from [Configuration](#configuration),
  or the `graph-explorer` extra and Google Chrome for
  [Graph Explorer sign-in](#graph-explorer-sign-in-no-app-registration)

## Configuration

Set these in the environment or in this package's `.env` file (see
`.env.example`). The CLI loads that `.env` on startup from any working
directory, so no `source .env` is needed. Real environment variables take
precedence over the file.

Boolean variables accept `1`, `true`, `yes`, `y`, `on`, `t` (and their
negatives), case-insensitively, via [python-decouple's][decouple] `strtobool`.
An unrecognized value raises `ValueError` rather than being treated as off, so
typos surface immediately.

| Variable | Required | Description |
| ---- | ---- | ----- |
| `CLIENT_ID` | Yes, unless `GRAPH_ACCESS_TOKEN` or `GRAPH_TOKEN_COMMAND` is set or the `graph-explorer` extra is installed | Application (client) ID of a Microsoft Entra app registration with delegated `Mail.ReadWrite` and `Calendars.ReadWrite`. |
| `TENANT_ID` | Same as `CLIENT_ID` | Your organization's Microsoft Entra tenant ID. |
| `GRAPH_ACCESS_TOKEN` | No | Pre-issued access token. Bypasses MSAL, so `CLIENT_ID` and `TENANT_ID` are then unused. See [Bring your own token](#bring-your-own-token). |
| `GRAPH_TOKEN_COMMAND` | No | A program that prints an access token, run when no other source has one. See [Token command](#token-command). |
| `GRAPH_INTERACTIVE_AUTH` | No | Set to `1` for browser sign-in instead of a device code. See [Browser sign-in](#browser-sign-in). |

There is no built-in default client ID. If none of `CLIENT_ID`/`TENANT_ID`,
`GRAPH_ACCESS_TOKEN`, or `GRAPH_TOKEN_COMMAND` is set and the
`graph-explorer` extra is not installed, authentication raises
`GraphNotConfiguredError`.

The well-known "Office Desktop Apps" public client works on many Microsoft
365 tenants for the device-code flow without a dedicated registration, but
it has no `http://localhost` redirect URI, so it cannot be used with
`GRAPH_INTERACTIVE_AUTH`.

## Usage

```bash
# Sign in once; later commands refresh silently and never prompt
ess-outlook login
ess-outlook auth-status

# List recent inbox messages, or only the last week's unread ones
ess-outlook list
ess-outlook list --unread-only --since 7d

# Show full messages by ID, or pipe IDs in with -
ess-outlook show AAMkAD...
ess-outlook list --limit 3 | ess-outlook show -

# Mark read or delete: preview with --dry-run, skip the prompt with --yes
ess-outlook mark-read --all --dry-run
ess-outlook mark-read AAMkAD... --yes
ess-outlook delete AAMkAD... --yes

# Your calendar: now through 7 days ahead, or a chosen window
ess-outlook events list
ess-outlook events list --since 2026-12-21 --until 2026-12-24

# Decline meetings silently: preview with --dry-run, skip the prompt with --yes
ess-outlook events list --since 2026-12-21 --until 2027-01-02 \
  | jq -c 'select(.organizer_address == "ada@example.com")' \
  | ess-outlook events decline - --dry-run

# Free/busy for colleagues, groups, or rooms
ess-outlook schedules show alice@example.com bob@example.com --until 2026-12-18
ess-outlook events list | jq -r '.organizer_address // empty' | sort -u \
  | ess-outlook schedules show -
```

Every command takes `--json` or `--plain` before the subcommand
(`ess-outlook --plain list`) to force JSON Lines or tab-separated output.
Without either, output is a table on a terminal and JSON Lines when piped.
Errors go to stderr, as a JSON object when the output is JSON.

### Commands

| Command       | Arguments and options                                                  |
| ------------- | ---------------------------------------------------------------------- |
| `login`       | `--no-browser`, `--graph-explorer`                                     |
| `auth-status` | none; exits 4 unless signed in                                         |
| `list`        | `--limit N`, `--unread-only`, `--folder NAME`, `--since TIME`, `--until TIME`, `--verbose` |
| `show`        | `MESSAGE_ID...` or `-`, `--field KEY`                                  |
| `mark-read`   | `MESSAGE_ID...`, `-`, or `--all`; `--folder NAME`, `--field KEY`, `--dry-run`, `--yes` |
| `delete`      | `MESSAGE_ID...` or `-`; `--field KEY`, `--dry-run`, `--yes`            |
| `events list` | `--limit N`, `--since TIME`, `--until TIME`, `--verbose`               |
| `events decline` | `EVENT_ID...` or `-`; `--field KEY`, `--send-response`, `--comment TEXT`, `--dry-run`, `--yes` |
| `schedules show` | `ADDRESS...` or `-`; `--field KEY`, `--interval DURATION`, `--since TIME`, `--until TIME`, `--verbose` |

With `-`, IDs come from stdin, one per line, or as JSON records whose `id`
(or `--field`) holds the ID, so `list` output pipes straight in. Write commands
ask for confirmation on a terminal; when stdin is not a terminal, pass `--yes`.

### Calendar

- **`events list`** lists events on your own calendar that overlap the
  window, earliest first. Recurring meetings appear once per occurrence.
  Records have `id`, `subject`, `start`, `end`, `is_all_day`, `location`,
  `organizer_name`, `organizer_address`, `response`, `show_as`, `type`
  (`singleInstance`, `occurrence`, `exception`, or `seriesMaster`), and
  `web_link`.
- **`events decline`** declines meetings by ID, or IDs on stdin with `-`,
  so `events list` output pipes straight in. It is **silent by default**:
  the organizer is not told unless you pass `--send-response`, mirroring
  Graph's `sendResponse` field. `--comment` is sent only with
  `--send-response`. Declining an occurrence leaves the rest of its series
  alone; `events list` never returns a whole series, and the prompt warns
  when an ID you pass is one. Every event is read before any is declined,
  so a bad ID declines nothing. Each record has `id`, `subject`, `start`,
  `organizer_address`, `type`, `declined`, `send_response`, and `dry_run`.
- **`schedules show`** returns free/busy for each address: `address`,
  `availability_view` (one digit per `--interval` slot: `0` free,
  `1` tentative, `2` busy, `3` out of office, `4` working elsewhere), `busy`
  (a list of `status`, `start`, `end`), `working_hours`, and `error`. An
  address Graph cannot resolve is reported on stderr, and the command exits 1
  after printing the rest. `--plain` prints one line per busy block.

`--since` defaults to now and `--until` to 7 days after `--since`. As in
`list`, a duration counts back from now (`--since 7d` is the past week), so
pass a date or timestamp for a future bound (`--until 2026-12-24`). A date
without an offset is local midnight.

Graph limits `schedules show` to 20 addresses per call, a window shorter than
62 days, and an `--interval` from `5m` to `24h`. Requests outside those limits
exit 2 before anything is sent.

### Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Success |
| 1 | Failure, including a batch where some IDs failed |
| 2 | Usage error |
| 3 | Message or folder not found |
| 4 | Not signed in, not configured, or access denied; run `ess-outlook login` |
| 5 | Transient: throttled or Graph unavailable; retry later |

## Authentication

`ess-outlook login` uses MSAL's device-code flow. It prints the code in a
framed block on stderr, opens `https://microsoft.com/devicelogin` in the
browser (unless `--no-browser`), and waits while you enter the code and sign in
with your Microsoft 365 account. The refresh token is cached under
`$XDG_CACHE_HOME/ess-outlook/` (default `~/.cache/ess-outlook/`) with
owner-only permissions (via `ess-dirs.write_secure`); later commands refresh
silently.

Only `login` signs in. Every other command exits 4 with the hint
`ess-outlook login` when it cannot refresh, so scripts and agents never hang on
a hidden prompt. `ess-outlook auth-status` reports `ok`, `signed_out`, or
`not_configured` without prompting.

If your tenant blocks device-code flow via Conditional Access, use
[Graph Explorer sign-in](#graph-explorer-sign-in-no-app-registration), or
[Browser sign-in](#browser-sign-in) if you have an app registration.

### Graph Explorer sign-in (no app registration)

With the `graph-explorer` extra installed and no `CLIENT_ID`/`TENANT_ID`
set, `ess-outlook` gets its token from
[Graph Explorer](https://developer.microsoft.com/graph/graph-explorer)'s
browser session. No `.env`, app registration, or device code is involved, so
this works where Conditional Access blocks device code.

```bash
ess-outlook login           # once: Chrome opens Graph Explorer; sign in there
ess-outlook events list     # later: headless, cached until the token expires
```

- **Sign in once.** `login` opens Graph Explorer in a saved Chrome profile
  (`~/.ess-microsoft-graph-explorer/browser-profile`) and waits up to 5
  minutes for you to sign in. With an app registration configured, pass
  `--graph-explorer` to choose this path anyway.
- **Later runs are headless.** A command reads a fresh token from that
  profile in a few seconds and caches it under
  `$XDG_CACHE_HOME/ess-outlook/graph_explorer_token.json`, owner-read-only,
  until it expires. A 401 drops the cache and retries once.
- **When the session ends,** commands exit 4 with the hint
  `ess-outlook login --graph-explorer`, and `auth-status` reports
  `signed_out`.
- **Scopes come from Graph Explorer.** The token carries only what you have
  consented to under **Modify permissions** in Graph Explorer: `Mail.Read`
  for reading mail (`Mail.ReadWrite` for `mark-read` and `delete`),
  `Calendars.ReadBasic` for reading calendars, and `Calendars.ReadWrite`
  for `events decline`. A 401 or 403 on this token
  exits 4 with a message naming the missing permission, and drops the cached
  token so the next run picks up the new consent.

It uses the system Google Chrome through Playwright; it never downloads a
browser. `GRAPH_ACCESS_TOKEN`, an MSAL sign-in, and `GRAPH_TOKEN_COMMAND`
all take priority when they are set.

### Calendar permissions

`ess-outlook` asks for delegated `Mail.ReadWrite` and `Calendars.ReadWrite`.
Reading calendars (`calendarView`, `getSchedule`) needs only
`Calendars.ReadBasic`; `events decline` needs `Calendars.ReadWrite`, which
includes it.

A sign-in cached before `events decline` was added lacks
`Calendars.ReadWrite`, so the silent refresh fails and every command exits 4.
Run `ess-outlook login` once to consent to the new scope. With a token from
Graph Explorer, pasted or read automatically, consent under **Modify
permissions** in Graph Explorer: `Calendars.ReadBasic` to read calendars,
`Calendars.ReadWrite` to decline. Otherwise those commands are refused.

### Browser sign-in

Set `GRAPH_INTERACTIVE_AUTH=1` to sign in through the system browser
(authorization code + PKCE on a loopback redirect) instead of entering a
device code. Conditional Access policies often permit this where they
block device code.

This requires `CLIENT_ID` to name an app registration that lists
`http://localhost` as a redirect URI; without one, sign-in fails with
`AADSTS50011`. Well-known first-party client IDs generally do not
qualify, so this is off by default. On success, MSAL caches a refresh token;
later runs renew silently. `login` falls back to a device code if browser sign-in
fails.

### Bring your own token

Set `GRAPH_ACCESS_TOKEN` to skip MSAL entirely. `CLIENT_ID` and
`TENANT_ID` are then unnecessary:

```bash
GRAPH_ACCESS_TOKEN="$(pbpaste)" ess-outlook list --limit 10
```

Get a token from [Graph Explorer](https://developer.microsoft.com/graph/graph-explorer):
sign in, open the **Access token** tab, and copy the value. Consent to
`Mail.Read` (or `Mail.ReadWrite` for `mark-read` and `delete`) under
**Modify permissions** first, or requests return 403.

A pasted token is not cached or renewed; once it expires, every command
exits 4. That suits one-off reads rather than unattended jobs. To renew
Graph Explorer tokens automatically, use
[Graph Explorer sign-in](#graph-explorer-sign-in-no-app-registration).

### Token command

Set `GRAPH_TOKEN_COMMAND` to a program that prints an access token, the way
git credential helpers work. `ess-outlook` runs it only when it has no other
token: `GRAPH_ACCESS_TOKEN` is unset or expired, and there is no MSAL sign-in
it can refresh. Graph Explorer no longer needs one; see
[Graph Explorer sign-in](#graph-explorer-sign-in-no-app-registration).

```bash
# .env
GRAPH_TOKEN_COMMAND=my-token-helper --json
```

- **No shell.** The value is split like a shell command line (`shlex.split`)
  and run directly, so `;`, `|`, and `$(...)` are passed as literal
  arguments rather than interpreted.
- **Lookup.** A bare program name is looked up on `PATH`, then in the
  directory of the Python interpreter running `ess-outlook`. That finds
  helpers installed beside it when you run `.venv/bin/ess-outlook` directly
  or after `uv tool install`.
- **Output.** The program prints either the bare token or a JSON object with
  an `access_token` key. The token must be an unexpired JWT.
- **Caching.** The token is cached until it expires, under
  `$XDG_CACHE_HOME/ess-outlook/graph_token_command.json` (default
  `~/.cache/ess-outlook/`), owner-read-only. If Graph rejects it early with
  401, the cache is dropped and the request is retried once with a fresh token.
- **Failures.** A non-zero exit becomes exit 4 with the program's own error
  message. When the program writes a JSON error object to stderr, its `hint`
  becomes the hint. `auth-status` runs the program too, so it must not prompt;
  when it fails there, `auth-status` reports that error and hint instead of
  `signed_out`.

[`ess-microsoft-graph-explorer`](../ess-microsoft-graph-explorer/README.md)
also works as a token command (`ess-microsoft-graph-explorer --json token`),
though the `graph-explorer` extra calls it directly without one.

## Running Tests

```bash
uv run pytest packages/python/ess-outlook/
```

[decouple]: https://github.com/HBNetwork/python-decouple
