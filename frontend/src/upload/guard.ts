/**
 * Client-side checks before an upload URL is requested. They save a round trip and give a clear
 * message; the server stays authoritative (the upload_url schema, the pre-signed POST policy's
 * exact Content-Type and content-length-range, the GuardDuty scan and the parser's own limits).
 *
 * The limits mirror backend/src/migrateiq/core/inventory.py (MAX_CSV_BYTES, MAX_XLSX_BYTES),
 * core/aws_inventory.py, core/azure_inventory.py and core/gcp_inventory.py (MAX_BYTES) and
 * services/validation.py (file name rules).
 */

export const CSV_TYPE = "text/csv";
export const XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
/** The file that a collector script writes. */
export const JSON_TYPE = "application/json";
export type UploadContentType = typeof CSV_TYPE | typeof XLSX_TYPE | typeof JSON_TYPE;

/** What each kind of assessment is made from. */
export const SERVER_LIST_TYPES: readonly UploadContentType[] = [CSV_TYPE, XLSX_TYPE];
/** The file of a collector script, for AWS, Azure or Google Cloud. */
export const SCRIPT_FILE_TYPES: readonly UploadContentType[] = [JSON_TYPE];

export const MAX_CSV_BYTES = 5 * 1024 * 1024;
export const MAX_XLSX_BYTES = 10 * 1024 * 1024;
export const MAX_JSON_BYTES = 10 * 1024 * 1024;
/** For Azure and Google Cloud. */
export const MAX_ESTATE_JSON_BYTES = 20 * 1024 * 1024;
export const MAX_FILE_NAME_LENGTH = 255;

/** What browsers report for these files. Windows reports CSV as the old Excel type. */
const BROWSER_TYPES: Record<UploadContentType, readonly string[]> = {
  [CSV_TYPE]: ["", "text/csv", "application/vnd.ms-excel", "text/plain"],
  [XLSX_TYPE]: ["", XLSX_TYPE],
  [JSON_TYPE]: ["", JSON_TYPE, "text/plain"],
};

const FORMULA_PREFIX = /^[=+\-@\t\r]/;
// Control, format, surrogate, private-use and unassigned characters, line and paragraph separators.
const FORBIDDEN_CHARS = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\u2028\u2029]/u;
const ZIP_MAGIC = [0x50, 0x4b, 0x03, 0x04];
/** "{": the collector writes one object, and the backend refuses a byte order mark. */
const JSON_START = 0x7b;
/** Every script writes `format` first. */
const JSON_FORMAT = /^\{\s*"format"\s*:\s*"migrateiq-(aws|azure|gcp)-inventory"/;
const HEAD_BYTES = 128;

export type GuardFailure =
  | "unsupported_type"
  | "empty_file"
  | "too_large"
  /** The file of our script for another cloud: that for Google Cloud has its own words. */
  | "other_script"
  | "gcp_script"
  | "invalid_file_name";

export type GuardResult =
  | { readonly ok: true; readonly contentType: UploadContentType; readonly fileName: string }
  | { readonly ok: false; readonly reason: GuardFailure };

export interface FileLike {
  readonly name: string;
  readonly size: number;
  readonly type: string;
  slice(start?: number, end?: number): { arrayBuffer(): Promise<ArrayBuffer> };
}

const LIMITS: Record<UploadContentType, number> = {
  [CSV_TYPE]: MAX_CSV_BYTES,
  [XLSX_TYPE]: MAX_XLSX_BYTES,
  [JSON_TYPE]: MAX_JSON_BYTES,
};

function typeFromName(name: string): UploadContentType | null {
  const lower = name.toLowerCase();
  if (lower.endsWith(".csv") && lower.length > 4) return CSV_TYPE;
  if (lower.endsWith(".xlsx") && lower.length > 5) return XLSX_TYPE;
  if (lower.endsWith(".json") && lower.length > 5) return JSON_TYPE;
  return null;
}

function validFileName(name: string): boolean {
  if (name.length < 1 || name.length > MAX_FILE_NAME_LENGTH) return false;
  if (name.includes("/") || name.includes("\\")) return false;
  if (FORMULA_PREFIX.test(name) || FORMULA_PREFIX.test(name.trimStart())) return false;
  return !FORBIDDEN_CHARS.test(name);
}

export async function checkFile(
  file: FileLike,
  accepted: readonly UploadContentType[] = SERVER_LIST_TYPES,
  /** Whose script wrote a JSON file. */
  cloud: "aws" | "azure" | "gcp" = "aws",
): Promise<GuardResult> {
  const name = file.name.normalize("NFC").trim();
  const contentType = typeFromName(name);
  if (contentType === null || !accepted.includes(contentType)) return { ok: false, reason: "unsupported_type" };
  if (!BROWSER_TYPES[contentType].includes(file.type)) return { ok: false, reason: "unsupported_type" };
  if (!validFileName(file.name)) return { ok: false, reason: "invalid_file_name" };
  if (!Number.isSafeInteger(file.size) || file.size < 1) return { ok: false, reason: "empty_file" };

  // The beginning, never the whole file.
  const head = new Uint8Array(await file.slice(0, HEAD_BYTES).arrayBuffer());
  if (contentType === JSON_TYPE) {
    const writtenBy = JSON_FORMAT.exec(new TextDecoder().decode(head))?.[1] ?? cloud;
    if (writtenBy !== cloud) return { ok: false, reason: writtenBy === "gcp" ? "gcp_script" : "other_script" };
  }
  const limit = contentType === JSON_TYPE && cloud !== "aws" ? MAX_ESTATE_JSON_BYTES : LIMITS[contentType];
  if (file.size > limit) return { ok: false, reason: "too_large" };

  // An .xlsx is a zip archive; a CSV must not be one.
  const isZip = head.length >= 4 && ZIP_MAGIC.every((byte, i) => head[i] === byte);
  if ((contentType === XLSX_TYPE) !== isZip) return { ok: false, reason: "unsupported_type" };
  if (contentType === JSON_TYPE && head[0] !== JSON_START) return { ok: false, reason: "unsupported_type" };

  return { ok: true, contentType, fileName: name };
}

const COST = /^[0-9]{1,12}(\.[0-9]{1,2})?$/;
export const MAX_MONTHLY_COST = 100_000_000;

/**
 * The current monthly cost as the plain decimal string the start endpoint accepts
 * (core/tco.py parse_monthly_cost), or null. Commas and spaces are not accepted.
 */
export function normaliseMonthlyCost(input: string): string | null {
  const value = input.trim();
  if (!COST.test(value)) return null;
  if (Number(value) > MAX_MONTHLY_COST) return null;
  return value;
}
