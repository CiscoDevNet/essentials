const { card, text, submit } = require("../../cards");
const { AREAS } = require("./areas");
const { FORM, findArea } = require("./steps");

function choiceSet(id, choices, value) {
  return { type: "Input.ChoiceSet", id, style: "compact", value, choices };
}

function areaCard(question = "") {
  return card(
    [
      text("Open a request", { weight: "bolder", size: "medium" }),
      text("Area"),
      choiceSet("area", AREAS.map(({ id, title }) => ({ title, value: id })), AREAS[0].id),
    ],
    [submit("Next", { form: FORM, step: 1, subject: question })],
  );
}

/** The topics depend on the area chosen in the first card. */
function topicCard(inputs) {
  const area = findArea(inputs.area);
  return card(
    [
      text(area.title, { weight: "bolder", size: "medium" }),
      text("Topic"),
      choiceSet("topic", area.topics.map((topic) => ({ title: topic, value: topic })), area.topics[0]),
      text("Subject"),
      { type: "Input.Text", id: "subject", value: inputs.subject ?? "", maxLength: 120 },
      text("Description"),
      { type: "Input.Text", id: "description", isMultiline: true, maxLength: 500,
        placeholder: "What do you need?" },
    ],
    [submit("Submit", { form: FORM, step: 2, area: area.id })],
  );
}

function summaryMarkdown(request) {
  return [
    `**Request ${request.number}: ${request.subject}**`,
    `- Area: ${request.areaTitle}`,
    `- Topic: ${request.topic}`,
    `- Requested by: ${request.requesterEmail}`,
    "",
    request.description || "_No description._",
  ].join("\n");
}

module.exports = { areaCard, topicCard, summaryMarkdown };
