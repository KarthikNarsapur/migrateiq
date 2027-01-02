/**
 * The assessment API contract (backend/src/migrateiq/handlers and services, docs/assessment-flow.md):
 *
 *   POST /assessments/upload-url        {file_name, size, content_type}, and source: "azure" or "gcp" for
 *                                       the file of such an estate (docs/azure-assessment-api.md,
 *                                       docs/gcp-assessment-api.md)
 *        -> 200 {assessment_id, upload: {url, fields}, expires_in}   (pre-signed S3 POST form)
 *   POST /assessments/{id}/start        {current_monthly_cost: "1234.56", region: "eu-west-1"}
 *                                       or {} or {move: {...}} for the file of an AWS account
 *                                       (docs/aws-assessment-api.md), or {target_region: "ap-south-1"}
 *                                       or {} for the file of an Azure or Google Cloud estate
 *        -> 202 {status: "PENDING"}            scan not finished: call start again later
 *        -> 202 {status: "QUEUED", assessment_id}
 *        -> 202 {status: "READING"}            a connected account that is still being read; GET says it too
 *        -> 200 terminal state                  COMPLETED / REJECTED / INVALID / FAILED / EXPIRED
 *        -> 503 no real price source yet, or the queue is unavailable (Retry-After)
 *   GET  /assessments/{id}
 *        -> 200 {status: "PENDING" | "QUEUED" | ...} or the full COMPLETED result
 *        -> 200 {status: "FAILED", code}       code only when the reading of a connected account failed
 *        -> 404 unknown or another tenant's assessment (indistinguishable on purpose)
 *        -> 410 the result expired;  503 the result is not customer presentable (rule 13)
 *   GET  /assessments
 *        -> 200 {window_days: 7, truncated, assessments: [{assessment_id, file_name, created_at,
 *               status, servers_total, kind, connected}]}   newest first, at most 200; no cost figures
 *   DELETE /assessments/{id}
 *        -> 200 {assessment_id, deleted: true}   item, upload, result and reports removed
 *        -> 404 unknown or another tenant's assessment (indistinguishable on purpose)
 *        -> 409 still running (being read, queued, or its upload form is still valid), or it changed
 *               during the delete: try again later
 *
 * Every response is validated here before the UI sees it. Unknown shapes are treated as errors.
 */

import type { AppConfig } from "../config";
import type { UploadContentType } from "../upload/guard";
import { parseAwsAccount, type AwsAccount } from "./awsAccount";
import { parseAzureEstate, type AzureEstate } from "./azureEstate";
import { isRecord, isUtcTimestamp } from "./check";
import { apiRequest } from "./client";
import { parseGcpEstate, type GcpEstate } from "./gcpEstate";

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

/** What a server list assessment is started with. */
export interface ServerListStart {
  readonly currentMonthlyCost: string;
  /** The code of the AWS Region whose prices are used. */
  readonly region: string;
}

/** The file of an AWS account, with a move to compare as well. `move` is sent as it is. */
export interface AwsMoveStart {
  readonly move: {
    readonly target_region: string;
    readonly account: "same" | "other";
    /** A whole number, 0 to 365. */
    readonly both_sides_days: number;
    /** Left out: every Region with resources. */
    readonly source_regions?: readonly string[];
  };
}

/** The file of an Azure or Google Cloud estate, with the AWS Region to move to. */
export interface EstateStart {
  readonly targetRegion: string;
}

/**
 * What an assessment is started with. The first start decides; a repeat with other values is no error.
 * The file of an AWS account needs no answers from the user. For that of an estate, `stored_region`
 * means the Region that the service has stored.
 */
export type StartInput = ServerListStart | "aws_account" | AwsMoveStart | "stored_region" | EstateStart;

