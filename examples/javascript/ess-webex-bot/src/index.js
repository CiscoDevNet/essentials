require("dotenv").config();

const { loadConfig, requireBotSettings } = require("./config");
const logger = require("./logger");
const bot = require("./bot");

const config = loadConfig();

try {
  requireBotSettings(config);
} catch (error) {
  logger.error(error.message);
  process.exit(2);
}

bot.start(config, logger).catch((error) => {
  logger.error("Bot failed to start.", error);
  process.exit(1);
});
