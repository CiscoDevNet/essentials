import type { SDKAgent } from "@cursor/sdk";
import type { Finding, ScanReport, SyncPlan } from "./types.ts";
import {
  EXTRACT_SYSTEM_PROMPT,
  SYNC_SYSTEM_PROMPT,
  buildExtractInitialPrompt,
  buildExtractRevisionPrompt,
  buildSyncInitialPrompt,
  buildSyncRevisionPrompt,
} from "./prompts.ts";
import { runScanners, hasCriticalFindings, formatFindings } from "./scanners/index.ts";
import { runReviewer } from "./reviewer.ts";
import { copyTreeVerbatim } from "./copy.ts";
import { repoOwnedItemFiles } from "./ess-items.ts";
import { loadCursorSdk } from "./sdk.ts";
import { style } from "./style.ts";

export type SessionPhase = "extract" | "sync";

export interface RunSyncSessionInputs {
  apiKey: string;
  primaryModel: string;
  reviewModel: string;
  plan: SyncPlan;
  sourceScan: ScanReport | null;
  maxRevisions: number;
  adversarialReview: boolean;
  jargonTerms: string[];
  jargonAllowText: string[];
  jargonAllowDigests: string[];
  jargonFile: string;
  fastCopy: boolean;
}

export interface RunSyncSessionResult {
  status: "clean" | "exhausted-revisions" | "agent-error";
  phase: SessionPhase;
  remainingFindings: Finding[];
  iterations: number;
  agentId?: string;
  lastRunId?: string;
  errorMessage?: string;
}

export async function runSyncSession(
  inputs: RunSyncSessionInputs,
): Promise<RunSyncSessionResult> {
  if (inputs.plan.phaseAEnabled) {
    const extractResult = await runExtractPhase(inputs);
    if (extractResult.status !== "clean") {
      return { ...extractResult, phase: "extract" };
    }
    console.log(
      style.green(
        `[extract] phase clean after ${extractResult.iterations} revision(s); `
          + `proceeding to sync.`,
      ),
    );
  }
  const syncResult = await runSyncPhase(inputs);
  return { ...syncResult, phase: "sync" };
}

interface PhaseResult {
  status: "clean" | "exhausted-revisions" | "agent-error";
  remainingFindings: Finding[];
  iterations: number;
  agentId?: string;
  lastRunId?: string;
  errorMessage?: string;
}

async function runExtractPhase(inputs: RunSyncSessionInputs): Promise<PhaseResult> {
  const { apiKey, primaryModel, reviewModel, plan, sourceScan, maxRevisions, adversarialReview, jargonTerms, jargonAllowText, jargonAllowDigests, jargonFile } = inputs;
  if (!plan.extractedPkgAbs || !plan.sourceRepoRoot) {
    throw new Error("runExtractPhase called without extract metadata on the plan.");
  }
  const { Agent } = await loadCursorSdk();
  const agent = await Agent.create({
    apiKey,
    model: { id: primaryModel },
    local: { cwd: plan.sourceRepoRoot, settingSources: [] },
  });
  try {
    const initialPrompt = `${EXTRACT_SYSTEM_PROMPT}\n\n---\n\n${buildExtractInitialPrompt({ plan, sourceScan, jargonTerms, jargonAllowText, jargonFile })}`;
    return await scanAndReviseLoop({
      agent,
      apiKey,
      reviewModel,
      plan,
      scanRootAbs: plan.extractedPkgAbs,
      reviewRootAbs: plan.extractedPkgAbs,
      reviewerCwd: plan.sourceRepoRoot,
      initialPrompt,
      buildRevisionPrompt: (findings, iteration) =>
        buildExtractRevisionPrompt({
          plan,
          iteration,
          maxRevisions,
          combinedFindings: findings,
        }),
      maxRevisions,
      adversarialReview,
      jargonTerms,
      jargonAllowText,
      jargonAllowDigests,
      jargonFile,
      logPrefix: "[extract]",
    });
  } finally {
    await agent[Symbol.asyncDispose]();
  }
}

