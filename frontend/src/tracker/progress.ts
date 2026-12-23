/** How far an assessment is, in the same words on every page. */

import type { AssessmentState } from "../api/assessments";
import type { OptionId, TrackedAssessment } from "./tracker";

export const STATUS_TEXT: Record<AssessmentState["status"], string> = {
  PENDING: "Waiting for the malware scan to finish…",
  QUEUED: "Assessing the inventory…",
  COMPLETED: "Assessment complete.",
  REJECTED: "The file could not be accepted.",
  INVALID: "The file could not be read as an inventory.",
  FAILED: "The assessment could not be completed. Upload the file again to retry.",
  EXPIRED: "The assessment expired before it finished. Upload the file again to retry.",
};

export function stagesOf(option: OptionId): readonly string[] {
  return ["Malware scan", option === "aws-to-aws" ? "Reading the inventory" : "Sizing and pricing", "Results"];
}

/** The index in stagesOf() of what a running assessment is at; -1 while its file is still uploading. */
export function stageOf({ phase, state }: TrackedAssessment): number {
  if (phase === "uploading") return -1;
  if (state === null || state.status === "PENDING") return 0;
  // COMPLETED while running means that the full result is still being fetched.
  return state.status === "QUEUED" ? 1 : 2;
}

/** What a running assessment is doing. */
export function runningText(assessment: TrackedAssessment): string {
  if (assessment.phase === "uploading") return "Uploading the file…";
  return STATUS_TEXT[assessment.state?.status ?? "PENDING"];
}

/** What to do about one that does not run and has not finished. */
export function waitingText({ phase }: TrackedAssessment): string {
  if (phase === "timed_out") return "Taking longer than expected. Open it to check again.";
  if (phase === "failed") return "Its progress could not be checked. Open it to try again.";
  return "Not started. Open it to start.";
}
