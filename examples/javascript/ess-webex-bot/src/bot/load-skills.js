const { isOn } = require("../config");

/**
 * Skills in registration order. The first handler that matches a message wins,
 * so broad matchers (`ask` takes anything ending in "?") come after narrow ones,
 * and help comes last.
 */
const SKILLS = [
  { name: "diagnostic", flag: "SKILL_DIAGNOSTIC_IS_ON", usage: "diagnose", explanation: "I'll tell you which version is running" },
  { name: "status", flag: "SKILL_STATUS_IS_ON", usage: "away 30", explanation: "Mark yourself away for 30 minutes; status shows it" },
  { name: "capture", flag: "SKILL_CAPTURE_IS_ON", usage: "capture", explanation: "Pick messages from this conversation" },
  { name: "request", flag: "SKILL_REQUEST_IS_ON", usage: "request", explanation: "Open a request in its own space" },
  { name: "ask", flag: "SKILL_ASK_IS_ON", usage: "ask", explanation: "Or anything ending in ?, and I'll search for answers" },
];

const loadSkill = (name) => require(`./skills/${name}`);

/**
 * Loads each enabled skill in its own try, so one broken skill can't stop the others.
 * @returns {string[]} names of the skills that loaded, help included
 */
function loadSkills(controller, deps, { skills = SKILLS, load = loadSkill } = {}) {
  const { config, logger } = deps;
  const loaded = [];

  for (const { name, flag, usage = name, explanation } of skills) {
    if (!isOn(config.flags[flag])) {
      logger.info(`${name} skill disabled`);
      continue;
    }
    try {
      const command = load(name).create(deps);
      command.controller = controller;
      loaded.push({ name, usage, explanation });
      logger.info(`${name} skill enabled`);
    } catch (error) {
      logger.error(`${name} skill failed to load`, error);
    }
  }

  const help = load("help").create(deps, loaded);
  help.controller = controller;
  logger.info("help skill enabled");

  return [...loaded.map(({ name }) => name), "help"];
}

module.exports = { SKILLS, loadSkills };