// A source that scanned completely clean needs no rewriting, so the primary
// agent has nothing useful to do: pointing it at the tree anyway makes it
// paraphrase already-generic prose and drop valid cross-references. Copy
// instead, then hold the copy to the same scan-and-review bar. Returns null when
// something does surface, so the caller can escalate to the agent.
async function tryFastCopyPhase(
  inputs: RunSyncSessionInputs,
): Promise<PhaseResult | null> {
  const { apiKey, reviewModel, plan, adversarialReview, jargonTerms, jargonAllowText, jargonAllowDigests, jargonFile } = inputs;

  const copied = await copyTreeVerbatim(plan.sourceAbs, plan.targetAbs, repoOwnedItemFiles(jargonFile));
  console.log(
    style.green(
      `[fast-copy] copied ${copied.filesCopied.length} file(s) verbatim `
        + `(source scan was clean, so there is nothing to generalize)`,
    ),
  );
  if (copied.unscannedFiles.length > 0) {
    console.log(
      style.yellow(
        `[fast-copy] ${copied.unscannedFiles.length} file(s) copied without text scanning `
          + `(binary or over the size cap) -- review manually:`,
      ),
    );
    for (const relPath of copied.unscannedFiles) {
      console.log(style.yellow(`  - ${relPath}`));
    }
  }
  if (copied.symlinksSkipped.length > 0) {
    console.log(
      style.yellow(
        `[fast-copy] skipped ${copied.symlinksSkipped.length} symlink(s): `
          + copied.symlinksSkipped.join(", "),
      ),
    );
  }

  const deterministic = await runScanners({
    rootPath: plan.targetAbs,
    jargonSeverity: "critical",
    jargonTerms,
    jargonAllowText,
    jargonAllowDigests,
    jargonFile,
  });
  logScanReport("fast-copy deterministic", deterministic);
  if (deterministic.findings.some((finding) => finding.severity === "critical")) {
    console.log(
      style.yellow(
        "[fast-copy] target scan surfaced critical finding(s) the source scan did not; "
          + "escalating to the primary agent.",
      ),
    );
    return null;
  }

  if (adversarialReview) {
    console.log(style.dim(`[reviewer] running on model ${reviewModel}`));
    const reviewerFindings = await runReviewer({
      apiKey,
      reviewModel,
      plan,
      jargonTerms,
      jargonAllowText,
      reviewRootAbs: plan.targetAbs,
      cwd: plan.targetRepoAbs,
    });
    const criticals = reviewerFindings.filter((finding) => finding.severity === "critical");
    reportReviewerWarnings(reviewerFindings);
    if (criticals.length > 0) {
      console.log(
        style.yellow(
          `[fast-copy] reviewer raised ${criticals.length} critical finding(s); `
            + "escalating to the primary agent.",
        ),
      );
      return null;
    }
  }

  return { status: "clean", remainingFindings: [], iterations: 0 };
}

// The fast path is only sound when a scan actually vouched for the source.
// Extract mode is excluded because Phase A's output is authored by the agent, so
// there is no pre-existing generic tree to copy.
export function canFastCopy(inputs: RunSyncSessionInputs): boolean {
  if (!inputs.fastCopy) return false;
  if (inputs.plan.phaseAEnabled) return false;
  if (!inputs.sourceScan) return false;
  return inputs.sourceScan.findings.length === 0;
}

