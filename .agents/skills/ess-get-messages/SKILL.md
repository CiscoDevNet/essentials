---
name: ess-get-messages
description: >-
  Catch the user up on their email (Microsoft Outlook) and Webex messages from the
  last N days: check sign-in first, fetch everything in the window with
  deterministic sentiment scores, group it into conversations, and present a digest
  with what needs a reply first, then tense or negative threads, then FYI. Use when
  the user says "catch me up", "I was away for a week", "what did I miss",
  "summarize my messages", "anything urgent in my inbox or Webex", or asks for a
  digest of recent email and chat since a date.
license: Apache-2.0
compatibility: >-
  Requires the ess-messages, ess-outlook, and ess-webex command-line tools (on PATH,
  or in a uv project run through `uv run`) and python3 3.10+. Needs network
  access to Microsoft Graph and Webex, and an Outlook app registration and Webex
  OAuth integration already configured for those tools.
metadata:
  author: Matt Norris
  version: "1.0.0"
---

# Get Messages

Turn a week of email and Webex into a short, ordered digest. The tools do the
deterministic parts (sign-in checks, fetching, sentiment scoring, grouping); you
read the grouped result and write the summary.

`SKILL_DIR` below is the absolute path of the directory containing this `SKILL.md`.
Do not use a repo-relative path; the skill may be installed outside the repo.

## Before you start

- **Find the tools.** If `command -v ess-messages` fails, the tools may live in a uv
  project: run every command below from that project's root with `uv run` in front
  (`uv run ess-messages ...`). The tools load credentials from their own
  configuration, such as a `.env` file next to each tool; never read or print it.
  If you cannot find the tools, ask the user where they are.
- **Pick the window.** "Away for a week" means `--since 7d`; "since Monday" means
  `--since <that date>` (`YYYY-MM-DD`, local midnight); "last Tuesday" means
  `--since <that date> --until <the day after>`. With no hint, use `--since 7d`
  and say so. Add `--verbose` to see the exact UTC window on stderr.
- **Know who "me" is.** Find the user's email address (from the conversation, or
  `git config user.email`), so the digest can tell threads they already answered
  from threads waiting on them. Ask if you cannot tell. Email is fetched from the
  Inbox only; Sent Items are not read. For email, `last_from_me` and `--me` help
  only when the user's own message is in the Inbox (a reply they sent is not).
  Webex is unaffected: it includes the user's own messages.

## Workflow

### 1. Check sign-in

```bash
ess-messages --json --auth-status
```

This checks sign-in with the same configuration the fetch in step 4 uses, and
fetches nothing. One JSON line per source, `outlook` and `webex`, with `state`,
`message`, and `hint` (the command to run when not `ok`). States: `ok`,
`signed_out`, `not_configured`, `auth_required`, `transient`, or `error`. The exit
code is 0 when every configured source is `ok`, 4 when one needs sign-in or setup,
5 when a service is unreachable (retry shortly), and 1 for any other failure.

Check with `ess-messages`, not with `ess-outlook auth-status` or
`ess-webex auth-status`: each tool may load its own credentials, so only
`ess-messages` reports what the fetch will see.

### 2. STOP: sign in to Outlook if needed

If Outlook is `signed_out`, do not fetch anything yet.

1. Start `ess-outlook login` in the background (it blocks until the user finishes,
   up to about 15 minutes). Run it with the same configuration `ess-messages` sees:
   the same working directory and environment (and so the same `.env`). Never print
   credentials.
2. Within a few seconds it prints a framed "Microsoft sign-in" block on stderr with
   a verification URL, a short code, and the time the code expires, and opens that
   URL in the browser. Read the code from the
   output and put the URL and the code in your reply as your first lines, so the
   user cannot miss them.
3. Wait for the process to exit. Anything other than exit 0: read
   [references/auth-outlook.md](references/auth-outlook.md), tell the user what
   failed, and offer to continue with Webex only.
4. After exit 0, rerun `ess-messages --json --auth-status` and confirm the `outlook`
   record is `ok` before fetching. If it is still `signed_out` or `not_configured`,
   stop and tell the user the two tools use different configuration. Do not
   continue to step 4.

