const SAMPLE_ARTICLES = [
  {
    title: "Reset your password",
    url: "https://docs.example.com/accounts/reset-password",
    snippet: "Use the sign-in page's Forgot password link; the reset email expires in an hour.",
  },
  {
    title: "Request access to a shared drive",
    url: "https://docs.example.com/storage/request-access",
    snippet: "Ask the drive owner, or open a request and choose Storage.",
  },
  {
    title: "Set up the VPN client",
    url: "https://docs.example.com/network/vpn",
    snippet: "Install the client, then sign in with your work account.",
  },
  {
    title: "VPN disconnects every few minutes",
    url: "https://docs.example.com/network/vpn-drops",
    snippet: "Switch to the TCP profile and turn off battery saver for the client.",
  },
  {
    title: "Book a meeting room",
    url: "https://docs.example.com/office/rooms",
    snippet: "Add the room as a guest on the calendar invite.",
  },
  {
    title: "Share your screen in a meeting",
    url: "https://docs.example.com/meetings/share-screen",
    snippet: "Select Share, then pick a window rather than the whole screen.",
  },
  {
    title: "Recover a deleted file",
    url: "https://docs.example.com/storage/recover",
    snippet: "Deleted files stay in the bin for 30 days.",
  },
];

const STOP_WORDS = new Set(["a", "an", "the", "to", "do", "i", "my", "how", "can", "is", "in", "of", "and", "what"]);

function terms(text) {
  return String(text)
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter((term) => term && !STOP_WORDS.has(term));
}

/**
 * Ranks articles by how many query terms appear in the title or snippet.
 */
function createSearch(articles = SAMPLE_ARTICLES) {
  const indexed = articles.map((article) => ({
    article,
    terms: new Set(terms(`${article.title} ${article.snippet}`)),
  }));

  return {
    async search(query, limit = 9) {
      const wanted = terms(query);
      return indexed
        .map(({ article, terms: have }) => ({
          article,
          score: wanted.filter((term) => have.has(term)).length,
        }))
        .filter(({ score }) => score > 0)
        .sort((a, b) => b.score - a.score)
        .slice(0, limit)
        .map(({ article }) => article);
    },
  };
}

module.exports = { createSearch };
