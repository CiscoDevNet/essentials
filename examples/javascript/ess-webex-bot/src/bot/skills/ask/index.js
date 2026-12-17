const { Command } = require("@cisco/bot-commands");

const { isOn } = require("../../../config");
const cards = require("../../cards");
const { answersCard, isMoreRequest } = require("./paging");

const MAX_ANSWERS = 9;
const phrases = ["ask", "question"];

class Ask extends Command {
  constructor({ config, services }) {
    super({ intent: "ask", phrases });
    this.search = services.search;
    this.offerRequest = isOn(config.flags.SKILL_REQUEST_IS_ON);
    // Anything ending in "?" is a question, keyword or not.
    this.getIntent = (message) =>
      /\?\s*$/.test(message.text ?? "") || Command.matchPhrase(message, this.phraseExpression);
    this.handleText = this.answer.bind(this);
    this.handleAttachment = this.more.bind(this);
  }

  async answer(bot, message) {
    const question = message.text.replace(this.phraseExpression, "").trim();
    const answers = await this.search.search(question, MAX_ANSWERS);

    if (!answers.length) {
      await bot.reply(message, "I couldn't find an answer.");
      if (this.offerRequest) {
        const content = cards.card(
          [cards.text("Want a person to look at it?")],
          [cards.submit("Ask a person", { form: "request", step: 0, question })],
        );
        await bot.reply(message, cards.reply(content, 'Type "request" to ask a person.'));
      }
      return;
    }

    const content = answersCard(question, answers, { offerRequest: this.offerRequest });
    await bot.reply(message, cards.reply(content, question));
  }

  async more(bot, message) {
    const inputs = message.value;
    if (!isMoreRequest(inputs)) return;
    const answers = inputs.answers.slice(0, MAX_ANSWERS);
    const content = answersCard(inputs.question, answers, { offerRequest: this.offerRequest });
    await bot.reply(message, cards.reply(content, inputs.question));
  }
}

module.exports = { create: (deps) => new Ask(deps), Ask };