async function runSyncPhase(inputs: RunSyncSessionInputs): Promise<PhaseResult> {
  const { apiKey, primaryModel, reviewModel, plan, sourceScan, maxRevisions, adversarialReview, jargonTerms, jargonAllowText, jargonAllowDigests, jargonFile } = inputs;

  if (canFastCopy(inputs)) {
    const fastResult = await tryFastCopyPhase(inputs);
    if (fastResult) {
      return fastResult;
    }
  } else if (inputs.fastCopy && !inputs.plan.phaseAEnabled) {
    const reason = inputs.sourceScan
      ? `source scan found ${inputs.sourceScan.findings.length} finding(s)`
      : "source scan was skipped";
    console.log(style.dim(`[fast-copy] not eligible (${reason}); using the primary agent.`));
  }

  const { Agent } = await loadCursorSdk();
  const agent = await Agent.create({
    apiKey,
    model: { id: primaryModel },
    local: { cwd: plan.targetRepoAbs, settingSources: [] },
  });
  try {
    const jargonHeavy = sourceScan
      ? sourceScan.findings.filter((finding) => finding.source === "jargon").length > 8
      : false;
    const initialPrompt = `${SYNC_SYSTEM_PROMPT}\n\n---\n\n${buildSyncInitialPrompt({ plan, sourceScan, jargonHeavy, jargonTerms, jargonAllowText, jargonFile })}`;
    return await scanAndReviseLoop({
      agent,
      apiKey,
      reviewModel,
      plan,
      scanRootAbs: plan.targetAbs,
      reviewRootAbs: plan.targetAbs,
      reviewerCwd: plan.targetRepoAbs,
      initialPrompt,
      buildRevisionPrompt: (findings, iteration) =>
        buildSyncRevisionPrompt({
          plan,
          iteration,
          maxRevisions,
          combinedFindings: findings,
        }),
      maxRevisions,
      adversarialReview,
      jargonTerms,
      jargonAllowText,
      jargonAllowDigests,
      jargonFile,
      logPrefix: "[primary]",
    });
  } finally {
    await agent[Symbol.asyncDispose]();
  }
}

interface ScanAndReviseInputs {
  agent: SDKAgent;
  apiKey: string;
  reviewModel: string;
  plan: SyncPlan;
  scanRootAbs: string;
  reviewRootAbs: string;
  reviewerCwd: string;
  initialPrompt: string;
  buildRevisionPrompt: (findings: Finding[], iteration: number) => string;
  maxRevisions: number;
  adversarialReview: boolean;
  jargonTerms: string[];
  jargonAllowText: string[];
  jargonAllowDigests: string[];
  jargonFile: string;
  logPrefix: string;
}

async function scanAndReviseLoop({
  agent,
  apiKey,
  reviewModel,
  plan,
  scanRootAbs,
  reviewRootAbs,
  reviewerCwd,
  initialPrompt,
  buildRevisionPrompt,
  maxRevisions,
  adversarialReview,
  jargonTerms,
  jargonAllowText,
  jargonAllowDigests,
  jargonFile,
  logPrefix,
}: ScanAndReviseInputs): Promise<PhaseResult> {
  let lastRunId: string | undefined;

  const initialRun = await agent.send(initialPrompt);
  lastRunId = initialRun.id;
  console.log(style.dim(`${logPrefix} agent=${agent.agentId} run=${initialRun.id}`));
  await streamAgentText(initialRun, `${logPrefix} `);
  const initialResult = await initialRun.wait();
  if (initialResult.status === "error") {
    return {
      status: "agent-error",
      remainingFindings: [],
      iterations: 0,
      agentId: agent.agentId,
      lastRunId,
      errorMessage: initialResult.result ?? "no error message returned by SDK",
    };
  }

  // Suppress unused-variable noise from the parent plan when we don't reach the
  // SyncPlan-typed branch.
  void plan;

  for (let iteration = 1; iteration <= maxRevisions + 1; iteration += 1) {
    const deterministic = await runScanners({
      rootPath: scanRootAbs,
      jargonSeverity: "critical",
      jargonTerms,
      jargonAllowText,
      jargonAllowDigests,
      jargonFile,
    });
    logScanReport(`${logPrefix.replace(/\[|\]/g, "")} deterministic`, deterministic);

    let combinedFindings: Finding[] = deterministic.findings.filter(
      (finding) => finding.severity === "critical",
    );

    if (combinedFindings.length === 0 && adversarialReview) {
      console.log(style.dim(`[reviewer] running on model ${reviewModel}`));
      const reviewerFindings = await runReviewer({
        apiKey,
        reviewModel,
        plan,
        jargonTerms,
        jargonAllowText,
        reviewRootAbs,
        cwd: reviewerCwd,
      });
      combinedFindings = reviewerFindings.filter(
        (finding) => finding.severity === "critical",
      );
      reportReviewerWarnings(reviewerFindings);
    }

    if (combinedFindings.length === 0) {
      return {
        status: "clean",
        remainingFindings: [],
        iterations: iteration - 1,
        agentId: agent.agentId,
        lastRunId,
      };
    }

    if (iteration > maxRevisions) {
      return {
        status: "exhausted-revisions",
        remainingFindings: combinedFindings,
        iterations: maxRevisions,
        agentId: agent.agentId,
        lastRunId,
      };
    }

    const revisionPrompt = buildRevisionPrompt(combinedFindings, iteration);
    const revisionRun = await agent.send(revisionPrompt);
    lastRunId = revisionRun.id;
    console.log(
      style.dim(
        `${logPrefix} revision ${iteration}/${maxRevisions} run=${revisionRun.id}`,
      ),
    );
    await streamAgentText(revisionRun, `${logPrefix} revision ${iteration} `);
    const revisionResult = await revisionRun.wait();
    if (revisionResult.status === "error") {
      return {
        status: "agent-error",
        remainingFindings: combinedFindings,
        iterations: iteration,
        agentId: agent.agentId,
        lastRunId,
        errorMessage: revisionResult.result ?? "no error message returned by SDK",
      };
    }
  }

  return {
    status: "exhausted-revisions",
    remainingFindings: [],
    iterations: maxRevisions,
    agentId: agent.agentId,
    lastRunId,
  };
}

