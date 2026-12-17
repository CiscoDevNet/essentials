# Webex Bot Patterns

Patterns for building a Webex bot that does more than echo: collecting a run of
messages, multi-step card forms, handing a conversation off to a new space, paging
answers, enriching the sender, and authorizing actions on records. Each pattern gives
the problem, the approach in Webex REST and Adaptive Card terms, a short snippet, and
the pitfalls found the hard way.

The patterns come from several production bots built on
[Botkit](https://github.com/howdyai/botkit) 4 and
[`botbuilder-adapter-webex`](https://www.npmjs.com/package/botbuilder-adapter-webex).
Botkit's repository has been archived since 2024, so the approaches here are written
against the Webex REST API and the Adaptive Card schema rather than Botkit. Where a
snippet uses a Botkit call, the comment names the REST call behind it.
[`examples/javascript/ess-webex-bot`](../../examples/javascript/ess-webex-bot/) runs
most of them.

The snippets call Webex through one small helper:

```js
async function webex(path, { method = "GET", query, body } = {}) {
  const url = new URL(path, "https://webexapis.com/v1/");
  for (const [key, value] of Object.entries(query ?? {})) {
    url.searchParams.set(key, value);
  }
  const response = await fetch(url, {
    method,
    headers: {
      Authorization: `Bearer ${process.env.WEBEX_BOT_ACCESS_TOKEN}`,
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error(`${method} ${path}: ${response.status}`);
  return response.status === 204 ? undefined : response.json();
}
```

## Contents

- [Server bots and notifier bots](#server-bots-and-notifier-bots)
- [Capture a run of messages](#capture-a-run-of-messages)
- [Multi-step card forms](#multi-step-card-forms)
- [Space handoff](#space-handoff)
- [Page search answers without state](#page-search-answers-without-state)
- [Enrichment middleware](#enrichment-middleware)
- [Record-level authorization](#record-level-authorization)
- [Flag-gated skill loading](#flag-gated-skill-loading)
- [A logger with an optional cloud transport](#a-logger-with-an-optional-cloud-transport)
- [Version a Dialogflow agent with DVC](#version-a-dialogflow-agent-with-dvc)
- [Link-out commands](#link-out-commands)
- [Lessons](#lessons): escape SOQL, keep values out of manifests, build URLs with `URL`,
  and format card dates as strict RFC 3339

## Server bots and notifier bots

**Problem.** "We need a bot" can mean two very different things, with very different
costs.

**Approach.** A _server_ bot reads the messages sent to it, acts, and replies. It
needs a bot token from [developer.webex.com](https://developer.webex.com), server code
behind a public webhook URL, and hosting.

```mermaid
sequenceDiagram
    participant user as Sender
    participant bot as Server bot
    participant systems as Other apps

    user ->>+ bot: Asks a question
    bot ->>+ systems: Queries
    systems ->>- bot: Returns data
    bot ->>- user: Replies with an answer
```

A _notifier_ bot only sends messages, like a mailing list. It needs a bot token and one
`POST /messages` call from any code you already run, with no webhook and no hosting.

```mermaid
sequenceDiagram
    participant system as App code
    participant bot as Notifier bot
    participant user as Recipient

    system ->> bot: Requests a message
    bot ->> user: Sends the message
```

```js
await webex("messages", {
  method: "POST",
  body: { toPersonEmail: "ada@example.com", markdown: "Build **42** passed." },
});
```

**Pitfalls.**

- A server bot can notify too: any process holding its token can send as it, and the
  recipient's reply reaches the server. Start with a notifier and grow it into a server
  bot under the same identity, rather than running two bots.
- The token is the bot. Anyone who has it can read the bot's spaces and post as it, so
  store it like a password.

## Capture a run of messages

**Problem.** A user wants the bot to collect the conversation that led up to a
request, such as the last 25 messages or everything in a thread, and pick the ones
that matter.

**Approach.** List the space's messages with `GET /messages`. In a group space a bot
must pass `mentionedPeople=me`, so it sees only the messages that mention it; in a 1:1
space it sees everything. For a thread, pass `parentId`. Otherwise pass
`beforeMessage` to get the messages before the request. Then send a card with one
checkbox per message so the user can mark the relevant ones.

```js
async function listRelatedMessages(request, max = 25) {
  const message = await webex(`messages/${request.id}`);
  const query = { roomId: message.roomId, max };
  if (message.roomType === "group") query.mentionedPeople = "me";
  if (message.parentId) query.parentId = message.parentId;
  else query.beforeMessage = message.id;

  const { items } = await webex("messages", { query });
  return items;
}
```

**Pitfalls.**

- In a group space the bot cannot read messages that don't mention it. If you need
  the whole conversation, say so in the reply ("I can only see messages that mention
  me") or ask people to forward the messages in a 1:1 space.
- `max` cannot exceed 100 when `mentionedPeople` is set.
- A `parentId` query returns the replies, not the thread's first message. Fetch that
  one separately with `GET /messages/{parentId}`.
- The webhook payload is thin. Fetch the message with `GET /messages/{id}` to get its
  `parentId` and `roomType` instead of guessing.
- Putting every captured message into the card's submit data, so the selection
  handler has them back, makes the card large. Send message IDs and fetch the text
  again when the user submits.

## Multi-step card forms

**Problem.** A request needs more fields than one card can hold comfortably, and some
choices depend on earlier ones: pick an area first, then a topic within it.

**Approach.** Every `Action.Submit` carries a `data` object. Webex merges it with the
card's inputs and delivers the result as an attachment action: a webhook on the
`attachmentActions` resource, followed by `GET /attachment/actions/{id}` to read the
`inputs`. Put a `step` in each card's submit data, route on it, and build the next card
from the inputs so far. Carry the earlier answers forward in the next card's submit
data, so the bot keeps no session state.

```js
function areaCard() {
  return {
    type: "AdaptiveCard",
    version: "1.2",
    body: [
      { type: "TextBlock", text: "Area" },
      { type: "Input.ChoiceSet", id: "area", style: "compact", value: "network",
        choices: AREAS.map(({ id, title }) => ({ title, value: id })) },
    ],
    actions: [{ type: "Action.Submit", title: "Next", data: { form: "request", step: 1 } }],
  };
}

function topicCard(inputs) {
  const { topics } = AREAS.find(({ id }) => id === inputs.area);
  return {
    type: "AdaptiveCard",
    version: "1.2",
    body: [
      { type: "TextBlock", text: "Topic" },
      { type: "Input.ChoiceSet", id: "topic", style: "compact",
        choices: topics.map((t) => ({ title: t, value: t })) },
      { type: "Input.Text", id: "description", isMultiline: true, maxLength: 500 },
    ],
    actions: [{ type: "Action.Submit", title: "Submit",
      data: { form: "request", step: 2, area: inputs.area } }],
  };
}

function nextStep(inputs) {
  if (inputs.form !== "request") return null;
  return { 1: "chooseTopic", 2: "submit" }[inputs.step] ?? null;
}
```

**Pitfalls.**

- Every card action in the bot arrives on the same event, and the `Command` base class
  in `@cisco/bot-commands` subscribes every command to it. Each card's submit data
  needs a field naming its form (`form: "request"` above), and each handler must
  ignore the others.
- Submit data is not trusted input. Anyone in the space can submit the card, and the
  inputs reach the bot through an API any client can call. Recheck authorization on
  every step, and validate the carried-forward values against the allowed choices.
- Multi-select `Input.ChoiceSet` values arrive as one comma-joined string. A value that
  contains a comma breaks the split; use IDs as choice values and split on `,`.
  Appending a delimiter to each value and splitting on it leaves the delimiter on the
  last item.
- Clients that can't render the card show the message's `text`. Always set it, and say
  where the card works.

## Space handoff

**Problem.** A request needs its own conversation with the requester and the people who
will help, away from the space where it was asked.

**Approach.** `POST /rooms` creates the space; the bot that creates it is a member
automatically. `POST /memberships` adds the requester and anyone else. Post the request
summary to the new space, record the space ID on the request, and reply in the
original space with where to look.

```js
async function handOff(request, requesterId, helperIds = []) {
  const room = await webex("rooms", {
    method: "POST",
    body: { title: `${request.subject} - Request ${request.number}` },
  });
  for (const personId of [requesterId, ...helperIds]) {
    await webex("memberships", { method: "POST", body: { roomId: room.id, personId } });
  }
  await webex("messages", {
    method: "POST",
    body: { roomId: room.id, markdown: summaryMarkdown(request) },
  });
  await saveRequest({ ...request, spaceId: room.id });
  return room;
}
```

**Pitfalls.**

- Record the space ID on the request as soon as the space exists. If a later step
  fails, the space is otherwise orphaned and nobody can find it.
- In Botkit, `bot.startConversationInRoom(roomId, user)` switches every later
  `bot.say` to the new space. Switch back before replying in the original space, or
  call `POST /messages` with an explicit `roomId` and skip the context switch.
- Adding a person who is already a member returns 409. Treat it as success.
- Space titles are not unique. Link to the space by ID
  (`webexteams://im?space=<id>` for the desktop app) rather than telling people to
  search for the title.

## Page search answers without state

**Problem.** A search returns more answers than one card should show, and the bot
should not keep per-user state between "Search" and "More results".

**Approach.** Show the first few answers. Put the rest, trimmed to what a card needs,
into the "More results" button's submit data. When the user clicks, the remaining
answers come back in the attachment action, and the bot renders the next page from
them. Two related tricks fit here:

- Treat any message ending in `?` as a question, so users don't need a keyword.
- When nothing matches, offer a card whose submit data names another command's form
  (`form: "request"`), so the request command picks it up without the search command
  importing it.

```js
function chunk(items, size) {
  const pages = [];
  for (let i = 0; i < items.length; i += size) pages.push(items.slice(i, i + size));
  return pages;
}

function answersCard(question, answers, perPage = 3) {
  const [page, ...rest] = chunk(answers, perPage);
  const remaining = rest.flat();
  const action = remaining.length
    ? { type: "Action.Submit", title: "More results",
        data: { form: "ask", request: "more", question, answers: remaining } }
    : { type: "Action.Submit", title: "Ask a person", data: { form: "request", question } };
  return {
    type: "AdaptiveCard",
    version: "1.2",
    body: (page ?? []).map(({ title, url, snippet }) => ({
      type: "TextBlock", wrap: true, text: `[${title}](${url})\n\n${snippet}`,
    })),
    actions: [action],
  };
}
```

**Pitfalls.**

- Message attachments have a size limit. Carry only the fields the card renders, and
  cap the total number of answers.
- Whoever clicks "More results" sees the next page, and in a group space that may not
  be the person who asked. Don't put anything in submit data that the whole space
  shouldn't see.
- A search API may ignore its own `limit` parameter. Slice the results yourself.

## Enrichment middleware

**Problem.** Commands need more about the sender than Webex provides, such as a role,
region, or service level from a directory, without every command looking it up.

**Approach.** Run a chain of ingest middleware that each add properties to one shared
person object, cached by person ID. The first adds the Webex profile
(`GET /people/{personId}`); a later one asks a directory service for the rest. Inject
the service, so tests and local runs can pass a fake one, and share one cache across
the chain.

```js
const ENRICHED = { role: "_role", region: "_region", level: "_serviceLevel" };

function enrich(directory, cache = new Map()) {
  return async (bot, message, next) => {
    const personId = message.personId || message.actorId;
    const person = cache.get(personId) ?? {};
    const missing = Object.values(ENRICHED).some((key) => !(key in person));
    if (missing && person._primaryEmail) {
      const found = (await directory.getPerson(person._primaryEmail)) ?? {};
      for (const [from, to] of Object.entries(ENRICHED)) person[to] = found[from] ?? null;
    }
    cache.set(personId, person);
    message._person = person;
    next();
  };
}
```

**Pitfalls.**

- Derive the "already enriched" check from the same mapping that writes the
  properties. One bot listed `_country` as required but wrote `_salesCountry`, so the
  check never passed and it called the directory on every message.
- Store `null` for a property the directory doesn't have, so "looked up, not found"
  isn't mistaken for "not looked up yet".
- Card submissions carry no `personEmail`. Read the email from the profile an earlier
  middleware cached.
- `Object.assign(person, fetched)` right after `mergeWith(person, fetched, joinArrays)`
  overwrites the arrays the merge just joined. Pick one.
- A cache with no expiry keeps a person's role until the process restarts. Add a TTL
  if roles change.

## Record-level authorization

**Problem.** The bot lets people change records in another system, and not everyone
may change every record.

**Approach.** Check three independent layers, and allow the action only when all three
pass:

1. **Record allowlist.** Only these record IDs may be changed.
2. **Role allowlist.** Only these people, or people with this role, may change records.
3. **Domain match.** The person's email domain is your organization's, or the domain of
   the partner named on the record.

```js
function sameRecordId(a, b) {
  // 18-character record IDs are the 15-character ID plus a case-safe suffix.
  return a.slice(0, 15) === b.slice(0, 15);
}

function emailDomain(email) {
  return email.split("@").pop().toLowerCase();
}

function websiteDomain(website) {
  return new URL(website.includes("://") ? website : `https://${website}`)
    .hostname.toLowerCase().replace(/^www\./, "");
}

function canUpdate(record, person, policy) {
  const recordAllowed = policy.recordIds === "*" ||
    policy.recordIds.some((id) => sameRecordId(id, record.id));
  const personAllowed = policy.people === "*" ||
    policy.people.includes(person.id) || person.roles.includes(policy.role);
  const domain = emailDomain(person.email);
  const partner = record.partnerWebsite && websiteDomain(record.partnerWebsite);
  const domainAllowed = domain === policy.ownDomain ||
    (policy.partnersEnabled && domain === partner);
  return recordAllowed && personAllowed && domainAllowed;
}
```

**Pitfalls.**

- Fail closed. One bot read an empty allowlist as "everyone", so a missing environment
  variable would have opened every record. Require an explicit `*` for "all", and treat a
  list that can't be parsed as empty.
- Compare 15- and 18-character IDs on their first 15 characters, case-sensitively.
  Comparing an 18-character allowlist entry with a 15-character ID fails, and
  lowercasing makes different 15-character IDs collide.
- Compare domains for equality after lowercasing. `endsWith("corp.test")` also
  matches `notcorp.test`.
- Run the check when the action is submitted, not only when the form is shown, since
  submit data can be replayed.

## Flag-gated skill loading

**Problem.** Skills ship at different speeds, and one skill that fails to load
shouldn't take the bot down.

**Approach.** Give each skill an environment flag, load it only when the flag is on,
wrap each load in its own `try`, and log one "enabled" or "disabled" line per skill.
Load the catch-all skill (help, or a default answer) last.

```js
const SKILLS = [
  { name: "status", flag: "SKILL_STATUS_IS_ON" },
  { name: "request", flag: "SKILL_REQUEST_IS_ON" },
  { name: "ask", flag: "SKILL_ASK_IS_ON" },
  { name: "help", flag: null },
];

function loadSkills(controller, env, logger) {
  for (const { name, flag } of SKILLS) {
    if (flag && !isOn(env[flag])) {
      logger.info(`${name} skill disabled`);
      continue;
    }
    try {
      controller.loadModule(path.join(__dirname, "skills", name));
      logger.info(`${name} skill enabled`);
    } catch (error) {
      logger.error(`${name} skill failed to load`, error);
    }
  }
}

function isOn(value) {
  return ["1", "true", "yes", "on"].includes(String(value ?? "").trim().toLowerCase());
}
```

**Pitfalls.**

- Environment values are strings, and `"false"` is truthy. Parse flags explicitly.
- Handlers fire in the order they were registered, and the first match wins. A skill
  that matches broadly, such as "anything ending in `?`", hides every skill loaded
  after it.
- A skill can load and still be broken because a service it needs is down. Log the
  service connection separately from the skill.

## A logger with an optional cloud transport

**Problem.** Local runs should log to the console; deployed runs should also log to a
cloud service, and the bot must start even when the cloud service is unreachable.

**Approach.** Create the logger with only a console transport. Authenticate to the
cloud service, add its transport only if that succeeds, and start the bot in
`finally`, so it starts either way. Log errors as `{ message, stack }` rather than the
whole error object.

```js
const logger = winston.createLogger({ transports: [new winston.transports.Console()] });

cloudAuth()
  .then(() => {
    const cloud = new CloudTransport();
    logger.add(cloud);
    logger.exceptions.handle(cloud);
    logger.info("Cloud logging enabled.");
  })
  .catch((error) => logger.error("Cloud logging disabled.", truncate(error)))
  .finally(() => startBot());

function truncate({ message, stack }) {
  return { message, stack };
}
```

**Pitfalls.**

- Axios errors carry the request configuration, including the `Authorization`
  header. Logging the raw error sends the token to the log service. Truncate first.
- Logging the whole person object from enrichment middleware puts names, emails, and
  phone numbers in the logs. Log the person ID.

## Version a Dialogflow agent with DVC

**Problem.** A Dialogflow agent's intents and entities are edited in its web console,
which has no way to promote changes from a sandbox to development, staging, and
production.

**Approach.** Export the agent as a zip of JSON files and import it into the next
environment. Exported agents can hold personal data from the training phrases, and
they always hold object IDs, so don't commit the zip. Track it with
[DVC](https://dvc.org) instead: DVC stores the file elsewhere, such as a bucket or a
local cache, and git holds only its hash.

```sh
dvc add data/agents/conversational-agent.zip
git add data/agents/conversational-agent.zip.dvc data/agents/.gitignore
```

Script the export and import, passing arguments as an array:

```js
const { execFileSync } = require("node:child_process");

function exportAgent({ projectId, destination, account }) {
  const args = ["alpha", "dialogflow", "agent", "export", `--destination=${destination}`];
  if (projectId) args.push(`--project=${projectId}`);
  if (account) args.push(`--account=${account}`);
  execFileSync("gcloud", args, { stdio: "inherit" });
}
```

```mermaid
sequenceDiagram
    participant dev as Developer
    participant repo as Local repo
    participant sandbox as Sandbox agent
    participant agent as Project agent

    dev ->> sandbox: Edit intents and entities
    dev ->> sandbox: Export agent
    sandbox ->> repo: agent.zip
    dev ->> repo: Import into the project
    repo ->> agent: agent.zip

    loop Test the agent
        dev ->> repo: Change the bot code
        dev ->> agent: Send a request
        agent ->> dev: Intents and entities
    end

    dev ->> repo: Commit code and the agent's .dvc file
```

**Pitfalls.**

- Building the command as one string and passing it to `execSync` runs it through a
  shell, so a project ID or path from an environment variable can inject commands.
  Use `execFileSync` with an argument array.
- An import changes the target agent in place. Export the target first, and commit its
  hash, so you can roll back.
- The `gcloud` Dialogflow agent commands were alpha commands for Dialogflow ES. Check
  that they still exist before scripting them.

## Link-out commands

**Problem.** Many bot requests have a simple answer: go to this page, such as a support
portal, a booking form, or a status page.

**Approach.** Match a list of phrases, including common misspellings, and reply with a
card that has one `Action.OpenUrl` button, plus a text fallback with the URL. Record an
analytics event that names the destination, so you can see which links people need.

```js
const phrases = ["status", "status page", "is it down", "outage", "stauts"];

function linkOutReply(url) {
  return {
    text: `See ${url}`,
    attachments: [{
      contentType: "application/vnd.microsoft.card.adaptive",
      content: {
        type: "AdaptiveCard",
        version: "1.2",
        body: [{ type: "TextBlock", text: "Service status", weight: "bolder" }],
        actions: [{ type: "Action.OpenUrl", title: "Open status page", url }],
      },
    }],
    event: { name: "Support Link Viewed", properties: { destination: "status" } },
  };
}
```

**Pitfalls.**

- A link-out command is so small that it's tempting to give it its own bot. Several
  such bots turned out to be one card each. Make it a skill in an existing bot.
- Anchor phrases to the start of the message, or "my status report" triggers it.

## Lessons

### Escape SOQL

One bot searched records with
`WHERE Name LIKE '%${encodeURIComponent(name)}%'`. `encodeURIComponent` leaves `'`
alone, so a name containing a quote ended the string literal: SOQL injection.
URL-encoding is not SOQL escaping. Escape backslashes and quotes, and in a `LIKE`
pattern also the wildcards:

```js
function escapeSoql(value) {
  return value.replace(/[\\']/g, (c) => `\\${c}`);
}

function escapeSoqlLike(value) {
  return escapeSoql(value).replace(/[%_]/g, (c) => `\\${c}`);
}

const soql = `SELECT Id, Name FROM Account WHERE Name LIKE '%${escapeSoqlLike(name)}%'`;
```

Better still, use a client that binds parameters, if your API allows it.

### Keep values out of deployment manifests

A Kubernetes manifest was committed with the bot token, the webhook secret, an
analytics key, and a CRM client secret and password as literal `value:` entries. Secret scanners
recognized none of them, because they had no known prefix or format. Commit manifests
with references only, such as `value: ${BOT_ACCESS_TOKEN}` rendered by `envsubst` at
deploy time, or `valueFrom.secretKeyRef`, and keep the values in a secret store. When
you clean up a leak, search for the known values themselves, not only for patterns.

### Build URLs with `URL`, not `path.join`

`path.join("https://web.example.com/spaces/", id)` collapses `//` to `/` and returns
`https:/web.example.com/spaces/<id>`. On Windows it also uses backslashes. Use
`new URL(id, "https://web.example.com/spaces/")`, and keep the trailing slash on the
base.

### Format card dates as strict RFC 3339

The [`DATE()` and `TIME()` functions](https://learn.microsoft.com/en-us/adaptive-cards/authoring-cards/text-features)
in an Adaptive Card `TextBlock` localize a timestamp on the reader's device, but only
when it is strict RFC 3339, such as `2017-02-14T06:08:00Z` or
`2017-02-14T06:08:00-07:00`. Anything else shows the raw string. Two formats a bot
meets every day fall outside the documented ones:

| Source | Example | Problem |
| --- | --- | --- |
| JavaScript `toISOString()`, and timestamps from many APIs | `2014-06-20T20:35:16.172Z` | Milliseconds |
| Salesforce | `2020-04-07T13:52:04.000+0000` | Milliseconds, and an offset without a colon |

Normalize before you build the card:

```js
const cardTime = (value) =>
  new Date(value).toISOString().replace(/\.\d{3}Z$/, "Z");

const text = `Opened {{DATE(${cardTime(record.CreatedDate)}, SHORT)}}`;
```

`Date` parses the Salesforce form in Node, and the result is always UTC, which the card
then shows in the reader's time zone.
