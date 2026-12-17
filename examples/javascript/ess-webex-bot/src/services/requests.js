function createRequestStore() {
  const requests = new Map();
  let lastNumber = 0;

  return {
    async create(fields) {
      lastNumber += 1;
      const request = { ...fields, number: String(lastNumber).padStart(6, "0") };
      requests.set(request.number, request);
      return request;
    },
    async update(number, fields) {
      const request = { ...requests.get(number), ...fields };
      requests.set(number, request);
      return request;
    },
    async get(number) {
      return requests.get(number);
    },
  };
}

module.exports = { createRequestStore };
