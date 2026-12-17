const { Command } = require("@cisco/bot-commands");

const cards = require("../../cards");
const { canRequest, primaryEmail } = require("./authorization");
const { areaCard, topicCard, summaryMarkdown } = require("./cards");
const { handOff, spaceLink } = require("./handoff");
const { nextStep, findArea, validateSubmission } = require("./steps");

const phrases = ["request", "open request", "open a request"];
const CARD_FALLBACK = "Open this message in the Webex app to fill in the request.";

class Request extends Command {
  constructor({ config, services, logger }) {
    super({ intent: "request", phrases });
    this.policy = config.request;
    this.requests = services.requests;
    this.logger = logger;
    this.handleText = (bot, message) => this.start(bot, message, "");
    this.handleAttachment = this.route.bind(this);
  }

  isAllowed(message) {
    return canRequest(message._person, this.policy);
  }

  async start(bot, message, question) {
    if (!this.isAllowed(message)) {
      await bot.reply(message, "Requests aren't open to you here.");
      return;
    }
    await bot.reply(message, cards.reply(areaCard(question), CARD_FALLBACK));
  }

  async route(bot, message) {
    const inputs = message.value ?? {};
    const step = nextStep(inputs);
    if (!step) return;

    // Anyone in the space can submit a card, so authorization runs on every step.
    if (!this.isAllowed(message)) {
      await bot.reply(message, "Requests aren't open to you here.");
      return;
    }

    if (step === "start") {
      await this.start(bot, message, inputs.question);
    } else if (step === "chooseTopic") {
      if (!findArea(inputs.area)) {
        await bot.reply(message, "Pick an area from the list.");
        return;
      }
      await bot.reply(message, cards.reply(topicCard(inputs), CARD_FALLBACK));
    } else {
      await this.submit(bot, message, inputs);
    }
  }

  async submit(bot, message, inputs) {
    const result = validateSubmission(inputs);
    if (!result.ok) {
      await bot.reply(message, result.error);
      return;
    }

    const request = await this.requests.create({
      ...result.value,
      requesterId: message.personId,
      requesterEmail: primaryEmail(message._person),
    });
    await bot.reply(message, `Creating a space for request ${request.number}...`);

    try {
      const room = await handOff(bot.api, request, {
        requesterId: message.personId,
        helperEmails: this.policy.helperEmails,
        save: (roomId) => this.requests.update(request.number, { spaceId: roomId }),
        summary: summaryMarkdown(request),
      });
      await bot.reply(message, {
        text: `Your request has its own space: ${room.title}`,
        markdown: `Your request has its own space: [${room.title}](${spaceLink(room.id)})`,
      });
    } catch (error) {
      this.logger.error(`Handoff failed for request ${request.number}.`, error);
      await bot.reply(message, `I saved request ${request.number}, but couldn't set up its space.`);
    }
  }
}

module.exports = { create: (deps) => new Request(deps), Request };
