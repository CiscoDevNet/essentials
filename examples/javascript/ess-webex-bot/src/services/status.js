/**
 * A mock availability API. Like many real ones, it clamps the requested time to
 * its own limit and reports both numbers, so the caller can tell the user.
 */
function createStatusService({ maxMinutes = 60, now = () => Date.now() } = {}) {
  const awayUntil = new Map();

  return {
    async setAway(personId, minutesRequested) {
      const minutesSet = Math.min(minutesRequested, maxMinutes);
      const until = new Date(now() + minutesSet * 60_000);
      awayUntil.set(personId, until);
      return { minutesRequested, minutesSet, until };
    },
    async getAwayUntil(personId) {
      const until = awayUntil.get(personId);
      return until && until.getTime() > now() ? until : null;
    },
  };
}

module.exports = { createStatusService };
