const BotFactory = require("@cisco/bot-factory");
const { WebexAdapter } = require("botbuilder-adapter-webex");

const middleware = require("./middleware");
const { loadSkills } = require("./load-skills");
const { createServices } = require("../services");

async function start(config, logger) {
  const { accessToken, publicUrl, secret } = config.bot;
  const adapter = new WebexAdapter({
    access_token: accessToken,
    public_address: publicUrl,
    secret,
  });

  // Creates the controller and registers the attachmentActions webhook for card submits.
  const controller = BotFactory.create(adapter);
  if (!controller._isAdaptiveCardsConfigured) {
    logger.warn("Card submissions disabled: the attachmentActions webhook was not registered.");
  }

  const services = createServices(config);
  middleware.configure(controller, services);

  controller.ready(() => {
    loadSkills(controller, { config, logger, services });
    logger.info(`${config.bot.name} ${config.bot.version} ready.`);
  });

  controller.webserver.get("/", (_req, res) => {
    res.send(`${config.bot.name} ${config.bot.version} is running.`);
  });

  return controller;
}

module.exports = { start };