If Outlook is `auth_required` and its message starts with `GRAPH_TOKEN_COMMAND`,
the token program's saved sign-in has ended. Do not run `ess-outlook login`. Ask
the user to run the `hint` command once, for example
`ess-microsoft-graph-explorer token --headed`: it opens a browser window where they
sign in. Run it in the background yourself if they agree, wait for exit 0, then go
back to step 1. If they decline, continue with Webex only.

If Outlook is `not_configured`, the tool has no app registration; tell the user and
continue with Webex only (`--webex-only`) unless they want to set it up first.

### 3. Sign in to Webex if needed

If Webex is `signed_out` and `WEBEX_ACCESS_TOKEN` is set, `ess-webex login` will not
help: the environment token takes priority over the saved sign-in. The user must
remove or replace that variable; never display its value. Otherwise run
`ess-webex login` in the background. It opens the browser for Webex sign-in and
waits up to five minutes. Tell the user to finish sign-in in the browser, then wait
for exit 0.

In both cases, rerun `ess-messages --json --auth-status` and require Webex to be
`ok`. Login exit 0 alone is not enough. If they decline, or Webex is still not `ok`,
continue with `--email-only`.

### 4. Fetch the window

Messages are private: write them to a temporary file only you can read, and delete
it at the end.

```bash
umask 077
messages=$(mktemp "${TMPDIR:-/tmp}/ess-messages.XXXXXX")
ess-messages --since 7d --sentiment > "$messages"
```

- Add `--email-only` or `--webex-only` for a source the user skipped in steps 2–3.
- Read stderr. One line per source reports its state. `Showing the newest 500` means
  the window holds more: rerun with a higher `--limit`. A heavy Webex user may need
  `--webex-max-rooms 50` to reach quieter spaces.
- Exit 0 means every source was read. Exit 4 or 1 with records in the file means one
  source failed and the other was read: carry on, and name the missing source in the
  digest. An empty file and a non-zero exit means nothing was read; go back to step 1.

### 5. Group into conversations

```bash
python3 "$SKILL_DIR/scripts/summarize.py" --json --me ada@example.com "$messages"
```

Repeat `--me` for each of the user's addresses. One JSON line per conversation (an
email thread, or a Webex space or direct conversation), already sorted:

| Bucket | Meaning |
| ------ | ------- |
| `needs_reply` | The latest message is from someone else and asks a question. |
| `negative` | Mean sentiment is negative, or at least a fifth of the messages are strongly negative. |
| `fyi` | Everything else. |

Each record also has `title`, `message_count`, `participants`, `first_at`, `last_at`,
`last_sender`, `last_from_me`, `last_message_preview`, `most_negative_preview`, and
`sentiment` counts. For conversations you will summarize, read their messages from
`$messages` (match on `object.name`, and `object.context` for email) rather than
relying on the previews alone.

### 6. Present the digest

Follow [references/output-format.md](references/output-format.md): needs a reply,
then negative or tense, then FYI, each conversation as one line saying who, what,
and when. Then delete the temporary file: `rm -f "$messages"`.

## Judging the buckets

The buckets are a deterministic first pass; you make the final call.

- Sentiment comes from VADER, a word-list model. It misreads technical language
  ("kill the process", "failed build", "blocker") as negative and misses sarcasm.
  Read a `negative` conversation before calling it tense; move it to FYI if it is
  only shop talk.
- `needs_reply` keys on a question mark. A rhetorical question or a broadcast to a
  large space may not need the user; a direct request phrased without a `?` may. A
  direct conversation (a Webex space titled with one person's name, or email sent
  only to the user) deserves more weight than a big group space.
- Email `needs_reply` flags are unverified: Sent Items are not read, so a reply the
  user already sent is invisible. In the digest, word them as "may need a reply, not
  confirmed against Sent Items". Webex flags are unaffected.
- Without `--me`, `last_from_me` is `null` and every trailing question counts as
  waiting on the user. Prefer passing `--me`.

## Gotchas

- Commands never prompt for sign-in. A signed-out source exits 4 with a hint naming
  the `login` command; only steps 2 and 3 sign in.
- Do not run `ess-outlook login` in the foreground with a short timeout: the code
  must reach the user before the command returns.
- Python may print `blake2b` or `blake2s` hash errors on start-up. They come from a
  Python build linked against a mismatched OpenSSL and do not affect sign-in or
  fetching; ignore them unless the command also exits non-zero.
- Never paste whole messages into the digest; summarize them in a line.
