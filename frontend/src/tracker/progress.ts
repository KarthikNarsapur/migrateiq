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

const READING_AZURE = "Reading your Azure subscriptions. This can take up to 15 minutes.";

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

/** The same for connected Azure subscriptions. */
const AZURE_READING_FAILURES: ReadonlyMap<string, string> = new Map([
  [
    "azure_refused",
    "Azure did not let MigrateIQ in. Check that the application still exists and was made with the commands of this connection, test the connection, then read the subscriptions again. If the application was deleted, add a new connection.",
  ],
  [
    "no_subscriptions",
    "MigrateIQ could sign in but saw no subscription. Run the setup commands again and choose your subscriptions, test the connection, then read them again.",
  ],
  ["try_again", "The reading did not finish. Read the subscriptions again in an hour: Azure limits how often costs can be asked for."],
  [
    "account_too_large",
    "These subscriptions are too large to be read this way. Connect fewer of them, or run our script in Azure instead and upload the file it writes.",
  ],
  [
    "account_not_read",
    "Your subscriptions could not be read. Read them again, or run our script in Azure instead and upload the file it writes.",
  ],
  ["connection_gone", "The connection was removed before the subscriptions were read. Connect Azure again to read them."],
]);

/** How it ended. For a connected account or connected subscriptions there is no file to upload again. */
export function endText(state: AssessmentState, connected: boolean, azure = false): string {
  const code = state.status === "FAILED" ? state.code : undefined;
  const known = code === undefined ? undefined : (azure ? AZURE_READING_FAILURES : READING_FAILURES).get(code);
  if (known !== undefined) return known;
  const text = STATUS_TEXT[state.status];
  if (!connected && code === undefined) return text;
  if (azure) return text.replace("Upload the file again", "Read the subscriptions again");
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
  if (assessment.state?.status === "READING" && assessment.option === "azure-to-aws") return READING_AZURE;
  return STATUS_TEXT[assessment.state?.status ?? "PENDING"];
}

/** What to do about one that does not run and has not finished. */
export function waitingText({ phase }: TrackedAssessment): string {
  if (phase === "timed_out") return "Taking longer than expected. Open it to check again.";
  if (phase === "failed") return "Its progress could not be checked. Open it to try again.";
  return "Not started. Open it to start.";
}
