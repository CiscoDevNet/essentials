const { enrich } = require("./enrich");

function fakeDirectory(people) {
  return {
    calls: 0,
    async getPerson(email) {
      this.calls += 1;
      return people[email];
    },
  };
}

async function run(middleware, message) {
  const next = jest.fn();
  await middleware({}, message, next);
  expect(next).toHaveBeenCalledTimes(1);
  return message;
}

test("adds directory fields to the person and calls the directory once", async () => {
  const directory = fakeDirectory({
    "ada@example.com": { role: "engineer", region: "emea", level: "standard" },
  });
  const cache = new Map([["p1", { emails: ["ada@example.com"] }]]);
  const middleware = enrich(directory, cache);

  const first = await run(middleware, { personId: "p1" });
  expect(first._person).toMatchObject({
    _primaryEmail: "ada@example.com",
    _role: "engineer",
    _region: "emea",
    _serviceLevel: "standard",
  });

  await run(middleware, { personId: "p1" });
  expect(directory.calls).toBe(1);
});

test("records null for a person the directory lacks, and doesn't ask again", async () => {
  const directory = fakeDirectory({});
  const cache = new Map([["p2", { emails: ["grace@example.com"] }]]);
  const middleware = enrich(directory, cache);

  const { _person } = await run(middleware, { personId: "p2" });
  expect(_person).toMatchObject({ _role: null, _region: null, _serviceLevel: null });

  await run(middleware, { personId: "p2" });
  expect(directory.calls).toBe(1);
});

test("uses actorId for card submits and skips people with no email", async () => {
  const directory = fakeDirectory({});
  const middleware = enrich(directory, new Map());

  const { _person } = await run(middleware, { actorId: "p3" });
  expect(_person).toEqual({});
  expect(directory.calls).toBe(0);
});
