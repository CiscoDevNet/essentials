const { nextStep, validateSubmission } = require("./steps");

describe("nextStep", () => {
  test.each([
    [{ form: "request", step: 0 }, "start"],
    [{ form: "request", step: 1 }, "chooseTopic"],
    [{ form: "request", step: 2 }, "submit"],
    [{ form: "request", step: "2" }, "submit"],
  ])("routes %p to %s", (inputs, step) => {
    expect(nextStep(inputs)).toBe(step);
  });

  test.each([
    [undefined],
    [{}],
    [{ form: "capture", step: 1 }],
    [{ form: "request", step: 3 }],
    [{ form: "request" }],
  ])("ignores %p", (inputs) => {
    expect(nextStep(inputs)).toBeNull();
  });
});

describe("validateSubmission", () => {
  const valid = { area: "network", topic: "VPN", subject: "VPN drops", description: "Every hour." };

  test("accepts a topic that belongs to the area", () => {
    expect(validateSubmission(valid)).toEqual({
      ok: true,
      value: {
        area: "network",
        areaTitle: "Network",
        topic: "VPN",
        subject: "VPN drops",
        description: "Every hour.",
      },
    });
  });

  test("rejects an area that isn't offered", () => {
    expect(validateSubmission({ ...valid, area: "payroll" }).ok).toBe(false);
  });

  test("rejects a topic from another area", () => {
    const result = validateSubmission({ ...valid, topic: "Quota" });
    expect(result).toEqual({ ok: false, error: "Pick a topic under Network." });
  });

  test("rejects a description over the limit", () => {
    expect(validateSubmission({ ...valid, description: "x".repeat(501) }).ok).toBe(false);
  });

  test("falls back to area and topic when the subject is blank", () => {
    const { value } = validateSubmission({ ...valid, subject: "  " });
    expect(value.subject).toBe("Network: VPN");
  });
});
