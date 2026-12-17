# ess-webex-bot

> **Botkit is archived.** This example runs on [Botkit](https://github.com/howdyai/botkit) 4,
> whose repository has been archived since 2024 and gets no fixes. Use it to see the
> patterns working, not as the base for a new bot. The patterns themselves are
> framework-neutral and written up in
> [Webex bot patterns](../../../docs/reference/webex-bot-patterns.md).

A Webex bot that pages search answers without keeping state, captures messages from a
conversation, takes a two-step request form and hands it off to a new space, and sets
an away status through an API that clamps the time asked for.

```text
you:  how do I set up the vpn?
bot:  [card] Set up the VPN client · VPN disconnects every few minutes   [Ask a person]

you:  request
bot:  [card] Area: Network                                              [Next]
bot:  [card] Topic: VPN · Subject · Description                         [Submit]
bot:  Your request has its own space: VPN drops - Request 000001

you:  away 90
bot:  The limit is 60 minutes, so you're away for 60 minutes.
```

## Installation

From this directory:

```bash
npm install
cp .env.example .env
```

The `@cisco/*` packages come from the npm registry; they're published from this repo's
[`packages/javascript`](../../../packages/javascript/) directory.

Fill in `.env`:

- `WEBEX_BOT_ACCESS_TOKEN` and `WEBEX_BOT_SECRET`: create a bot at
  [developer.webex.com/my-apps](https://developer.webex.com/my-apps). The secret signs
  webhook payloads.
- `WEBEX_BOT_PUBLIC_URL`: a public HTTPS URL that reaches port `PORT` (3000 by default).
  For local runs, a tunnel such as `ngrok http 3000` gives you one. On start, the bot
  registers its webhooks at `<WEBEX_BOT_PUBLIC_URL>/api/messages`.

Never commit `.env`; it holds the bot's token.

## Usage

```bash
npm start
```

Message the bot directly, or @mention it in a group space.

| Skill | Say | Flag |
| --- | --- | --- |
| help | `help` | always on |
| diagnostic | `diagnose` | `SKILL_DIAGNOSTIC_IS_ON` |
| ask | anything ending in `?`, or `ask ...` | `SKILL_ASK_IS_ON` |
| capture | `capture` or `capture 10` | `SKILL_CAPTURE_IS_ON` |
| request | `request` | `SKILL_REQUEST_IS_ON` |
| status | `away 30`, `snooze 10`, `status` | `SKILL_STATUS_IS_ON` |

A flag is on when its value is `true`, `1`, `yes`, or `on`. Skills load in a fixed
order, each in its own `try`, and `ask` loads after the others because it matches any
question.

- **ask** searches an in-memory list of sample articles (`src/services/search.js`),
  shows three answers, and carries the rest in the "More results" button. With no
  answer, it offers the request form.
- **capture** lists the messages before yours, or the rest of your thread, as
  checkboxes. In a group space Webex only shows a bot the messages that mention it.
- **request** checks that you're allowed (`REQUEST_ALLOWED_PEOPLE` and
  `REQUEST_ALLOWED_DOMAINS`, both required; unset means nobody), asks for an area, then
  a topic from that area, then creates a space with you and `REQUEST_HELPER_EMAILS`.
- **status** calls a mock availability API (`src/services/status.js`) that accepts at
  most `STATUS_MAX_MINUTES`.

Every incoming message passes through two middlewares that share one cache: the
standard people middleware from `@cisco/bot-middleware`, which adds the Webex profile,
and `src/bot/middleware/enrich.js`, which adds a role, region, and service level from
a sample directory.

### Replacing the mock services

`src/services/index.js` builds the four services. Each is a small object with async
methods (`search(query, limit)`, `setAway(personId, minutes)`, `getPerson(email)`, and
the request store's `create`, `update`, `get`), so a real client with the same methods
drops in there without touching the skills.

## Tests

```bash
npm test
```

Jest covers the logic that doesn't need Webex: answer paging, request step routing and
validation, authorization, the message-list query, enrichment caching, the handoff
order, flag-gated loading, and the status service's clamping.

## License

Apache 2.0. See [LICENSE](LICENSE).
