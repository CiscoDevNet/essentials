# ess-outlook

Read and manage Microsoft Outlook emails from the command line via
Microsoft Graph.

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

## Prerequisites

- Python 3.12+
- Credentials for one of the two authentication paths in
  [Configuration](#configuration)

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
| `CLIENT_ID` | Yes, unless `GRAPH_ACCESS_TOKEN` or `GRAPH_TOKEN_COMMAND` is set | Application (client) ID of a Microsoft Entra app registration with delegated `Mail.ReadWrite`. |
| `TENANT_ID` | Yes, unless `GRAPH_ACCESS_TOKEN` or `GRAPH_TOKEN_COMMAND` is set | Your organization's Microsoft Entra tenant ID. |
| `GRAPH_ACCESS_TOKEN` | No | Pre-issued access token. Bypasses MSAL, so `CLIENT_ID` and `TENANT_ID` are then unused. See [Bring your own token](#bring-your-own-token). |
| `GRAPH_TOKEN_COMMAND` | No | A program that prints an access token, run when no other source has one. See [Token command](#token-command). |
| `GRAPH_INTERACTIVE_AUTH` | No | Set to `1` for browser sign-in instead of a device code. See [Browser sign-in](#browser-sign-in). |

There is no built-in default client ID. If none of `CLIENT_ID`/`TENANT_ID`,
`GRAPH_ACCESS_TOKEN`, or `GRAPH_TOKEN_COMMAND` is set, authentication raises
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
```

Every command takes `--json` or `--plain` before the subcommand
(`ess-outlook --plain list`) to force JSON Lines or tab-separated output.
Without either, output is a table on a terminal and JSON Lines when piped.
Errors go to stderr, as a JSON object when the output is JSON.

### Commands

| Command       | Arguments and options                                                  |
| ------------- | ---------------------------------------------------------------------- |
| `login`       | `--no-browser`                                                         |
| `auth-status` | none; exits 4 unless signed in                                         |
| `list`        | `--limit N`, `--unread-only`, `--folder NAME`, `--since TIME`, `--until TIME`, `--verbose` |
| `show`        | `MESSAGE_ID...` or `-`, `--field KEY`                                  |
| `mark-read`   | `MESSAGE_ID...`, `-`, or `--all`; `--folder NAME`, `--field KEY`, `--dry-run`, `--yes` |
| `delete`      | `MESSAGE_ID...` or `-`; `--field KEY`, `--dry-run`, `--yes`            |

With `-`, IDs come from stdin, one per line, or as JSON records whose `id`
(or `--field`) holds the ID, so `list` output pipes straight in. Write commands
ask for confirmation on a terminal; when stdin is not a terminal, pass `--yes`.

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
[Browser sign-in](#browser-sign-in).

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
tokens automatically, use a [token command](#token-command).

### Token command

Set `GRAPH_TOKEN_COMMAND` to a program that prints an access token, the way
git credential helpers work. `ess-outlook` runs it only when it has no other
token: `GRAPH_ACCESS_TOKEN` is unset or expired, and there is no MSAL sign-in
it can refresh.

```bash
# .env
GRAPH_TOKEN_COMMAND=ess-microsoft-graph-explorer --json token
```

- **No shell.** The value is split like a shell command line (`shlex.split`)
  and run directly, so `;`, `|`, and `$(...)` are passed as literal
  arguments rather than interpreted.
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
is one such program: it gets the token Graph Explorer issues to your browser
session.

## Running Tests

```bash
uv run pytest packages/python/ess-outlook/
```

[decouple]: https://github.com/HBNetwork/python-decouple
