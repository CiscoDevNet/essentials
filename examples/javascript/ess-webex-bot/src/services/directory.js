const SAMPLE_PEOPLE = {
  "ada@example.com": { role: "engineer", region: "emea", level: "standard" },
  "grace@example.com": { role: "manager", region: "americas", level: "priority" },
};

function createDirectory(people = SAMPLE_PEOPLE) {
  const byEmail = new Map(Object.entries(people).map(([email, p]) => [email.toLowerCase(), p]));
  return {
    async getPerson(email) {
      return byEmail.get(String(email).toLowerCase());
    },
  };
}

module.exports = { createDirectory };
