/**
 * Fixed, generic messages for every failure. Server text is never shown (CLAUDE.md rule 7);
 * only a correlation ID is, so support can find the full detail in the structured logs.
 */

import { UnexpectedResponseError, UploadFailedError } from "./api/assessments";
import { ApiError, SessionExpiredError } from "./api/client";
import { SignInError } from "./auth/oauth";
import { IdTokenError } from "./auth/idToken";

export interface UserMessage {
  readonly text: string;
  readonly correlationId: string | null;
}

export const UPLOAD_LIMIT_REACHED = "You have reached the limit of 30 uploads a day. Try again in 24 hours.";

const CONNECTION_NOT_FOUND = "This connection was not found. It may already be disconnected.";

export type ErrorContext = "default" | "report" | "delete" | "history" | "aws" | "azure" | "gcp" | "estate-start" | "connections" | "connection-test" | "connection-read" | "azure-connections" | "azure-connection-test" | "azure-connection-read";

/** For testing a connection and reading an account. Null: the general words below are right. */
function describeConnectionAction(error: unknown, reads: boolean): string | null {
  const status = error instanceof ApiError ? error.status : null;
  if (error instanceof ApiError && error.limitReached) {
    return reads
      ? "You have reached the limit of 5 readings a day. Try again in 24 hours."
      : "You have reached the limit of 10 tests an hour. Try again in an hour.";
  }
  if (status === 404) return CONNECTION_NOT_FOUND;
  if (status === 409) {
    return reads
      ? "The account is being read already, or its connection is not in the state Connected. Look in the AWS to AWS history, or test the connection, then try again."
      : "The connection changed at the same moment. Test it again.";
  }
  // It may have started all the same, and AWS charges for each reading.
  if (reads && (status === null ? !(error instanceof SessionExpiredError) : status >= 500)) {
    return "We could not confirm that the reading started. Look in the AWS to AWS history before you try again, because AWS charges you for each reading.";
  }
  return status !== null && status < 500 && status !== 429 ? "Something went wrong. Try again later." : null;
}

/** For connections to Azure. The codes are those of docs/azure-connect-design.md. */
const AZURE_CONNECTION_CODES: ReadonlyMap<string | null, string> = new Map([
  ["azure_not_available", "Azure cannot be connected at the moment. Use the script and upload its file instead."],
  ["too_many_connections", "You already have 10 connections, AWS and Azure together. Disconnect one you do not need, then try again."],
  ["ids_missing", "Enter the directory ID and the application ID in the setup steps, then test again."],
  ["invalid_ids", "The IDs were not accepted. Copy both again from the end of the commands."],
  ["ids_fixed", "This connection has worked with other IDs, so they cannot be changed. For another directory or application, also one that you deleted and made again, add a new connection."],
]);

function describeAzureConnection(error: unknown, context: ErrorContext): string | null {
  const status = error instanceof ApiError ? error.status : null;
  const known = error instanceof ApiError ? AZURE_CONNECTION_CODES.get(error.code) : undefined;
  if (known !== undefined) return known;
  if (context === "azure-connections") {
    if (status === 400) return "The request was not accepted. Use only ordinary letters, numbers and signs in the name.";
    if (status === 404) return CONNECTION_NOT_FOUND;
    return status === 409 ? "The connection changed at the same moment. Look at the list, then try again." : null;
  }
  const reads = context === "azure-connection-read";
  if (reads && status === 409) {
    return "The subscriptions are being read already, or their connection is not in the state Connected. Look in the Azure to AWS history, or test the connection, then try again.";
  }
  if (reads && (status === null ? !(error instanceof SessionExpiredError) : status >= 500)) {
    return "We could not confirm that the reading started. Look in the Azure to AWS history before you try again: you have 5 readings a day.";
  }
  return describeConnectionAction(error, reads);
}

