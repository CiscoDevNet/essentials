function spaceTitle(request) {
  return `${request.subject} - Request ${request.number}`;
}

/** Space titles aren't unique, so link to the space by ID. */
function spaceLink(roomId) {
  return `webexteams://im?space=${encodeURIComponent(roomId)}`;
}

async function addMember(api, membership) {
  try {
    await api.memberships.create(membership);
  } catch (error) {
    // 409: already a member.
    if (error.statusCode !== 409) throw error;
  }
}

/**
 * Creates a space for the request, records it, adds the people, and posts the
 * summary there. The space ID is saved before anything else can fail, so a
 * half-finished handoff still leaves a space someone can find.
 * @param {object} api - the Webex SDK, `bot.api` in Botkit
 * @param {object} request
 * @param {{ requesterId: string, helperEmails?: string[], save: (roomId: string) => Promise<void>, summary: string }} options
 */
async function handOff(api, request, { requesterId, helperEmails = [], save, summary }) {
  const room = await api.rooms.create({ title: spaceTitle(request) });
  await save(room.id);

  await addMember(api, { roomId: room.id, personId: requesterId });
  for (const personEmail of helperEmails) {
    await addMember(api, { roomId: room.id, personEmail });
  }

  // An explicit roomId, rather than switching the conversation's room and back.
  await api.messages.create({ roomId: room.id, markdown: summary });
  return room;
}

module.exports = { spaceTitle, spaceLink, handOff };