function startBody(input: StartInput): Record<string, unknown> {
  if (typeof input === "string") return {};
  if ("move" in input) return { move: input.move };
  if ("targetRegion" in input) return { target_region: input.targetRegion };
  return { current_monthly_cost: input.currentMonthlyCost, region: input.region };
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

export interface PricingRegion {
  readonly code: string;
  readonly name: string;
}

export interface AssessmentResult {
  readonly kind?: undefined;
  readonly summary: Readonly<Record<string, Cell>>;
  readonly tco: Readonly<Record<string, Cell>>;
  readonly servers: ReadonlyArray<Readonly<Record<string, Cell | readonly string[]>>>;
  // Absent in results stored before the pilot estimate defaults: the UI then shows nothing.
  readonly serviceSummary?: ServiceSummary;
  /** Absent in results stored before the Region was a choice. */
  readonly pricingRegion?: PricingRegion;
  readonly licences?: readonly LicenceLine[];
  readonly assumptions?: readonly Assumption[];
}

export type AssessmentState =
  | { readonly status: "READING" }
  | { readonly status: "PENDING" }
  | { readonly status: "QUEUED" }
  | { readonly status: "COMPLETED"; readonly result: AssessmentResult | AwsAccount | AzureEstate | GcpEstate | null }
  | { readonly status: "REJECTED" }
  | { readonly status: "INVALID"; readonly errors: readonly string[] }
  /** `code`: why a connected account was not read. Not checked against the known ones: never show it. */
  | { readonly status: "FAILED"; readonly code?: string }
  | { readonly status: "EXPIRED" };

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

export interface UploadDetails {
  readonly fileName: string;
  readonly size: number;
  readonly contentType: UploadContentType;
  /** Only for the file of the Azure or the Google Cloud script. */
  readonly source?: "azure" | "gcp";
}

export async function requestUpload(
  config: AppConfig,
  file: UploadDetails,
  signal?: AbortSignal,
): Promise<UploadTicket> {
  const response = await apiRequest(config, {
    method: "POST",
    path: "/assessments/upload-url",
    body: { file_name: file.fileName, size: file.size, content_type: file.contentType, ...(file.source && { source: file.source }) },
    ...(signal && { signal }),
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
  signal?: AbortSignal,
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
    ...(signal && { signal }),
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
  const region = body.pricing_region;
  if (isRecord(region) && str(region.code) !== "" && str(region.name) !== "") {
    out.pricingRegion = { code: str(region.code), name: str(region.name) };
  }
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

function parseResult(body: Record<string, unknown>): AssessmentResult | AwsAccount | AzureEstate | GcpEstate | null {
  if (body.kind !== undefined) {
    const found =
      body.kind === "aws_account"
        ? parseAwsAccount(body.aws, body.reports)
        : body.kind === "azure_estate"
          ? parseAzureEstate(body.azure, body.reports)
          : body.kind === "gcp_estate"
            ? parseGcpEstate(body)
            : null;
    if (found === null) throw new UnexpectedResponseError("result");
    return found;
  }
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
    case "READING":
    case "PENDING":
    case "QUEUED":
    case "REJECTED":
    case "EXPIRED":
      return { status: body.status };
    case "FAILED":
      return { status: "FAILED", ...(typeof body.code === "string" && { code: body.code }) };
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
  input: StartInput,
  signal?: AbortSignal,
): Promise<AssessmentState> {
  const response = await apiRequest(config, {
    method: "POST",
    path: assessmentPath(assessmentId, "/start"),
    body: startBody(input),
    ...(signal && { signal }),
  });
  return parseState(response.body);
}

export async function getAssessment(
  config: AppConfig,
  assessmentId: string,
  signal?: AbortSignal,
): Promise<AssessmentState> {
  const response = await apiRequest(config, {
    method: "GET",
    path: assessmentPath(assessmentId),
    ...(signal && { signal }),
  });
  return parseState(response.body);
}

export const HISTORY_DAYS = 7;
const MAX_HISTORY_ROWS = 200;
const MAX_FILE_NAME_LENGTH = 255;
const STATUSES: ReadonlySet<unknown> = new Set<AssessmentState["status"]>([
  "READING",
  "PENDING",
  "QUEUED",
  "COMPLETED",
  "REJECTED",
  "INVALID",
  "FAILED",
  "EXPIRED",
]);

export interface HistoryRow {
  readonly assessmentId: string;
  /** Chosen by the customer, the name of the file or of the connection: render as text only. */
  readonly fileName: string;
  /** UTC, exactly YYYY-MM-DDTHH:MM:SSZ. */
  readonly createdAt: string;
  readonly status: AssessmentState["status"];
  /** Null when not known. */
  readonly serversTotal: number | null;
  readonly kind: "servers" | "aws_account" | "azure_estate" | "gcp_estate";
  /** Read through a connection, not from an uploaded file. */
  readonly connected: boolean;
}

export interface History {
  readonly rows: readonly HistoryRow[];
  /** The list may be incomplete, and newer assessments may be among the missing ones. */
  readonly truncated: boolean;
  /** Rows left out because they were malformed. */
  readonly skipped: number;
}

function historyRow(value: unknown): HistoryRow | null {
  if (!isRecord(value)) return null;
  const { assessment_id: id, file_name: name, created_at: createdAt, status, servers_total: servers } = value;
  // Not there: a backend from before accounts could be connected.
  const connected = value.connected === undefined ? false : value.connected;
  // A backend from before AWS account assessments does not say it, and has server lists only.
  const { kind = "servers" } = value;
  if (typeof id !== "string" || !UUID.test(id) || !isUtcTimestamp(createdAt) || !STATUSES.has(status)) return null;
  if (kind !== "servers" && kind !== "aws_account" && kind !== "azure_estate" && kind !== "gcp_estate") return null;
  if (typeof connected !== "boolean" || (connected && kind === "servers") || (status === "READING" && !connected)) return null;
  // Counted in code points, as the backend does.
  if (typeof name !== "string" || name === "" || [...name].length > MAX_FILE_NAME_LENGTH) return null;
  if (servers !== null) {
    if (typeof servers !== "number" || !Number.isSafeInteger(servers) || servers < 0) return null;
    if (status !== "COMPLETED") return null;
  }
  return {
    assessmentId: id,
    fileName: name,
    createdAt,
    status: status as AssessmentState["status"],
    serversTotal: servers,
    kind,
    connected,
  };
}

/**
 * One malformed row is left out and counted, so that it cannot hide the other assessments and the
 * page can still say that something is missing. A wrong envelope, or a list without a single good
 * row, means that the answer is not the one expected, and fails as a whole: it must not look like
 * an empty history.
 */
export function parseHistory(body: unknown): History {
  if (
    !isRecord(body) ||
    body.window_days !== HISTORY_DAYS ||
    typeof body.truncated !== "boolean" ||
    !Array.isArray(body.assessments)
  ) {
    throw new UnexpectedResponseError("history");
  }
  const received = body.assessments.slice(0, MAX_HISTORY_ROWS);
  const rows = new Map<string, HistoryRow>();
  for (const value of received) {
    const row = historyRow(value);
    if (row !== null && !rows.has(row.assessmentId)) rows.set(row.assessmentId, row);
  }
  if (received.length > 0 && rows.size === 0) throw new UnexpectedResponseError("history");
  return {
    rows: [...rows.values()],
    truncated: body.truncated || body.assessments.length > MAX_HISTORY_ROWS,
    skipped: received.length - rows.size,
  };
}

/** The assessments of the last HISTORY_DAYS days, newest first. */
export async function listAssessments(config: AppConfig, signal: AbortSignal): Promise<History> {
  const response = await apiRequest(config, { method: "GET", path: "/assessments", signal });
  return parseHistory(response.body);
}

/** Delete an assessment and its stored files. Resolves only on the exact success answer. */
export async function deleteAssessment(config: AppConfig, assessmentId: string): Promise<void> {
  const response = await apiRequest(config, { method: "DELETE", path: assessmentPath(assessmentId) });
  const body = response.body;
  if (!isRecord(body) || body.assessment_id !== assessmentId || body.deleted !== true) {
    throw new UnexpectedResponseError("delete");
  }
}
