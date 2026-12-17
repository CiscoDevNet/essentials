const { createStatusService } = require("../../../services/status");
const { parseMinutes, formatMinutes } = require("./parse");

describe("parseMinutes", () => {
  test.each([
    ["away 30", 30],
    ["snooze for 5 minutes", 5],
    ["away", 15],
    ["away 0", 15],
  ])("reads %p as %d", (text, minutes) => {
    expect(parseMinutes(text)).toBe(minutes);
  });
});

test("formatMinutes uses the singular for one", () => {
  expect(formatMinutes(1)).toBe("1 minute");
  expect(formatMinutes(2)).toBe("2 minutes");
});

describe("status service", () => {
  const start = Date.UTC(2026, 0, 1, 12, 0, 0);

  test("clamps to its limit and reports both numbers", async () => {
    const service = createStatusService({ maxMinutes: 60, now: () => start });
    await expect(service.setAway("p1", 90)).resolves.toMatchObject({
      minutesRequested: 90,
      minutesSet: 60,
    });
  });

  test("reports away until the time passes", async () => {
    let now = start;
    const service = createStatusService({ maxMinutes: 60, now: () => now });
    await service.setAway("p1", 30);

    expect(await service.getAwayUntil("p1")).toEqual(new Date(start + 30 * 60_000));
    now = start + 31 * 60_000;
    expect(await service.getAwayUntil("p1")).toBeNull();
  });
});
