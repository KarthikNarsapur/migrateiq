/** How far an assessment is, in the same words on every page. */

import type { AssessmentState } from "../api/assessments";
import type { OptionId, TrackedAssessment } from "./tracker";

export const STATUS_TEXT: Record<AssessmentState["status"], string> = {
  READING: "Reading your AWS account. This can take up to 15 minutes.",
  PENDING: "Waiting for the malware scan to finish…",
  QUEUED: "Assessing the inventory…",
  COMPLETED: "Assessment complete.",
  REJECTED: "The file could not be accepted.",
  INVALID: "The file could not be read as an inventory.",
  FAILED: "The assessment could not be completed. Upload the file again to retry.",
  EXPIRED: "The assessment expired before it finished. Upload the file again to retry.",
};

/** Why a connected account was not read, and what to do next. */
/** The reading may have got as far as the calls that cost money. */
const CHARGED = "AWS may charge you again for a new reading.";

const READING_FAILURES: ReadonlyMap<string, string> = new Map([
  [
    "role_refused",
    "MigrateIQ could not use the role in your AWS account. Check that the role still exists and was made with our template, test the connection, then read the account again.",
  ],
  [
    "external_id_not_required",
    "Your account was not read, because the role also lets others in: it does not ask for the external ID. Delete the role and create it again with the setup steps, test the connection, then read the account again.",
  ],
  ["try_again", `The reading did not finish. You can read the account again in a few minutes. ${CHARGED}`],
  [
    "account_too_large",
    "This account is too large to be read this way. Run our script in your account instead, and upload the file it writes.",
  ],
  [
    "account_not_read",
    `Your account could not be read. Read it again, or run our script in your account instead and upload the file it writes. ${CHARGED}`,
  ],
  ["connection_gone", "The connection was removed before the account was read. Connect the account again to read it."],
]);

/** How it ended. For a connected account there is no file to upload again. */
export function endText(state: AssessmentState, connected: boolean): string {
  const code = state.status === "FAILED" ? state.code : undefined;
  const known = code === undefined ? undefined : READING_FAILURES.get(code);
  if (known !== undefined) return known;
  const text = STATUS_TEXT[state.status];
  if (!connected && code === undefined) return text;
  const own = text.replace("Upload the file again", "Read the account again");
  return own === text ? text : `${own} ${CHARGED}`;
}

export function stagesOf(option: OptionId): readonly string[] {
  return ["Malware scan", option === "on-prem-to-aws" ? "Sizing and pricing" : "Reading the inventory", "Results"];
}

/** The index in stagesOf() of what a running assessment is at; -1 while there is no file yet. */
export function stageOf({ phase, state }: TrackedAssessment): number {
  if (phase === "uploading" || state?.status === "READING") return -1;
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