export function describeError(error: unknown, context: ErrorContext = "default"): UserMessage {
  if (context === "report" && error instanceof ApiError && error.status === 409) {
    return {
      text: "The report for this assessment is not available. Run a new assessment to get one.",
      correlationId: error.correlationId,
    };
  }
  if (context === "delete" && error instanceof ApiError && error.status === 409) {
    return {
      text: "This assessment cannot be deleted yet: it is still being processed, or its file was uploaded less than 6 minutes ago. Try again in a few minutes.",
      correlationId: error.correlationId,
    };
  }
  if (context === "history" && error instanceof ApiError && error.status !== 429 && error.status !== 503) {
    // The texts below are about one assessment.
    return {
      text: "Your assessments could not be loaded. Try again later.",
      correlationId: error.correlationId,
    };
  }
  if (["aws", "azure", "gcp", "estate-start"].includes(context) && error instanceof ApiError && error.status === 400) {
    return {
      text:
        context === "estate-start"
          ? "The assessment has no AWS Region to move to, or its Region is not offered any more. Choose one to start."
          : `The request was not accepted. Check that this is the file the script wrote${context === "aws" ? "" : " and the AWS Region"}, then try again.`,
      correlationId: error.correlationId,
    };
  }
  if (context === "connections" && error instanceof ApiError && [400, 404, 409].includes(error.status)) {
    return {
      text:
        error.status === 400
          ? "The request was not accepted. Check the account ID and use only ordinary letters, numbers and signs in the name."
          : error.status === 404
            ? CONNECTION_NOT_FOUND
            : "This account is already in your list, or you already have 10 connections. Disconnect one you do not need, then try again.",
      correlationId: error.correlationId,
    };
  }
  if (context === "connection-test" || context === "connection-read") {
    const text = describeConnectionAction(error, context === "connection-read");
    if (text !== null) return { text, correlationId: error instanceof ApiError ? error.correlationId : null };
  }
  if (context === "azure-connections" || context === "azure-connection-test" || context === "azure-connection-read") {
    const text = describeAzureConnection(error, context);
    if (text !== null) return { text, correlationId: error instanceof ApiError ? error.correlationId : null };
  }
  if (error instanceof SessionExpiredError) {
    return { text: "Your session has ended. Sign in again to continue.", correlationId: null };
  }
  if (error instanceof SignInError || error instanceof IdTokenError) {
    return { text: "Sign-in could not be completed. Try again.", correlationId: null };
  }
  if (error instanceof UploadFailedError) {
    return {
      text: "The file could not be uploaded. Check the file and try again.",
      correlationId: null,
    };
  }
  if (error instanceof UnexpectedResponseError) {
    return { text: "The service returned an unexpected answer. Try again later.", correlationId: null };
  }
  if (error instanceof ApiError) {
    const text = error.limitReached
      ? UPLOAD_LIMIT_REACHED
      : error.status === 400
        ? "The request was not accepted. Check the file, the monthly cost and the AWS Region, then try again."
        : error.status === 403 || error.status === 404
          ? "This assessment was not found."
          : error.status === 409
            ? "The assessment changed while this request was running. Reload it to see its state."
            : error.status === 410
              ? "The result is no longer available. Start a new assessment to get one."
              : error.status === 413
                ? "The file is too large."
                : error.status === 429
                  ? "Too many requests. Wait a moment and try again."
                  : error.status === 503
                    ? "The service is temporarily unavailable. Try again shortly."
                    : "Something went wrong. Try again later.";
    return { text, correlationId: error.correlationId };
  }
  return { text: "Something went wrong. Try again later.", correlationId: null };
}

export const UPLOAD_GUARD_MESSAGES = {
  unsupported_type: "Choose an RVTools .xlsx export or a .csv file.",
  empty_file: "The file is empty.",
  too_large: "The file is too large. The limit is 5 MiB for CSV and 10 MiB for .xlsx.",
  other_script: "This is the file of one of our scripts. Choose an RVTools .xlsx export or a .csv file.",
  gcp_script: "This is the file of our script for Google Cloud. Upload it under GCP to AWS.",
  invalid_file_name:
    "Rename the file: the name must not contain slashes or control characters, or start with = + - @.",
} as const;

/** The same for the file of the AWS collector script. */
export const AWS_GUARD_MESSAGES = {
  ...UPLOAD_GUARD_MESSAGES,
  unsupported_type: "Choose the file the script wrote: migrateiq-aws-inventory.json.",
  too_large: "The file is too large. The limit is 10 MiB.",
  other_script: "This is the file of our script for Azure. Upload it under Azure to AWS.",
} as const;

