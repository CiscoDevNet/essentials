const { Help } = require("@cisco/bot-commands");

/**
 * @param {object} _deps
 * @param {{ usage: string, explanation: string }[]} loaded - skills that loaded
 */
function create(_deps, loaded = []) {
  const help = new Help();
  for (const { usage, explanation } of loaded) {
    help.addCommand(usage, explanation);
  }
  return help;
}

module.exports = { create };