interface AssistantBlock {
  type: string;
  text?: unknown;
}

interface AssistantEvent {
  type: string;
  message?: {
    content?: AssistantBlock[];
  };
}

async function streamAgentText(
  run: { stream: () => AsyncIterable<unknown>; supports: (op: "stream") => boolean },
  prefix: string,
): Promise<void> {
  if (!run.supports("stream")) {
    return;
  }
  try {
    for await (const event of run.stream()) {
      const text = extractAssistantText(event);
      if (text) {
        process.stdout.write(style.dim(prefix) + text);
      }
    }
  } catch {
    // Stream is best-effort; failures here do not block run.wait().
  }
}

function extractAssistantText(event: unknown): string | null {
  if (!event || typeof event !== "object") return null;
  const typed = event as AssistantEvent;
  if (typed.type !== "assistant") return null;
  const content = typed.message?.content;
  if (!Array.isArray(content)) return null;
  const parts: string[] = [];
  for (const block of content) {
    if (block && block.type === "text" && typeof block.text === "string") {
      parts.push(block.text);
    }
  }
  return parts.length > 0 ? parts.join("") : null;
}

function reportReviewerWarnings(reviewerFindings: Finding[]): void {
  if (reviewerFindings.length === 0) return;
  const criticals = reviewerFindings.filter((finding) => finding.severity === "critical");
  const warnings = reviewerFindings.filter((finding) => finding.severity === "warning");
  console.log(
    style.dim(
      `[reviewer] returned ${reviewerFindings.length} finding(s) `
        + `(critical=${criticals.length}, warning=${warnings.length})`,
    ),
  );
  if (warnings.length === 0) return;
  console.log(
    style.yellow(`[reviewer] ${warnings.length} non-blocking finding(s) (review manually):`),
  );
  for (const finding of warnings) {
    console.log(
      style.yellow(`  - ${finding.file}:${finding.line} [${finding.type}] ${finding.message}`),
    );
  }
}

function logScanReport(label: string, report: ScanReport): void {
  if (!hasCriticalFindings(report) && report.findings.length === 0) {
    console.log(style.green(`[scan] ${label}: clean (${report.durationMs} ms)`));
    return;
  }
  const counts = report.findings.reduce<Record<string, number>>((acc, finding) => {
    const key = finding.severity;
    acc[key] = (acc[key] ?? 0) + 1;
    return acc;
  }, {});
  console.log(
    style.yellow(
      `[scan] ${label}: ${report.findings.length} finding(s) `
        + `(critical=${counts.critical ?? 0}, warning=${counts.warning ?? 0}, ${report.durationMs} ms)`,
    ),
  );
  if (hasCriticalFindings(report)) {
    console.log(formatFindings(report));
  }
}
