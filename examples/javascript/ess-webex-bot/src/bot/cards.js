const { CardMessage } = require("@cisco/cards");

const CARD_FALLBACK = "Open this message in the Webex app to see the card.";

function card(body, actions = []) {
  return { type: "AdaptiveCard", version: "1.2", body, actions };
}

function text(value, options = {}) {
  return { type: "TextBlock", text: value, wrap: true, ...options };
}

function submit(title, data) {
  return { type: "Action.Submit", title, data };
}

/**
 * Wraps a card for `bot.reply`. Clients that can't render cards show the text.
 */
function reply(content, fallback = CARD_FALLBACK) {
  return new CardMessage(content, fallback);
}

module.exports = { card, text, submit, reply };
