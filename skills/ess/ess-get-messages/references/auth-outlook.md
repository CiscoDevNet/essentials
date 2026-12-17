# Outlook sign-in

`ess-outlook` signs in to Microsoft Graph with the OAuth device-code flow, or through
Graph Explorer when no app registration is set, and caches the sign-in, so later
commands refresh silently. Only `ess-outlook login` ever
asks the user to sign in; every other command exits 4 when it cannot refresh.

## What the user sees

`ess-outlook login` prints a framed block on stderr:

```text
╭───────────────────────────────────────────────────────────╮
│  Microsoft sign-in                                        │
│                                                           │
│  1. Open   https://microsoft.com/devicelogin              │
│  2. Enter  ABCD1234                                       │
│                                                           │
│  The code expires at 14:30. Waiting for sign-in...        │
╰───────────────────────────────────────────────────────────╯
```

Then it opens the URL in the default browser (not with `--no-browser`) and waits.
The user enters the code, picks their work account, and approves. The command
exits 0 and prints `{"source": "outlook", "state": "ok", ...}`.

The code expires at the time shown, typically 15 minutes later. If it expires, run
`login` again for a new code.

With `GRAPH_INTERACTIVE_AUTH=1`, `login` opens a browser sign-in directly instead of
showing a code, and falls back to the code if that fails.

### Graph Explorer sign-in

With no `CLIENT_ID`/`TENANT_ID` set and the `graph-explorer` extra installed (any
`uv sync --all-packages` workspace has it), `login` shows no code. It opens Graph
Explorer in a Chrome window, where the user signs in, and needs no app registration
or device code. `ess-outlook login --graph-explorer` forces this path. Later commands
read the token headlessly in a few seconds and cache it until it expires. The token
carries only the scopes the user consented to under **Modify permissions** in Graph
Explorer.

## States from `ess-messages --auth-status`

| State | Meaning | Next step |
| ----- | ------- | --------- |
| `ok` | A token is cached and refreshes silently. | Fetch. |
| `signed_out` | No cached sign-in, or it expired; with Graph Explorer, its saved browser session ended. | `ess-outlook login` (`ess-outlook login --graph-explorer` if an app registration is also set). |
| `not_configured` | No app registration, `GRAPH_ACCESS_TOKEN`, `GRAPH_TOKEN_COMMAND`, or `graph-explorer` extra. | Ask the user to configure the tool; skip Outlook meanwhile. |
| `auth_required` | `GRAPH_TOKEN_COMMAND` ran and failed; the message names it. | Run the `hint` (for example `ess-microsoft-graph-explorer token --headed`), not `login`. |

## Token command

With `GRAPH_TOKEN_COMMAND` set, `ess-outlook` runs that program for a token when
it has no other, and caches the token until it expires. With
`ess-microsoft-graph-explorer token`, a run is headless and takes a few seconds
while its saved browser session is signed in. Once that session ends, it exits 4
with the hint `ess-microsoft-graph-explorer token --headed`; that one command
opens a window for the user to sign in again.

## Failures

- **Sign-in fails with a hint about Conditional Access**: the tenant forbids device
  codes. Run `ess-outlook login --graph-explorer`, or with an app registration that
  allows `http://localhost`, set `GRAPH_INTERACTIVE_AUTH=1` and run `login` again.
- **`Graph refused the Graph Explorer token`**: the token lacks a scope. Ask the user
  to consent to the permission the message names under **Modify permissions** in
  Graph Explorer, then rerun the command.
- **`signed_out` right after upgrading `ess-outlook`**: it now also asks for
  `Calendars.ReadWrite`, which a sign-in cached by an older version lacks. Run
  `ess-outlook login` once to consent; with a Graph Explorer token, consent to
  `Calendars.ReadWrite` under **Modify permissions**.
- **`GRAPH_ACCESS_TOKEN is expired or invalid`** on stderr: a pasted token in the
  environment has expired. The tools ignore it and fall back to the cached sign-in;
  remove it from the environment to silence the warning.
- **`blake2b` / `blake2s` hash errors at start-up**: a Python build linked against a
  mismatched OpenSSL. They are noise, not a sign-in failure; judge by the exit code.
- **Exit 5** (transient): Graph is throttling or unreachable. Wait a minute and
  retry.
