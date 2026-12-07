# ess-messages

Unified inbox -- aggregates recent email and Webex messages, sorted by date.

```bash
ess-messages --limit 5 --sentiment
```

```
[W] bob@example.com  2026-04-10 12:55  (General)  [neutral]
     Team sync moved to 1pm. Please use the updated meeting link.

[E] Alice Smith  2026-04-10 12:43  (Build Health Alert)  [negative]
     Build health alert: latency exceeded threshold for 5 minutes.

[W] carol@example.com  2026-04-10 12:01  (Slides Space for Monday)  [neutral]
     Uploaded the latest deck to the room files tab.

[E] broker-alerts-noreply@example.com  2026-04-10 08:26  (Shares of Restricted Stock Ve...)  [neutral]
     Your restricted stock vesting transaction has been processed.
```

Piped, it prints [Activity Streams 2.0](https://www.w3.org/TR/activitystreams-core/)
(W3C) `Create` activities, one JSON object per line, newest first. Each record adds
two keys: `source` (`email` or `webex`) and `sentiment` (`{"label", "compound"}`
with `--sentiment`, otherwise `null`). `object.context` holds the email
conversation ID or the Webex thread's parent message ID. Webex records also carry
`room_id`, the space's ID, because space titles are not unique.

```json
{"type": "Create", "actor": {"type": "Person", "name": "bob@example.com", "id": "mailto:bob@example.com"}, "object": {"type": "Note", "id": "...", "name": "General", "content": "Team sync moved to 1pm.", "context": "...", "published": "2026-04-10T12:55:00Z"}, "published": "2026-04-10T12:55:00Z", "source": "webex", "sentiment": {"label": "neutral", "compound": 0.0}}
```

## Installation

From the workspace root:

```bash
uv sync --all-packages
```

## Auth

Requires credentials for one or both sources. See:
- [Outlook setup](../../../packages/python/ess-outlook/README.md#configuration) --
  `CLIENT_ID` and `TENANT_ID`, both required unless `GRAPH_ACCESS_TOKEN` is set
- [Webex setup](../../../packages/python/ess-webex/.env.example) -- `WEBEX_CLIENT_ID`/`WEBEX_CLIENT_SECRET` or `WEBEX_ACCESS_TOKEN`

Copy this example's `.env.example` to `.env` and fill in values, or set the
variables in your shell environment. Never commit `.env` -- it is meant to
hold secrets.

If Conditional Access blocks the Outlook device-code flow, set
`GRAPH_ACCESS_TOKEN` to a token from
[Graph Explorer](https://developer.microsoft.com/graph/graph-explorer) --
see [Bring your own token](../../../packages/python/ess-outlook/README.md#bring-your-own-token).
`ess-messages` never prompts for sign-in. Sign in first with `ess-outlook login`
and `ess-webex login`. On each run it reports every source's state on stderr
(`ok`, `signed_out`, `not_configured`, or an error). A source that is not
configured is skipped. A configured source that is signed out or fails does not
stop the other: its messages still print, then the command exits non-zero
(4 for sign-in problems) with a hint naming the `login` command.

`ess-messages --auth-status` reports each source's state without fetching, one
`{source, state, message, hint}` record per source, and exits 4 if a source needs
sign-in. Use it rather than `ess-outlook auth-status` or `ess-webex auth-status` to
check what a fetch will see: each command loads the `.env` next to its own package,
so `ess-outlook` and `ess-messages` can hold different credentials.

For a permanent fix, get a dedicated app registration: an application entry in your
organization's Microsoft Entra ID that identifies this tool, and only this tool,
when it signs in. Register it as a single-tenant public client with delegated
`Mail.ReadWrite` on Microsoft Graph and `http://localhost` as a redirect URI. Set
its Application (client) ID and Directory (tenant) ID as `CLIENT_ID` and
`TENANT_ID`.

## Usage

```bash
ess-messages                          # Latest 25 from both sources
ess-messages --auth-status            # Check sign-in for both sources; fetch nothing
ess-messages --since 7d --sentiment   # The last week, with sentiment scores
ess-messages --since 2026-04-06 --until 2026-04-07   # One local day
ess-messages --limit 10               # Limit results
ess-messages --email-only             # Only email
ess-messages --webex-only --webex-max-rooms 50   # Read more Webex spaces
ess-messages --webex-rooms R1,R2      # Specific Webex rooms
ess-messages --quiet                  # Report only failed sources on stderr
ess-messages --plain                  # Tab-separated, even on a terminal
ess-messages --since 7d --sentiment | jq -c 'select(.sentiment.label == "negative")'
```

`--since` and `--until` take a duration back from now (`7d`, `12h`, `P7D`) or a
date or timestamp (`2026-11-24`, `2026-11-24T05:00:00Z`; local time without an
offset); `--verbose` prints the resolved UTC window on stderr. `--limit`
defaults to 25, or 500 with a window; stderr says when the limit cut the window
short. Without `--webex-rooms`, Webex reads the
`--webex-max-rooms` most recently active spaces (default 25) and skips those
idle since the window began. Sentiment comes from
[ess-sentiment](../../../packages/python/ess-sentiment/README.md) (VADER: offline
and deterministic); email is scored on its subject and preview.

### Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Every requested source was read |
| 1 | A source failed; the others' messages were still printed |
| 2 | Usage error |
| 4 | A source needs sign-in or setup; the others' messages were still printed |
| 5 | Transient failure; retry later |

## Running Tests

```bash
uv run pytest examples/python/ess-messages/
```
