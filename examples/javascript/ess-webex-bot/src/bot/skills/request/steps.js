const { AREAS } = require("./areas");

const FORM = "request";
const STEPS = { 0: "start", 1: "chooseTopic", 2: "submit" };
const MAX_DESCRIPTION = 500;
const MAX_SUBJECT = 120;

/**
 * Every card submit in the bot arrives on the same event. Only this form's
 * submits, at a known step, map to a step name; everything else is ignored.
 * @returns {"start"|"chooseTopic"|"submit"|null}
 */
function nextStep(inputs) {
  if (inputs?.form !== FORM) return null;
  return STEPS[Number(inputs.step)] ?? null;
}

function findArea(areaId, areas = AREAS) {
  return areas.find(({ id }) => id === areaId) ?? null;
}

/**
 * Submit data comes back from the client, so it is checked against the allowed
 * choices instead of trusted.
 * @returns {{ ok: true, value: object } | { ok: false, error: string }}
 */
function validateSubmission(inputs, areas = AREAS) {
  const area = findArea(inputs.area, areas);
  if (!area) return { ok: false, error: "Pick an area from the list." };
  if (!area.topics.includes(inputs.topic)) {
    return { ok: false, error: `Pick a topic under ${area.title}.` };
  }

  const description = String(inputs.description ?? "").trim();
  if (description.length > MAX_DESCRIPTION) {
    return { ok: false, error: `Keep the description under ${MAX_DESCRIPTION} characters.` };
  }

  const subject = String(inputs.subject ?? "").trim().slice(0, MAX_SUBJECT)
    || `${area.title}: ${inputs.topic}`;
  return {
    ok: true,
    value: { area: area.id, areaTitle: area.title, topic: inputs.topic, subject, description },
  };
}

module.exports = { FORM, STEPS, nextStep, findArea, validateSubmission };
