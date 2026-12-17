const { name, version, description } = require("../package.json");

function isOn(value) {
  return ["1", "true", "yes", "on"].includes(String(value ?? "").trim().toLowerCase());
}

/**
 * Parses a comma-separated allowlist. `*` allows everyone; unset or empty allows nobody.
 * @param {string|undefined} value
 * @returns {"*"|string[]}
 */
function parseList(value) {
  const items = String(value ?? "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
  return items.includes("*") ? "*" : items;
}

function loadConfig(env = process.env) {
  return {
    bot: {
      name,
      version,
      description,
      environment: env.NODE_ENV || "development",
      accessToken: env.WEBEX_BOT_ACCESS_TOKEN,
      secret: env.WEBEX_BOT_SECRET,
      publicUrl: env.WEBEX_BOT_PUBLIC_URL,
    },
    flags: env,
    request: {
      allowedPeople: parseList(env.REQUEST_ALLOWED_PEOPLE),
      allowedDomains: parseList(env.REQUEST_ALLOWED_DOMAINS),
      helperEmails: parseList(env.REQUEST_HELPER_EMAILS).filter((email) => email !== "*"),
    },
    status: {
      maxMinutes: Number.parseInt(env.STATUS_MAX_MINUTES, 10) || 60,
    },
  };
}

function requireBotSettings({ bot }) {
  const missing = [
    ["WEBEX_BOT_ACCESS_TOKEN", bot.accessToken],
    ["WEBEX_BOT_PUBLIC_URL", bot.publicUrl],
  ]
    .filter(([, value]) => !value)
    .map(([key]) => key);
  if (missing.length) {
    throw new Error(`Missing ${missing.join(", ")}. Copy .env.example to .env and fill it in.`);
  }
}

module.exports = { isOn, parseList, loadConfig, requireBotSettings };
