import type { Finding, Severity } from "../types.ts";
import { loadJargonConfig, maskJargonExceptions } from "../jargon-list.ts";
import { scanTextFilesByLine } from "./text-files.ts";

export interface JargonScanOptions {
  severity: Severity;
  terms: readonly string[];
  allowText?: readonly string[];
  allowDigests?: readonly string[];
  skipRootFiles?: ReadonlySet<string>;
}

export async function scanJargon(
  rootPath: string,
  options: JargonScanOptions,
): Promise<Finding[]> {
  const config = loadJargonConfig(options.terms);
  const allowText = options.allowText ?? [];
  const allowDigests = options.allowDigests ?? [];
  return scanTextFilesByLine(
    rootPath,
    config.patterns,
    (pattern, line) => pattern.regex.test(maskJargonExceptions(line, allowText, allowDigests)),
    (pattern, filePath, lineNumber) => ({
      file: filePath,
      line: lineNumber,
      type: pattern.term.startsWith("*.") ? "internal-url" : "jargon",
      severity: options.severity,
      source: "jargon",
      message: pattern.message,
      term: pattern.term,
    }),
    { skipRootFiles: options.skipRootFiles },
  );
}
