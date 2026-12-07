# ess-webex

Interact with Webex rooms, messages, teams, and meetings from the command line.

```bash
ess-webex rooms list --limit 5
```

```
Title                                   Type      Last Activity               ID
----------------------------------------------------------------------------------------------------
General                                 group     2026-04-10 10:00:00+00:00   Y2lzY29zcGF...
```

Piped, the same command prints one JSON object per line, so
`ess-webex rooms list | jq -r .title` works without a flag.

## Installation

In a `uv` workspace, declare the dependency in your `pyproject.toml`:

```toml
[project]
dependencies = ["ess-webex"]

[tool.uv.sources]
ess-webex = { workspace = true }
```

Then run `uv sync --all-packages` from the workspace root.

## Auth

### OAuth integration (recommended)

1. Create an integration at https://developer.webex.com/my-apps/new/integration
   - Redirect URI: `http://localhost:3030/callback`
   - Scopes: `spark:rooms_read`, `spark:messages_read`, `spark:messages_write`, `meeting:schedules_read`, `meeting:schedules_write`, `spark:people_read`
2. Add your Client ID and Secret to `.env`:
   ```
   WEBEX_CLIENT_ID=<your-client-id>
   WEBEX_CLIENT_SECRET=<your-client-secret>
   ```
3. Run `ess-webex login` -- opens a browser to authorize, then caches a refresh token (~90 day TTL, auto-renews on use). `ess-webex auth-status` checks the result without prompting.

### Personal access token (quick start)

Set `WEBEX_ACCESS_TOKEN` in `.env` for a 12-hour personal token:

```
WEBEX_ACCESS_TOKEN=<your-token>
```

Get one at https://developer.webex.com/docs/getting-your-personal-access-token

## Usage

```bash
# Sign in (one-time OAuth flow) and check it
ess-webex login
ess-webex auth-status

# Rooms and teams
ess-webex rooms list                                  # Sorted by last activity
ess-webex rooms list --type group --limit 10
ess-webex rooms list --team <team-id>
ess-webex rooms show <room-id>
ess-webex teams list
ess-webex teams show <team-id>

# Messages
ess-webex messages list <room-id> --since 7d         # The last week in one room
ess-webex messages list <room-id> --limit 5 | ess-webex messages show -
ess-webex messages send "Hello" --room <room-id> --dry-run
ess-webex messages send "Hi" --email user@example.com --yes

# Meetings
ess-webex meetings list --since 2026-04-01 --until 2026-04-08
ess-webex meetings show <meeting-id>
ess-webex meetings create "Standup" --start 2026-04-11T09:00:00Z \
  --end 2026-04-11T09:30:00Z --dry-run
```

Every command takes `--json` or `--plain` before the subcommand
(`ess-webex --plain rooms list`) to force JSON Lines or tab-separated output.
Without either, output is a table on a terminal and JSON Lines when piped.
`messages list` and `meetings list` take `--since` and `--until`: a duration
back from now (`7d`, `12h`, `P7D`) or a date or timestamp (`2026-11-24`,
`2026-11-24T05:00:00Z`); `--verbose` prints the resolved window to stderr.
`show` commands accept `-` to read IDs (or JSON records with an `id`) from
stdin. `send` and `create` ask for confirmation on a terminal; pass `--yes`
when stdin is not a terminal, or `--dry-run` to preview.

### Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Success |
| 1 | Failure |
| 2 | Usage error |
| 3 | Room, message, team, or meeting not found |
| 4 | Not signed in, not configured, or access denied; run `ess-webex login` |
| 5 | Transient: rate-limited or Webex unavailable; retry later |

## Running Tests

```bash
uv run pytest packages/python/ess-webex/
```
