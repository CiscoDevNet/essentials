const { createDirectory } = require("./directory");
const { createRequestStore } = require("./requests");
const { createSearch } = require("./search");
const { createStatusService } = require("./status");

/**
 * In-memory stand-ins for the systems a real bot calls. Each has the same
 * async interface a real client would, so swapping one in touches only this file.
 */
function createServices(config) {
  return {
    directory: createDirectory(),
    requests: createRequestStore(),
    search: createSearch(),
    status: createStatusService({ maxMinutes: config.status.maxMinutes }),
  };
}

module.exports = { createServices };
