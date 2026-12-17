const DEFAULT_MINUTES = 15;

/** Reads "away 30" as 30 minutes; anything else is the default. */
function parseMinutes(text, fallback = DEFAULT_MINUTES) {
  const match = /\b(\d{1,4})\b/.exec(text ?? "");
  const minutes = match ? Number.parseInt(match[1], 10) : fallback;
  return minutes > 0 ? minutes : fallback;
}

function formatMinutes(minutes) {
  return `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
}

module.exports = { DEFAULT_MINUTES, parseMinutes, formatMinutes };
