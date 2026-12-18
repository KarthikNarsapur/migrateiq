/**
 * Report download (T1-4): backend/src/migrateiq/services/reports.py, docs/reports.md.
 *
 *   GET /assessments/{id}/report/{pdf|csv}
 *        -> 200 {"assessment_id", "format", "url", "expires_in": 300}
 *           url: pre-signed S3 GetObject on the reports bucket, key
 *                results/<tenant>/<assessment_id>/<attempt uuid>.<format>, with signed response
 *                overrides Content-Disposition: attachment, a fixed Content-Type, no-store
 *        -> 404 unknown or another tenant's assessment
 *        -> 409 not COMPLETED, or completed without that report (report_not_available)
 *        -> 410 the report expired;  503 not customer presentable (rule 13)
 *
 * The link must point at exactly the configured reports bucket origin (VITE_REPORTS_ORIGIN or
 * config.json reportsOrigin), carry no credentials, name this assessment's key for this format,
 * and be signed. A top-level navigation is not governed by the CSP's connect-src, so the bucket
 * does not need to be listed there.
 */

import type { AppConfig } from "../config";
import { UUID, UnexpectedResponseError } from "./assessments";
import { apiRequest } from "./client";

export type ReportFormat = "pdf" | "csv";

const MAX_URL_LENGTH = 8192;
// results/<tenant>/<assessment id>/<attempt uuid>.<pdf|csv>. Tenant ids are [a-z0-9][a-z0-9-]*
// up to 64 characters (common/auth.py). One literal pattern: the captured assessment id and
// extension are compared with the request afterwards.
const REPORT_PATH =
  /^\/results\/([a-z0-9][a-z0-9-]{0,63})\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(pdf|csv)$/;

function isReportPath(pathname: string, assessmentId: string, format: ReportFormat): boolean {
  const match = REPORT_PATH.exec(pathname);
  return match !== null && match[2] === assessmentId && match[3] === format;
}

export function parseReportLink(
  body: unknown,
  config: AppConfig,
  assessmentId: string,
  format: ReportFormat,
): string {
  if (typeof body !== "object" || body === null) throw new UnexpectedResponseError("report");
  const { url, expires_in: expiresIn, assessment_id: echoedId, format: echoedFormat } =
    body as Record<string, unknown>;
  if (echoedId !== assessmentId || echoedFormat !== format) throw new UnexpectedResponseError("report");
  if (typeof url !== "string" || url.length > MAX_URL_LENGTH) throw new UnexpectedResponseError("report");
  if (typeof expiresIn !== "number" || !Number.isInteger(expiresIn) || expiresIn < 1 || expiresIn > 900) {
    throw new UnexpectedResponseError("report");
  }
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new UnexpectedResponseError("report");
  }
  if (
    parsed.origin !== config.reportsOrigin ||
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.hash !== "" ||
    !UUID.test(assessmentId) ||
    !isReportPath(parsed.pathname, assessmentId, format) ||
    !parsed.searchParams.has("X-Amz-Signature")
  ) {
    throw new UnexpectedResponseError("report");
  }
  return parsed.toString();
}

export async function getReportLink(
  config: AppConfig,
  assessmentId: string,
  format: ReportFormat,
): Promise<string> {
  if (!UUID.test(assessmentId)) throw new Error("invalid assessment id");
  if (format !== "pdf" && format !== "csv") throw new Error("invalid report format");
  const response = await apiRequest(config, {
    method: "GET",
    path: `/assessments/${assessmentId}/report/${format}`,
  });
  return parseReportLink(response.body, config, assessmentId, format);
}

export interface DownloadWindowDeps {
  readonly open: (url: string, target: string) => Window | null;
  readonly assign: (url: string) => void;
}

const defaultWindowDeps: DownloadWindowDeps = {
  open: (url, target) => window.open(url, target),
  assign: (url) => window.location.assign(url),
};

/**
 * Download a report without the popup blocker eating it: the new window is opened synchronously
 * inside the click handler (a user gesture), its opener link is cut, and its location is set only
 * once the link has been fetched and checked. If the browser still refuses a window, the current
 * tab navigates instead; the signed response is Content-Disposition: attachment, so the page and
 * its in-memory session stay loaded.
 */
export async function downloadReport(
  fetchLink: () => Promise<string>,
  deps: DownloadWindowDeps = defaultWindowDeps,
): Promise<void> {
  const target = deps.open("about:blank", "_blank");
  if (target !== null) target.opener = null;
  let url: string;
  try {
    url = await fetchLink();
  } catch (error) {
    target?.close();
    throw error;
  }
  if (target !== null) target.location.replace(url);
  else deps.assign(url);
}
