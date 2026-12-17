/**
 * Report download (T1-4). ISOLATED: the backend route is not on main yet.
 *
 * Assumed contract, from docs/product-plan.md T1-4 ("write the report under the tenant prefix and
 * return a short-lived pre-signed URL"):
 *
 *   GET /assessments/{id}/report/{pdf|csv}
 *        -> 200 {"url": "https://<reports-bucket>.s3.<region>.amazonaws.com/reports/<tenant>/<id>/<name>.<pdf|csv>?X-Amz-...",
 *                "expires_in": <seconds, at most 900>}
 *        -> 404 unknown or another tenant's assessment, 410 expired,
 *           503 result not customer presentable (rule 13)
 *
 * When T1-4 lands, check this file (in particular REPORT_PATH) against the real handler and adjust
 * only here. Until the route exists, API Gateway answers 403/404 and the UI shows a generic error.
 *
 * The link must point at exactly the configured reports bucket origin (VITE_REPORTS_ORIGIN), carry
 * no credentials, and name a key for this assessment and format. A top-level navigation is not
 * governed by the CSP's connect-src, so the bucket does not need to be listed there.
 */

import type { AppConfig } from "../config";
import { UUID, UnexpectedResponseError } from "./assessments";
import { apiRequest } from "./client";

export type ReportFormat = "pdf" | "csv";

const MAX_URL_LENGTH = 8192;
const SEGMENT = "[A-Za-z0-9._-]{1,128}";

function reportPath(assessmentId: string, format: ReportFormat): RegExp {
  return new RegExp(`^/reports/${SEGMENT}/${assessmentId}/${SEGMENT}\\.${format}$`);
}

export function parseReportLink(
  body: unknown,
  config: AppConfig,
  assessmentId: string,
  format: ReportFormat,
): string {
  if (typeof body !== "object" || body === null) throw new UnexpectedResponseError("report");
  const { url, expires_in: expiresIn } = body as Record<string, unknown>;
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
    !reportPath(assessmentId, format).test(parsed.pathname) ||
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
 * tab navigates instead; the pre-signed response is an attachment, so the app stays loaded.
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
