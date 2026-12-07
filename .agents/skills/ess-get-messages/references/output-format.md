# Digest format

Lead with the answer to "what do I need to do?", then what to watch, then the rest.
One line per conversation; the user can ask to drill into any of them.

## Template

```markdown
**Last 7 days** (Nov 24 – Dec 1): 312 messages in 24 conversations. 5 need a reply,
1 looks tense. Outlook was not read (signed out).

### Needs a reply
- **Ada Lovelace** (Webex, direct) – asked whether the design review moves to
  Thursday. *Dec 1, 2:15 PM*
- **Q1 budget** (email, 4 messages) – Grace wants your headcount numbers by Friday.
  *Nov 30*

### Tense or negative
- **Release train** (Webex space, 28 messages) – frustration over the staging outage;
  Linus asked who owns the rollback. *Nov 29*

### FYI
- **Platform updates** (Webex space, 123 messages) – mostly thanks and status; the
  new runner image shipped Tuesday.
- 12 more conversations with no action: newsletters, automated alerts, and two
  resolved threads.
```

## Rules

- **First line**: the window, total messages and conversations, the counts that
  matter, and any source that was not read.
- **Each line**: bold name (the person for a direct conversation, otherwise the
  title), then source and size in parentheses, then one sentence on what it is
  about and what is being asked, then the time of the latest message in italics.
  Use local time.
- **Order** within each section: most recent first. Move a conversation between
  sections when reading it shows the bucket was wrong (see "Judging the buckets" in
  `SKILL.md`), and do not mention the move.
- **FYI**: list at most about five; roll the rest into one summary line.
- **Empty sections**: say "Nothing needs a reply." rather than dropping the heading.
- **Privacy**: summarize, never quote long passages, and never include message IDs.
- End by offering to open a conversation, draft a reply, or widen the window.
