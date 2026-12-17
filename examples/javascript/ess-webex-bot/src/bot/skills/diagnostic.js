const { Diagnostic } = require("@cisco/bot-commands");

function create({ config }) {
  const { name, version, description, environment } = config.bot;
  return new Diagnostic({ name, version, description, environment });
}

module.exports = { create };
