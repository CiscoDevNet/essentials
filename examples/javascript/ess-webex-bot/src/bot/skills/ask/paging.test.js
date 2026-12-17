const { chunk, answersCard, isMoreRequest } = require("./paging");

const answer = (n) => ({
  title: `Answer ${n}`,
  url: `https://docs.example.com/${n}`,
  snippet: `Snippet ${n}`,
  score: n,
});

function submitActions(card) {
  return card.actions.filter((action) => action.type === "Action.Submit");
}

describe("chunk", () => {
  test("splits into pages of the given size, the last one shorter", () => {
    expect(chunk([1, 2, 3, 4, 5, 6, 7], 3)).toEqual([[1, 2, 3], [4, 5, 6], [7]]);
  });

  test("returns no pages for no items", () => {
    expect(chunk([], 3)).toEqual([]);
  });

  test.each([0, -1, 1.5, NaN])("rejects page size %p", (size) => {
    expect(() => chunk([1], size)).toThrow(RangeError);
  });
});

describe("answersCard", () => {
  test("shows one page and carries the rest in the More button", () => {
    const card = answersCard("vpn?", [1, 2, 3, 4, 5, 6, 7].map(answer));

    const shown = card.body.filter((item) => item.type === "Container");
    expect(shown).toHaveLength(3);

    const [more] = submitActions(card);
    expect(more.data).toMatchObject({ form: "ask", request: "more", question: "vpn?" });
    expect(more.data.answers.map(({ title }) => title)).toEqual([
      "Answer 4", "Answer 5", "Answer 6", "Answer 7",
    ]);
  });

  test("keeps only the fields the card renders in submit data", () => {
    const card = answersCard("q?", [1, 2, 3, 4].map(answer));
    const [more] = submitActions(card);
    expect(Object.keys(more.data.answers[0]).sort()).toEqual(["snippet", "title", "url"]);
  });

  test("offers a request on the last page when asked to", () => {
    const card = answersCard("q?", [answer(1)], { offerRequest: true });
    const [action] = submitActions(card);
    expect(action.data).toEqual({ form: "request", step: 0, question: "q?" });
  });

  test("has no actions on the last page by default", () => {
    expect(answersCard("q?", [answer(1)]).actions).toEqual([]);
  });
});

describe("isMoreRequest", () => {
  test("accepts this form's More submit", () => {
    expect(isMoreRequest({ form: "ask", request: "more", answers: [] })).toBe(true);
  });

  test.each([
    [undefined],
    [{ form: "request", request: "more", answers: [] }],
    [{ form: "ask", request: "more", answers: "not a list" }],
  ])("ignores %p", (inputs) => {
    expect(isMoreRequest(inputs)).toBe(false);
  });
});
