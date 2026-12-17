const { handOff, spaceLink, spaceTitle } = require("./handoff");

function fakeApi({ failMembership } = {}) {
  const calls = [];
  return {
    calls,
    rooms: {
      async create(body) {
        calls.push(["rooms.create", body]);
        return { id: "room-1", ...body };
      },
    },
    memberships: {
      async create(body) {
        calls.push(["memberships.create", body]);
        const error = failMembership?.(body);
        if (error) throw error;
      },
    },
    messages: {
      async create(body) {
        calls.push(["messages.create", body]);
      },
    },
  };
}

const request = { number: "000042", subject: "VPN drops" };
const httpError = (statusCode) => Object.assign(new Error(`HTTP ${statusCode}`), { statusCode });

test("saves the space before adding people, then posts the summary there", async () => {
  const api = fakeApi();
  const save = jest.fn(async () => {
    api.calls.push(["save"]);
  });

  const room = await handOff(api, request, {
    requesterId: "person-1",
    helperEmails: ["helper@example.com"],
    save,
    summary: "**Request 000042**",
  });

  expect(room.title).toBe("VPN drops - Request 000042");
  expect(save).toHaveBeenCalledWith("room-1");
  expect(api.calls.map(([name]) => name)).toEqual([
    "rooms.create",
    "save",
    "memberships.create",
    "memberships.create",
    "messages.create",
  ]);
  expect(api.calls[4][1]).toEqual({ roomId: "room-1", markdown: "**Request 000042**" });
});

test("treats an existing membership (409) as success", async () => {
  const api = fakeApi({ failMembership: () => httpError(409) });
  await expect(
    handOff(api, request, { requesterId: "person-1", save: async () => {}, summary: "" }),
  ).resolves.toMatchObject({ id: "room-1" });
});

test("stops on any other membership error, with the space already saved", async () => {
  const api = fakeApi({ failMembership: () => httpError(403) });
  const save = jest.fn(async () => {});
  await expect(
    handOff(api, request, { requesterId: "person-1", save, summary: "" }),
  ).rejects.toThrow("HTTP 403");
  expect(save).toHaveBeenCalledWith("room-1");
});

test("links to the space by ID", () => {
  expect(spaceLink("abc=")).toBe("webexteams://im?space=abc%3D");
  expect(spaceTitle(request)).toBe("VPN drops - Request 000042");
});
