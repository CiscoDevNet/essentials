function emailDomain(email) {
  const at = String(email ?? "").lastIndexOf("@");
  return at === -1 ? "" : email.slice(at + 1).toLowerCase();
}

function primaryEmail(person) {
  return String(person?._primaryEmail || person?.emails?.[0] || "").toLowerCase();
}

/**
 * Two layers, both required: the person is on the people allowlist, and their
 * email domain is on the domain allowlist. Each list is "*" or an array; an
 * empty array allows nobody, so a missing setting fails closed.
 * @param {object} person - `message._person` from the people middleware
 * @param {{ allowedPeople: "*"|string[], allowedDomains: "*"|string[] }} policy
 */
function canRequest(person, { allowedPeople, allowedDomains }) {
  const email = primaryEmail(person);
  if (!email) return false;
  const personAllowed = allowedPeople === "*" || allowedPeople.includes(email);
  const domainAllowed = allowedDomains === "*" || allowedDomains.includes(emailDomain(email));
  return personAllowed && domainAllowed;
}

module.exports = { emailDomain, primaryEmail, canRequest };
