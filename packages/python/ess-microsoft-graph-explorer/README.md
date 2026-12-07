# ess-microsoft-graph-explorer

Get a Microsoft Graph access token from
[Graph Explorer](https://developer.microsoft.com/graph/graph-explorer)'s
browser session, without copying it from the **Access token** tab.

```bash
ess-microsoft-graph-explorer token --headed     # once: sign in in the window
ess-microsoft-graph-explorer token              # later: headless, a few seconds
```

```json
{"access_token": "eyJ0eXAi...", "expires_at": "2026-12-02T22:07:00Z"}
```

Use it as `ess-outlook`'s token command, so an expired token renews itself:

```bash
# .env
GRAPH_TOKEN_COMMAND=ess-microsoft-graph-explorer --json token
```

## Installation

In a `uv` workspace, declare the dependency in your `pyproject.toml`:

```toml
[project]
dependencies = ["ess-microsoft-graph-explorer"]

[tool.uv.sources]
ess-microsoft-graph-explorer = { workspace = true }
```

Then run `uv sync --all-packages` from the workspace root. It uses the
system-installed Google Chrome through Playwright; no separate browser
download is needed.

## Usage

### `ess-microsoft-graph-explorer token [--headed] [--profile-dir DIR]`

Opens Graph Explorer in a saved Chrome profile and reads the bearer token
from Graph Explorer's own request to `graph.microsoft.com`.

| Option | Default | Description |
| --- | --- | --- |
| `--headed` | off | Show the window. When the session is signed out, clicks **Sign in** and waits up to 5 minutes for you to finish. |
| `--profile-dir` | `~/.ess-microsoft-graph-explorer/browser-profile` | Chrome profile that keeps the sign-in between runs. |

Output follows the mode: piped, one JSON object with `access_token` and
`expires_at`; on a terminal or with `--plain`, only the token, so
`"$(ess-microsoft-graph-explorer --plain token)"` captures it.

| Exit code | Meaning |
| --- | --- |
| 0 | Token printed |
| 1 | No token: sign-in timed out, the window was closed, or the token was unreadable |
| 2 | Usage error |
| 4 | Signed out; the JSON error's hint is `ess-microsoft-graph-explorer token --headed` |

### Python

```python
from ess_microsoft_graph_explorer import SignInRequiredError, get_token

try:
    result = get_token()
except SignInRequiredError:
    result = get_token(headed=True)
print(result.expires_at)
```

`get_token(*, headed=False, profile_dir=None, login_timeout_ms=300_000)`
returns a `GraphExplorerToken` (`access_token`, `expires_at`). It raises
`SignInRequiredError` when headless and signed out, and `GraphExplorerError`
for any other failure.

## How long a token lasts

The token is the one Graph Explorer issues to itself, with the scopes you
have consented to there. Add `Mail.Read` or `Mail.ReadWrite` under **Modify
permissions** if a mail call returns 403. Graph Explorer supports Continuous
Access Evaluation, so Microsoft Entra may issue it tokens that last up to
about a day rather than an hour, and can revoke them early. A caller should
read `expires_at` rather than assume a lifetime.

The saved profile keeps Graph Explorer signed in until your organization's
sign-in session ends. Then the next headless run exits 4, and one `--headed`
run signs in again.

This automates the same token you could copy from Graph Explorer by hand. If
your organization blocks device-code sign-in, a dedicated app registration
with a browser redirect is the supported long-term route; prefer it where you
can get one.

## Running Tests

```bash
uv run pytest packages/python/ess-microsoft-graph-explorer/
```

The tests replace the browser with a fake; none launches Chrome.

## License

Apache-2.0
