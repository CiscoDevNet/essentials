/**
 * Directory fields, and the person properties they become. The "already
 * enriched" check reads this same map, so the two can't drift apart.
 */
const ENRICHED = { role: "_role", region: "_region", level: "_serviceLevel" };

function primaryEmail(person) {
  return person._primaryEmail || person.emails?.[0];
}

function isEnriched(person) {
  return Object.values(ENRICHED).every((key) => key in person);
}

/**
 * Ingest middleware that adds directory fields to `message._person`.
 * Stores null for a field the directory lacks, so a miss is not looked up again.
 * @param {{ getPerson(email: string): Promise<object|undefined> }} directory
 * @param {Map<string, object>} cache - shared with the other people middleware
 */
function enrich(directory, cache = new Map()) {
  return async (bot, message, next) => {
    const personId = message.personId || message.actorId;
    const person = cache.get(personId) ?? {};
    const email = primaryEmail(person);

    if (email && !isEnriched(person)) {
      person._primaryEmail = email;
      const found = (await directory.getPerson(email)) ?? {};
      for (const [field, key] of Object.entries(ENRICHED)) {
        person[key] = found[field] ?? null;
      }
    }

    cache.set(personId, person);
    message._person = person;
    next();
  };
}

module.exports = { ENRICHED, enrich, isEnriched };
