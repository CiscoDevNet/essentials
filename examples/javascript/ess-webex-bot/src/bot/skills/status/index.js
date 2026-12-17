const { Command } = require("@cisco/bot-commands");

const { parseMinutes, formatMinutes } = require("./parse");

const phrases = ["away", "snooze", "status"];

class Status extends Command {
  constructor({ services, logger }) {
    super({ intent: "status", phrases });
    this.service = services.status;
    this.logger = logger;
    this.handleText = this.handle.bind(this);
  }

  async handle(bot, message) {
    try {
      if (/^status\b/i.test(message.text)) {
        await this.report(bot, message);
      } else {
        await this.setAway(bot, message);
      }
    } catch (error) {
      this.logger.error("Status service call failed.", error);
      await bot.reply(message, "I couldn't reach the status service.");
    }
  }

  async report(bot, message) {
    const until = await this.service.getAwayUntil(message.personId);
    await bot.reply(message, until ? `You're away until ${until.toISOString()}.` : "You're available.");
  }

  async setAway(bot, message) {
    const { minutesRequested, minutesSet } = await this.service.setAway(
      message.personId,
      parseMinutes(message.text),
    );
    // Say so when the service shortened the time asked for.
    const reply = minutesSet < minutesRequested
      ? `The limit is ${formatMinutes(minutesSet)}, so you're away for ${formatMinutes(minutesSet)}.`
      : `You're away for ${formatMinutes(minutesSet)}.`;
    await bot.reply(message, reply);
  }
}

module.exports = { create: (deps) => new Status(deps), Status };
