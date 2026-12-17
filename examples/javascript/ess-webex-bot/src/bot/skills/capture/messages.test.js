const { buildListQuery, parseCount, parseSelection, choiceTitle } = require("./messages");

describe("buildListQuery", () => {
  test("lists earlier messages in a 1:1 space", () => {
    const message = { id: "m1", roomId: "r1", roomType: "direct" };
    expect(buildListQuery(message, 25)).toEqual({ roomId: "r1", max: 25, beforeMessage: "m1" });
  });

  test("adds mentionedPeople=me in a group space and caps max at 100", () => {
    const message = { id: "m1", roomId: "r1", roomType: "group" };
    expect(buildListQuery(message, 250)).toEqual({
      roomId: "r1",
      max: 100,
      mentionedPeople: "me",
      beforeMessage: "m1",
    });
  });

  test("lists the thread's replies for a message in a thread", () => {
    const message = { id: "m2", roomId: "r1", roomType: "group", parentId: "m0" };
    const query = buildListQuery(message, 10);
    expect(query).toMatchObject({ parentId: "m0", mentionedPeople: "me" });
    expect(query).not.toHaveProperty("beforeMessage");
  });
});

describe("parseCount", () => {
  test.each([
    ["capture 10", 10],
    ["capture", 25],
    ["capture 0", 25],
    ["capture 500", 100],
  ])("reads %p as %d", (text, count) => {
    expect(parseCount(text)).toBe(count);
  });
});

describe("parseSelection", () => {
  test("splits the comma-joined values of a multi-select", () => {
    expect(parseSelection("a, b,,c")).toEqual(["a", "b", "c"]);
  });

  test.each([undefined, ""])("returns nothing for %p", (value) => {
    expect(parseSelection(value)).toEqual([]);
  });
});

describe("choiceTitle", () => {
  test("flattens whitespace", () => {
    expect(choiceTitle({ personEmail: "ada@example.com", text: "one\n two" })).toBe(
      "ada@example.com: one two",
    );
  });

  test("truncates long lines", () => {
    const title = choiceTitle({ personEmail: "ada@example.com", text: "x".repeat(200) }, 40);
    expect(title).toHaveLength(40);
    expect(title.endsWith("…")).toBe(true);
  });

  test("handles a message with no text, such as a file", () => {
    expect(choiceTitle({ personEmail: "ada@example.com" })).toBe("ada@example.com: ");
  });
});
