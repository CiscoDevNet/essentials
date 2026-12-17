/**
 * Logs `{ message, stack }` instead of a raw error: HTTP client errors carry the
 * request headers, including the bot token.
 */
function truncate(error) {
  if (!(error instanceof Error)) return error;
  const { message, stack } = error;
  return { message, stack };
}

function log(level, message, detail) {
  const line = { level, time: new Date().toISOString(), message };
  if (detail !== undefined) line.detail = truncate(detail);
  console[level === "info" ? "log" : level](JSON.stringify(line));
}

module.exports = {
  info: (message, detail) => log("info", message, detail),
  warn: (message, detail) => log("warn", message, detail),
  error: (message, detail) => log("error", message, detail),
  truncate,
};
