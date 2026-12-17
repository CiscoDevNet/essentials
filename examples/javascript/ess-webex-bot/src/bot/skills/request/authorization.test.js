const { parseList } = require("../../../config");
const { canRequest, emailDomain } = require("./authorization");

const ada = { emails: ["Ada@Example.com"] };
const policy = (people, domains) => ({
  allowedPeople: parseList(people),
  allowedDomains: parseList(domains),
});

describe("parseList", () => {
  test.each([
    ["*", "*"],
    ["ada@example.com, *", "*"],
    ["Ada@Example.com, grace@example.com", ["ada@example.com", "grace@example.com"]],
    ["", []],
    [undefined, []],
    [" , ", []],
  ])("parses %p", (value, expected) => {
    expect(parseList(value)).toEqual(expected);
  });
});

describe("emailDomain", () => {
  test("lowercases the part after the last @", () => {
    expect(emailDomain("Ada@Mail.Example.com")).toBe("mail.example.com");
  });

  test("is empty without an @", () => {
    expect(emailDomain("ada")).toBe("");
  });
});

describe("canRequest", () => {
  test("allows a listed person on a listed domain", () => {
    expect(canRequest(ada, policy("ada@example.com", "example.com"))).toBe(true);
  });

  test("allows everyone on a listed domain with *", () => {
    expect(canRequest(ada, policy("*", "example.com"))).toBe(true);
  });

  test("denies a domain that is not listed", () => {
    expect(canRequest(ada, policy("*", "example.net"))).toBe(false);
  });

  test("compares domains exactly, not by suffix", () => {
    const lookalike = { emails: ["eve@notcorp.test"] };
    expect(canRequest(lookalike, policy("*", "corp.test"))).toBe(false);
  });

  test("denies a person who is not listed", () => {
    expect(canRequest(ada, policy("grace@example.com", "*"))).toBe(false);
  });

  test("fails closed when a list is unset", () => {
    expect(canRequest(ada, policy(undefined, "*"))).toBe(false);
    expect(canRequest(ada, policy("*", ""))).toBe(false);
  });

  test("denies a person with no email", () => {
    expect(canRequest({}, policy("*", "*"))).toBe(false);
    expect(canRequest(undefined, policy("*", "*"))).toBe(false);
  });

  test("prefers the email the enrichment middleware recorded", () => {
    const person = { _primaryEmail: "grace@example.com", emails: ["other@example.net"] };
    expect(canRequest(person, policy("grace@example.com", "example.com"))).toBe(true);
  });
});
