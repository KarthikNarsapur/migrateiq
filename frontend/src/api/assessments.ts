/**
 * The assessment API contract (backend/src/migrateiq/handlers and services, docs/assessment-flow.md):
 *
 *   POST /assessments/upload-url        {file_name, size, content_type}
 *        -> 200 {assessment_id, upload: {url, fields}, expires_in}   (pre-signed S3 POST form)
 *   POST /assessments/{id}/start        {current_monthly_cost: "1234.56"}
 *        -> 202 {status: "PENDING"}            scan not finished: call start again later
 *        -> 202 {status: "QUEUED", assessment_id}
 *        -> 200 terminal state                  COMPLETED / REJECTED / INVALID / FAILED / EXPIRED
 *        -> 503 no real price source yet, or the queue is unavailable (Retry-After)
 *   GET  /assessments/{id}
 *        -> 200 {status: "PENDING" | "QUEUED" | ...} or the full COMPLETED result
 *        -> 404 unknown or another tenant's assessment (indistinguishable on purpose)
 *        -> 410 the result expired;  503 the result is not customer presentable (rule 13)
 *   DELETE /assessments/{id}
 *        -> 200 {assessment_id, deleted: true}   item, upload, result and reports removed
 *        -> 404 unknown or another tenant's assessment (indistinguishable on purpose)
 *        -> 409 still running (queued, or its upload form is still valid), or it changed
 *               during the delete: try again later
 *
 * Every response is validated here before the UI sees it. Unknown shapes are treated as errors.
 */

import type { AppConfig } from "../config";
import type { UploadContentType } from "../upload/guard";
import { apiRequest } from "./client";

export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const MAX_FORM_FIELDS = 20;
const MAX_FIELD_LENGTH = 4096;
const FIELD_NAME = /^[A-Za-z0-9-]{1,64}$/;
const AWS_PRICE_LIST_SOURCE = "aws-price-list";
const MAX_ERROR_CODES = 50;

export class UnexpectedResponseError extends Error {
  constructor(readonly where: string) {
    super(`Unexpected response from ${where}`);
    this.name = "UnexpectedResponseError";
  }
}

export class UploadFailedError extends Error {
  constructor(readonly status: number) {
    super(`Upload failed with status ${status}`);
    this.name = "UploadFailedError";
  }
}

export interface UploadTicket {
  readonly assessmentId: string;
  readonly url: string;
  readonly fields: ReadonlyArray<readonly [string, string]>;
  readonly expiresIn: number;
}

export type Cell = string | number | boolean | null;

export interface ServiceLine {
  readonly id: string;
  readonly service: string;
  readonly servers: Cell;
  readonly monthly: Cell;
}

export interface ServiceSummary {
  readonly totalMonthly: Cell;
  readonly lines: readonly ServiceLine[];
}

export interface LicenceLine {
  readonly id: string;
  readonly label: string;
  readonly servers: Cell;
}

export interface Assumption {
  readonly id: string;
  readonly text: string;
  readonly value: string;
}

export interface AssessmentResult {
  readonly summary: Readonly<Record<string, Cell>>;
  readonly tco: Readonly<Record<string, Cell>>;
  readonly servers: ReadonlyArray<Readonly<Record<string, Cell | readonly string[]>>>;
  // Absent in results stored before the pilot estimate defaults: the UI then shows nothing.
  readonly serviceSummary?: ServiceSummary;
  readonly licences?: readonly LicenceLine[];
  readonly assumptions?: readonly Assumption[];
}

export type AssessmentState =
  | { readonly status: "PENDING" }
  | { readonly status: "QUEUED" }
  | { readonly status: "COMPLETED"; readonly result: AssessmentResult | null }
  | { readonly status: "REJECTED" }
  | { readonly status: "INVALID"; readonly errors: readonly string[] }
  | { readonly status: "FAILED" }
  | { readonly status: "EXPIRED" };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function assessmentPath(assessmentId: string, suffix = ""): string {
  if (!UUID.test(assessmentId)) throw new Error("invalid assessment id");
  return `/assessments/${assessmentId}${suffix}`;
}

