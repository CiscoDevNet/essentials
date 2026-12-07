export interface JargonPattern {
  term: string;
  regex: RegExp;
  message: string;
}

// Where a word can start or end: not between two letters, except at a
// camelCase hump (`aB`) or where an acronym meets a word (`ABc`). So `acme`
// matches in `acme_auth`, `AcmeClient`, `getAcme`, and `ACMEClient`, but not in
// `Acmeville`. Case is matched per letter rather than with the `i` flag, which
// would blur the humps.
const WORD_START = "(?:(?<![A-Za-z])|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))";
const WORD_END = "(?:(?![A-Za-z])|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))";

const anyCase = (text: string): string =>
  [...text]
    .map((char) => {
      const lower = char.toLowerCase();
      const upper = char.toUpperCase();
      return lower === upper ? escapeRegExp(char) : `[${lower}${upper}]`;
    })
    .join("");

// Words of a term are joined by any one separator or none, so `acme-internal`
// also matches `acme_internal`, `Acme Internal`, and `AcmeInternal`.
const TERM_SEPARATORS = /[\s_-]+/;
const ANY_SEPARATOR = "[-_\\s]?";

const identifierWord = (term: string): RegExp => {
  const words = term.split(TERM_SEPARATORS).filter(Boolean).map(anyCase);
  return new RegExp(`${WORD_START}${words.join(ANY_SEPARATOR)}${WORD_END}`);
};

const hostnameSuffix = (suffix: string): RegExp =>
  new RegExp(`[a-z0-9-]+\\.${suffix.replace(/\./g, "\\.")}`, "i");

// The wordlist lives in the repos, not here: each repo lists its company's
// terms in a file with this name at its root (or at an item's root).
export const DEFAULT_JARGON_FILE = "jargon.json";

// The jargon file is looked up by name at several locations, so the name may
// not contain a directory.
export function isJargonFileName(name: string): boolean {
  return name !== "" && name !== "." && name !== ".." && !/[\\/]/.test(name);
}

export interface JargonConfig {
  patterns: JargonPattern[];
}

// Exceptions to the wordlist. `paths` are repo-relative globs (`*`, `**`, `?`)
// whose contents are never flagged; `text` entries are literal strings that are
// blanked out of a line before matching, so an allowed hostname on the same
// line as a forbidden one still leaves the forbidden one flagged. `digests` are
// hex digests blanked out only where one stands as a whole hex token.
export interface JargonAllowList {
  paths: string[];
  text: string[];
  digests: string[];
}

// A parsed jargon file. Accepts a flat array of terms or
// `{ "terms": [...], "allow": { "paths": [...], "text": [...], "digests": [...] } }`.
export interface JargonOverrides {
  terms: string[];
  allow: JargonAllowList;
}

const toStrings = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === "string")
    : [];

// An allowed digest must look like one, so a word can never be allowed through
// `digests`: whole bytes in hex, at least as many as an MD5.
const MIN_DIGEST_BYTES = 16;
const DIGEST_ENTRY = new RegExp(`^(?:[0-9a-f]{2}){${MIN_DIGEST_BYTES},}$`, "i");

// Throws on an entry that is not a digest: a malformed wordlist must not
// quietly change what the scan lets through.
function toDigests(value: unknown): string[] {
  return toStrings(value).map((entry) => {
    if (!DIGEST_ENTRY.test(entry)) {
      throw new Error(
        `allow.digests entries must be hex digests of ${MIN_DIGEST_BYTES} or more bytes, two hex characters per byte; got '${entry}'.`,
      );
    }
    return entry.toLowerCase();
  });
}

export function parseJargonOverrides(parsed: unknown): JargonOverrides {
  if (Array.isArray(parsed)) {
    return { terms: toStrings(parsed), allow: { paths: [], text: [], digests: [] } };
  }
  if (!parsed || typeof parsed !== "object") {
    return { terms: [], allow: { paths: [], text: [], digests: [] } };
  }
  const { terms, allow } = parsed as { terms?: unknown; allow?: unknown };
  const allowObject = (allow && typeof allow === "object" ? allow : {}) as {
    paths?: unknown;
    text?: unknown;
    digests?: unknown;
  };
  return {
    terms: toStrings(terms),
    allow: {
      paths: toStrings(allowObject.paths),
      text: toStrings(allowObject.text),
      digests: toDigests(allowObject.digests),
    },
  };
}