/** The same for the file of the Azure collector script. */
export const AZURE_GUARD_MESSAGES = {
  ...UPLOAD_GUARD_MESSAGES,
  unsupported_type: "Choose the file the script wrote: migrateiq-azure-inventory.json.",
  too_large: "The file is too large. The limit is 20 MiB.",
  other_script: "This is the file of our script for AWS. Upload it under AWS to AWS.",
} as const;

/** The same for the file of the Google Cloud collector script. */
export const GCP_GUARD_MESSAGES = {
  ...AZURE_GUARD_MESSAGES,
  unsupported_type: "Choose the file the script wrote: migrateiq-gcp-inventory.json.",
  other_script: "This is the file of our script for AWS or Azure. Upload it under AWS to AWS, or under Azure to AWS.",
} as const;

const RUN_AGAIN = "Run the script again and upload the new file as it is, without opening it in an editor that changes it.";

/** Whose script wrote a file. Null when that is not known. */
type Script = "aws" | "azure" | "gcp" | null;

/** For `not_an_inventory`, `file_too_large` and `result_too_large`: what is different for each script. */
const SCRIPT_WORDS = {
  aws: { file: "migrateiq-aws-inventory.json", limit: "10 MiB, the most that can be read", what: "This account" },
  azure: { file: "migrateiq-azure-inventory.json", limit: "20 MiB, the most that can be read", what: "This estate" },
  gcp: { file: "migrateiq-gcp-inventory.json", limit: "20 MiB, the most that can be read", what: "This estate" },
  unknown: {
    file: "migrateiq-aws-inventory.json for AWS, migrateiq-azure-inventory.json for Azure, or migrateiq-gcp-inventory.json for Google Cloud",
    limit: "the most that can be read",
    what: "The file",
  },
} as const;

/** Codes of backend/src/migrateiq/core/{aws_inventory,azure_inventory,gcp_inventory,inventory_checks}.py and services/processing.py, without "file:". */
const SCRIPT_FILE_PROBLEMS = new Map([
  ["empty_file", `The file is empty. ${RUN_AGAIN}`],
  ["too_complex", "The file has more entries than can be read."],
  ["too_many_items", "The file has more entries than can be read."],
  ["invalid_encoding", `The file is not plain UTF-8 text any more. It may have been saved by another program. ${RUN_AGAIN}`],
  ["malformed_json", `The file is damaged or incomplete. The download may have been cut off. ${RUN_AGAIN}`],
  ["unsupported_version", "The file comes from another version of the script. Download the script from this site again, run it and upload the new file."],
]);

/** What is wrong with the file of a script. Every other code means that a value in it is not as written. */
export function scriptFileProblem(fileCode: string, script: Script): string {
  const code = fileCode.replace(/^file:/, "");
  const { file, limit, what } = SCRIPT_WORDS[script ?? "unknown"];
  if (code === "file_too_large") return `The file is larger than ${limit}.`;
  if (code === "result_too_large") return `${what} has more data than the results can hold.`;
  if (code === "not_an_inventory") return `This is not the file that the script writes. Choose ${file}.`;
  return SCRIPT_FILE_PROBLEMS.get(code) ?? `The file is not as the script writes it. ${RUN_AGAIN}`;
}

/** Codes that a server list can have as well: words that are true of all. */
const SHARED_FILE_PROBLEMS = new Map([
  ["file:invalid_input", "The file could not be read."],
  ["file:empty_file", "The file is empty."],
  ["file:file_too_large", "The file is larger than the most that can be read."],
  ["file:invalid_encoding", "The file is not plain UTF-8 text."],
  ["file:result_too_large", "The file has more data than the results can hold."],
]);

/** Codes that only the file of a script can have (a test compares them with the backend's). */
const SCRIPT_ONLY =
  /^file:(too_complex|malformed_json|not_an_inventory|unsupported_version|duplicate_field|unknown_field|missing_field|wrong_type|invalid_number|out_of_range|invalid_value|text_too_long|control_characters|too_many_items|duplicate_item|unknown_region|unknown_subscription|unknown_project|unknown_billing_account|unknown_price_item|unknown_resource|total_differs|inconsistent)$/;

/** The same when it is not known what the assessment is. Null for the codes of a server list. */
export function unknownFileProblem(code: string): string | null {
  return SCRIPT_ONLY.test(code) ? scriptFileProblem(code, null) : (SHARED_FILE_PROBLEMS.get(code) ?? null);
}
