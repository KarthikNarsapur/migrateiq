/**
 * Report download (T1-4). ISOLATED: the backend route is not on main yet.
 *
 * Assumed contract, from docs/product-plan.md T1-4 ("write the report under the tenant prefix and
 * return a short-lived pre-signed URL"):
 *
 *   GET /assessments/{id}/report/{pdf|csv}
 *        -> 200 {"url": "https://<reports-bucket>.s3.<region>.amazonaws.com/...", "expires_in": <seconds>}
 *        -> 404 unknown or another tenant's assessment, 410 expired,
 *           503 result not customer presentable (rule 13)
 *
 * When T1-4 lands, check this file against the real handler and adjust only here. Until the
 * route exists, API Gateway answers 403/404 and the UI shows a generic error.
 *
 * The download is opened in a new browsing context with noopener/noreferrer, so this page (and
 * the in-memory session) stays where it is. A top-level navigation is not governed by the CSP's
 * connect-src, so the reports bucket origin does not need to be listed there.
 */

import type { AppConfig } from "../config";
import { UUID, UnexpectedResponseError } from "./assessments";
import { apiRequest } from "./client";

export type ReportFormat = "pdf" | "csv";

const S3_HOST = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\.s3\.([a-z]{2}(-[a-z]+)+-[0-9])\.amazonaws\.com$/;
const MAX_URL_LENGTH = 8192;

export function parseReportLink(body: unknown, config: AppConfig): string {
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
  const host = S3_HOST.exec(parsed.hostname);
  if (parsed.protocol !== "https:" || parsed.port !== "" || !host || host[1] !== config.region) {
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
  return parseReportLink(response.body, config);
}

export function openDownload(url: string, open: typeof window.open = (...a) => window.open(...a)): void {
  open(url, "_blank", "noopener,noreferrer");
}
