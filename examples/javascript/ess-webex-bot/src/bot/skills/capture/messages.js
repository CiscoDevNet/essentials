const FORM = "capture";
const SELECTED = "selected";
const DEFAULT_COUNT = 25;
/** `GET /messages` caps `max` at 100 when `mentionedPeople` is set. */
const MAX_WITH_MENTIONS = 100;

/**
 * Builds the `GET /messages` query for the messages before `message`, or for its
 * thread. In a group space a bot sees only messages that mention it, and must say so.
 * @param {{ id: string, roomId: string, roomType?: string, parentId?: string }} message
 */
function buildListQuery(message, count = DEFAULT_COUNT) {
  const query = { roomId: message.roomId, max: count };
  if (message.roomType === "group") {
    query.mentionedPeople = "me";
    query.max = Math.min(count, MAX_WITH_MENTIONS);
  }
  if (message.parentId) query.parentId = message.parentId;
  else query.beforeMessage = message.id;
  return query;
}

/** Reads "capture 10" as 10; anything else is the default. */
function parseCount(text, fallback = DEFAULT_COUNT) {
  const match = /\b(\d{1,3})\b/.exec(text ?? "");
  const count = match ? Number.parseInt(match[1], 10) : fallback;
  return count > 0 ? Math.min(count, MAX_WITH_MENTIONS) : fallback;
}

/** A multi-select ChoiceSet submits its values as one comma-joined string. */
function parseSelection(value) {
  return String(value ?? "")
    .split(",")
    .map((id) => id.trim())
    .filter(Boolean);
}

function choiceTitle({ personEmail, text = "" }, width = 80) {
  const line = `${personEmail}: ${text.replace(/\s+/g, " ").trim()}`;
  return line.length > width ? `${line.slice(0, width - 1)}…` : line;
}

module.exports = {
  FORM,
  SELECTED,
  DEFAULT_COUNT,
  MAX_WITH_MENTIONS,
  buildListQuery,
  parseCount,
  parseSelection,
  choiceTitle,
};
