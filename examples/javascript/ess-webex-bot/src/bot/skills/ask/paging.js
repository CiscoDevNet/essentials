const { card, text, submit } = require("../../cards");

const FORM = "ask";
const MORE = "more";
const PER_PAGE = 3;

function chunk(items, size) {
  if (!Number.isInteger(size) || size < 1) throw new RangeError("size must be a positive integer");
  const pages = [];
  for (let i = 0; i < items.length; i += size) pages.push(items.slice(i, i + size));
  return pages;
}

/**
 * Keeps only what the card renders: submit data rides inside the message, and
 * message attachments have a size limit.
 */
function trim({ title, url, snippet }) {
  return { title, url, snippet };
}

/**
 * Builds one page of answers. The answers not shown ride in the "More results"
 * button's submit data, so the bot keeps no state between pages.
 */
function answersCard(question, answers, { perPage = PER_PAGE, offerRequest = false } = {}) {
  const [page = [], ...rest] = chunk(answers.map(trim), perPage);
  const remaining = rest.flat();

  const actions = [];
  if (remaining.length) {
    actions.push(submit(`More results (${remaining.length})`, {
      form: FORM, request: MORE, question, answers: remaining,
    }));
  } else if (offerRequest) {
    actions.push(submit("Ask a person", { form: "request", step: 0, question }));
  }

  const body = [
    text(question, { weight: "bolder", size: "medium" }),
    ...page.map(({ title, url, snippet }) => ({
      type: "Container",
      separator: true,
      items: [text(`[${title}](${url})`), text(snippet, { isSubtle: true })],
    })),
  ];
  return card(body, actions);
}

function isMoreRequest(inputs) {
  return inputs?.form === FORM && inputs.request === MORE && Array.isArray(inputs.answers);
}

module.exports = { FORM, MORE, PER_PAGE, chunk, answersCard, isMoreRequest };