export function parseUploadTicket(
  body: unknown,
  config: AppConfig,
  contentType: UploadContentType,
): UploadTicket {
  if (!isRecord(body) || !isRecord(body.upload)) throw new UnexpectedResponseError("upload-url");
  const { assessment_id: assessmentId, expires_in: expiresIn } = body;
  const { url, fields } = body.upload;
  if (typeof assessmentId !== "string" || !UUID.test(assessmentId)) {
    throw new UnexpectedResponseError("upload-url");
  }
  if (typeof expiresIn !== "number" || !Number.isInteger(expiresIn) || expiresIn < 1 || expiresIn > 900) {
    throw new UnexpectedResponseError("upload-url");
  }
  // The file goes only to the configured uploads bucket origin (also the CSP connect-src entry).
  if (typeof url !== "string") throw new UnexpectedResponseError("upload-url");
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new UnexpectedResponseError("upload-url");
  }
  if (
    parsed.origin !== config.uploadOrigin ||
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.pathname !== "/" ||
    parsed.search ||
    parsed.hash
  ) {
    throw new UnexpectedResponseError("upload-url");
  }
  if (!isRecord(fields)) throw new UnexpectedResponseError("upload-url");
  const entries = Object.entries(fields);
  if (entries.length === 0 || entries.length > MAX_FORM_FIELDS) {
    throw new UnexpectedResponseError("upload-url");
  }
  const checked: Array<readonly [string, string]> = [];
  for (const [name, value] of entries) {
    if (!FIELD_NAME.test(name) || name.toLowerCase() === "file") {
      throw new UnexpectedResponseError("upload-url");
    }
    if (typeof value !== "string" || value.length > MAX_FIELD_LENGTH) {
      throw new UnexpectedResponseError("upload-url");
    }
    checked.push([name, value]);
  }
  // The signed policy fixes the Content-Type; the file must be sent with exactly that type.
  if (fields["Content-Type"] !== contentType) throw new UnexpectedResponseError("upload-url");
  const key = fields.key;
  if (typeof key !== "string" || !key.startsWith("incoming/")) {
    throw new UnexpectedResponseError("upload-url");
  }
  return { assessmentId, url: parsed.toString(), fields: checked, expiresIn };
}

export async function requestUpload(
  config: AppConfig,
  file: { readonly fileName: string; readonly size: number; readonly contentType: UploadContentType },
): Promise<UploadTicket> {
  const response = await apiRequest(config, {
    method: "POST",
    path: "/assessments/upload-url",
    body: { file_name: file.fileName, size: file.size, content_type: file.contentType },
  });
  return parseUploadTicket(response.body, config, file.contentType);
}

/**
 * Send the file to S3 with the pre-signed POST form: the signed fields first, the file last
 * (S3 ignores fields after the file). The Blob is re-typed to the exact signed Content-Type.
 * No Authorization header and no credentials: the ID token never leaves for S3.
 */
export async function uploadFile(
  ticket: UploadTicket,
  file: Blob,
  contentType: UploadContentType,
  fetchImpl: typeof fetch = (...args) => window.fetch(...args),
): Promise<void> {
  const form = new FormData();
  for (const [name, value] of ticket.fields) form.append(name, value);
  form.append("file", new Blob([file], { type: contentType }));
  const response = await fetchImpl(ticket.url, {
    method: "POST",
    body: form,
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    mode: "cors",
  });
  if (response.status !== 204 && response.status !== 201 && response.status !== 200) {
    throw new UploadFailedError(response.status);
  }
}

function cell(value: unknown): Cell {
  if (value === null) return null;
  if (typeof value === "string") return value.length > 512 ? `${value.slice(0, 512)}…` : value;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "boolean") return value;
  return null;
}

function flatRecord(value: unknown, where: string): Record<string, Cell> {
  if (!isRecord(value)) throw new UnexpectedResponseError(where);
  const out: Record<string, Cell> = {};
  for (const [key, inner] of Object.entries(value)) out[key] = cell(inner);
  return out;
}

const MAX_BLOCK_ITEMS = 32;

function items(value: unknown): Record<string, unknown>[] | undefined {
  if (!Array.isArray(value) || value.length > MAX_BLOCK_ITEMS) return undefined;
  return value.every(isRecord) ? (value as Record<string, unknown>[]) : undefined;
}