const escapeRegExp = (value: string): string =>
  value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function globToRegExp(glob: string): RegExp {
  let source = "";
  for (let i = 0; i < glob.length; i += 1) {
    const char = glob[i] ?? "";
    if (char === "*" && glob[i + 1] === "*") {
      // `**/` matches zero or more whole directories; a trailing `**` matches
      // everything below.
      const hasSlash = glob[i + 2] === "/";
      source += hasSlash ? "(?:.*/)?" : ".*";
      i += hasSlash ? 2 : 1;
    } else if (char === "*") {
      source += "[^/]*";
    } else if (char === "?") {
      source += "[^/]";
    } else {
      source += escapeRegExp(char);
    }
  }
  return new RegExp(`^${source}$`);
}

export function isAllowedPath(relativePath: string, allowPaths: readonly string[]): boolean {
  const normalized = relativePath.split("\\").join("/");
  return allowPaths.some((glob) => globToRegExp(glob).test(normalized));
}

// Allowed text matches in exact case only: allowing a public product name such
// as `ACME-SSO` must not also allow the internal `acme-sso` tool.
export function maskAllowedText(line: string, allowText: readonly string[]): string {
  let masked = line;
  for (const text of allowText) {
    if (text) {
      masked = masked.replace(new RegExp(escapeRegExp(text), "g"), " ");
    }
  }
  return masked;
}

// A hex digest spells short terms by chance: a term made only of the letters
// a-f, between digits, appears in roughly one SHA-256 in 170. Two digest forms
// are always masked: `sha256:<64 hex>`, and the 60-hex tail of a PyPI file path,
// `/packages/<2 hex>/<2 hex>/<60 hex>/`, as lock files record them. Any other
// digest is masked only when `allow.digests` lists it.
const SHA256_DIGEST = /sha256:[0-9a-f]{64}/gi;
const PYPI_PATH_DIGEST = /(\/packages\/[0-9a-f]{2}\/[0-9a-f]{2}\/)[0-9a-f]{60}(?=\/)/gi;

function maskAllowedDigests(line: string, allowDigests: readonly string[]): string {
  let masked = line;
  for (const digest of allowDigests) {
    masked = masked.replace(new RegExp(`(?<![0-9a-f])${digest}(?![0-9a-f])`, "gi"), " ");
  }
  return masked;
}

// Blanks out everything a line may contain without being flagged: allowed
// text, the automatically masked digest forms, and allowed digests.
export function maskJargonExceptions(
  line: string,
  allowText: readonly string[] = [],
  allowDigests: readonly string[] = [],
): string {
  const masked = maskAllowedText(line, allowText)
    .replace(SHA256_DIGEST, " ")
    .replace(PYPI_PATH_DIGEST, "$1 ");
  return maskAllowedDigests(masked, allowDigests);
}

export function findJargonTerms(
  line: string,
  config: JargonConfig,
  allowText: readonly string[] = [],
  allowDigests: readonly string[] = [],
): JargonPattern[] {
  const masked = maskJargonExceptions(line, allowText, allowDigests);
  return config.patterns.filter((pattern) => pattern.regex.test(masked));
}

// Builds the patterns for a wordlist. A term starting with `*.` matches any
// hostname under that suffix; any other term matches as a whole word, in any
// case, including a word inside an identifier. Blank terms are dropped.
export function loadJargonConfig(terms: readonly string[]): JargonConfig {
  const patterns: JargonPattern[] = [];
  for (const raw of terms) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    if (trimmed.startsWith("*.")) {
      patterns.push({
        term: trimmed,
        regex: hostnameSuffix(trimmed.slice(2)),
        message: `Contains hostname matching ${trimmed}.`,
      });
    } else {
      patterns.push({
        term: trimmed,
        regex: identifierWord(trimmed),
        message: `Contains jargon term '${trimmed}'.`,
      });
    }
  }
  return { patterns };
}
