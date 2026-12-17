const { Command } = require("@cisco/bot-commands");

const cards = require("../../cards");
const {
  FORM,
  SELECTED,
  buildListQuery,
  parseCount,
  parseSelection,
  choiceTitle,
} = require("./messages");

const phrases = ["capture", "cap"];
const MAX_SELECTED = 25;

class Capture extends Command {
  constructor() {
    super({ intent: "capture", phrases });
    this.handleText = this.offer.bind(this);
    this.handleAttachment = this.collect.bind(this);
  }

  async offer(bot, message) {
    // The webhook payload is thin; the full message has parentId and roomType.
    const details = await bot.api.messages.get(message.id);
    const query = buildListQuery(details, parseCount(message.text));
    const { items = [] } = await bot.api.messages.list(query);
    const related = items.filter((item) => item.id !== details.id);

    // A parentId query returns the replies, not the thread's first message.
    if (details.parentId) related.push(await bot.api.messages.get(details.parentId));

    if (!related.length) {
      const note = details.roomType === "group"
        ? " In a group space I can only see messages that mention me."
        : "";
      await bot.reply(message, `I couldn't find any earlier messages.${note}`);
      return;
    }

    const content = cards.card(
      [
        cards.text("Which messages matter?", { weight: "bolder" }),
        {
          type: "Input.ChoiceSet",
          id: SELECTED,
          isMultiSelect: true,
          style: "expanded",
          choices: related.map((item) => ({ title: choiceTitle(item), value: item.id })),
        },
      ],
      // Only IDs travel in the submit data; the text is fetched again on submit.
      [cards.submit("Capture", { form: FORM })],
    );
    await bot.reply(message, cards.reply(content));
  }

  async collect(bot, message) {
    const inputs = message.value;
    if (inputs?.form !== FORM) return;

    const ids = parseSelection(inputs[SELECTED]).slice(0, MAX_SELECTED);
    if (!ids.length) {
      await bot.reply(message, "No messages selected.");
      return;
    }

    const captured = await Promise.all(ids.map((id) => bot.api.messages.get(id)));
    const quoted = captured
      .map(({ personEmail, text = "" }) => `> **${personEmail}**: ${text.replace(/\n/g, " ")}`)
      .join("\n");
    await bot.reply(message, {
      text: `Captured ${captured.length} message(s).`,
      markdown: `Captured ${captured.length} message(s):\n\n${quoted}`,
    });
  }
}

module.exports = { create: () => new Capture(), Capture };