function str(value: unknown): string {
  return typeof value === "string" ? (value.length > 1024 ? `${value.slice(0, 1024)}…` : value) : "";
}

/** The optional blocks; a block that is missing or malformed is left out, never shown half. */
function parseBlocks(body: Record<string, unknown>): Partial<AssessmentResult> {
  const out: { -readonly [K in keyof AssessmentResult]?: AssessmentResult[K] } = {};
  const summary = body.service_summary;
  const lines = isRecord(summary) ? items(summary.lines) : undefined;
  if (isRecord(summary) && lines) {
    out.serviceSummary = {
      totalMonthly: cell(summary.total_monthly),
      lines: lines.map((l) => ({
        id: str(l.id),
        service: str(l.service),
        servers: cell(l.servers),
        monthly: cell(l.monthly),
      })),
    };
  }
  const licences = isRecord(body.licences_not_included)
    ? items(body.licences_not_included.by_kind)
    : undefined;
  if (licences) {
    out.licences = licences.map((l) => ({ id: str(l.id), label: str(l.label), servers: cell(l.servers) }));
  }
  const assumptions = items(body.assumptions);
  if (assumptions) {
    out.assumptions = assumptions.map((a) => ({ id: str(a.id), text: str(a.text), value: str(a.value) }));
  }
  return out;
}

function parseResult(body: Record<string, unknown>): AssessmentResult | null {
  if (!("tco" in body) && !("servers" in body)) return null;
  const tco = flatRecord(body.tco, "result");
  // Rule 13, again on this side: no figure is shown unless it came from the real price list.
  if (tco.customer_presentable !== true || tco.pricing_source !== AWS_PRICE_LIST_SOURCE) {
    throw new UnexpectedResponseError("result");
  }
  if (!Array.isArray(body.servers)) throw new UnexpectedResponseError("result");
  const servers = body.servers.map((server) => {
    if (!isRecord(server)) throw new UnexpectedResponseError("result");
    const row: Record<string, Cell | readonly string[]> = {};
    for (const [key, inner] of Object.entries(server)) {
      row[key] = Array.isArray(inner)
        ? inner.filter((n): n is string => typeof n === "string").slice(0, 20)
        : cell(inner);
    }
    return row;
  });
  return { summary: flatRecord(body.summary ?? {}, "result"), tco, servers, ...parseBlocks(body) };
}

export function parseState(body: unknown): AssessmentState {
  if (!isRecord(body)) throw new UnexpectedResponseError("assessment");
  switch (body.status) {
    case "PENDING":
    case "QUEUED":
    case "REJECTED":
    case "FAILED":
    case "EXPIRED":
      return { status: body.status };
    case "INVALID": {
      const errors = Array.isArray(body.errors)
        ? body.errors.filter((e): e is string => typeof e === "string").slice(0, MAX_ERROR_CODES)
        : [];
      return { status: "INVALID", errors };
    }
    case "COMPLETED":
      return { status: "COMPLETED", result: parseResult(body) };
    default:
      throw new UnexpectedResponseError("assessment");
  }
}

export async function startAssessment(
  config: AppConfig,
  assessmentId: string,
  currentMonthlyCost: string,
): Promise<AssessmentState> {
  const response = await apiRequest(config, {
    method: "POST",
    path: assessmentPath(assessmentId, "/start"),
    body: { current_monthly_cost: currentMonthlyCost },
  });
  return parseState(response.body);
}

export async function getAssessment(
  config: AppConfig,
  assessmentId: string,
): Promise<AssessmentState> {
  const response = await apiRequest(config, { method: "GET", path: assessmentPath(assessmentId) });
  return parseState(response.body);
}

/** Delete an assessment and its stored files. Resolves only on the exact success answer. */
export async function deleteAssessment(config: AppConfig, assessmentId: string): Promise<void> {
  const response = await apiRequest(config, { method: "DELETE", path: assessmentPath(assessmentId) });
  const body = response.body;
  if (!isRecord(body) || body.assessment_id !== assessmentId || body.deleted !== true) {
    throw new UnexpectedResponseError("delete");
  }
}
