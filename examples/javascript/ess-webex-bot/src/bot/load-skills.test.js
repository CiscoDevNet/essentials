const { loadSkills } = require("./load-skills");

function fakeCommand(name, attached) {
  const command = { name };
  Object.defineProperty(command, "controller", {
    set(controller) {
      attached.push([name, controller]);
    },
  });
  return command;
}

function setup({ flags, broken = [] }) {
  const attached = [];
  const help = { loaded: null };
  const load = (name) => ({
    create: (_deps, loaded) => {
      if (broken.includes(name)) throw new Error(`${name} is broken`);
      if (name === "help") help.loaded = loaded;
      return fakeCommand(name, attached);
    },
  });
  const logger = { info: jest.fn(), error: jest.fn() };
  const skills = [
    { name: "status", flag: "SKILL_STATUS_IS_ON", explanation: "status" },
    { name: "request", flag: "SKILL_REQUEST_IS_ON", explanation: "request" },
    { name: "ask", flag: "SKILL_ASK_IS_ON", explanation: "ask" },
  ];
  const deps = { config: { flags }, logger };
  const controller = {};
  const names = loadSkills(controller, deps, { skills, load });
  return { names, attached, help, logger, controller };
}

test("loads enabled skills in order and help last", () => {
  const { names, attached, controller } = setup({
    flags: { SKILL_STATUS_IS_ON: "true", SKILL_REQUEST_IS_ON: "1", SKILL_ASK_IS_ON: "on" },
  });
  expect(names).toEqual(["status", "request", "ask", "help"]);
  expect(attached.map(([name]) => name)).toEqual(names);
  expect(attached.every(([, c]) => c === controller)).toBe(true);
});

test("skips skills whose flag is off, including the string 'false'", () => {
  const { names, logger } = setup({
    flags: { SKILL_STATUS_IS_ON: "false", SKILL_ASK_IS_ON: "yes" },
  });
  expect(names).toEqual(["ask", "help"]);
  expect(logger.info).toHaveBeenCalledWith("status skill disabled");
  expect(logger.info).toHaveBeenCalledWith("request skill disabled");
});

test("keeps loading after one skill fails, and leaves it out of help", () => {
  const { names, help, logger } = setup({
    flags: { SKILL_STATUS_IS_ON: "true", SKILL_REQUEST_IS_ON: "true", SKILL_ASK_IS_ON: "true" },
    broken: ["request"],
  });
  expect(names).toEqual(["status", "ask", "help"]);
  expect(help.loaded.map(({ name }) => name)).toEqual(["status", "ask"]);
  expect(logger.error).toHaveBeenCalledWith("request skill failed to load", expect.any(Error));
});
