const { people } = require("@cisco/bot-middleware");
const { enrich } = require("./enrich");

/**
 * Runs on every incoming message and card submit. Both middlewares share one
 * cache, so each person is fetched once per process.
 */
function configure(controller, { directory }) {
  const collection = new Map();
  const webexProfile = new people.Standard({ collection });
  controller.middleware.ingest.use(webexProfile.get);
  controller.middleware.ingest.use(enrich(directory, collection));
  return controller;
}

module.exports = { configure };
