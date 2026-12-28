/**
 * Calls to the MigrateIQ API. Every call carries the Cognito ID token as the Authorization
 * header (the authorizer is a Cognito user pool authorizer used with ID tokens: CLAUDE.md
 * rule 1). The tenant is never sent: the backend takes it from the verified token only.
 */

import type { AppConfig } from "../config";
import { clearSession, getSession } from "../auth/tokenStore";
import { isRecord } from "./check";

const CORRELATION_ID = /^[A-Za-z0-9-]{8,64}$/;
/** The largest response the app accepts (a 5,000-server result is about 3 MB). */
export const MAX_RESPONSE_BYTES = 6 * 1024 * 1024;

/** A failed call. Only what is listed here is kept; server text is never shown. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly correlationId: string | null,
    readonly retryAfterSeconds: number | null = null,
    /** A 429 of the backend: what the customer may do in an hour or a day is used up. API Gateway's own 429 is not that. */
    readonly limitReached = false,
    /** The backend's own word for the error. Only compared with known ones, never shown. */
    readonly code: string | null = null,
  ) {
    super(`API request failed with status ${status}`);
    this.name = "ApiError";
  }
}

/** The ID token is missing or expired: the user has to sign in again. */
export class SessionExpiredError extends Error {
  constructor() {
    super("The session has expired");
    this.name = "SessionExpiredError";
  }
}

export interface ApiResponse {
  readonly status: number;
  readonly body: unknown;
}

function correlationIdFrom(body: unknown, header: string | null): string | null {
  // Lambda errors: {"error": {"code", "message", "correlation_id"}}.
  // API Gateway errors: {"error": "request_rejected", "correlation_id"}.
  let candidate: unknown = null;
  if (typeof body === "object" && body !== null) {
    const record = body as Record<string, unknown>;
    const error = record.error;
    if (typeof error === "object" && error !== null) {
      candidate = (error as Record<string, unknown>).correlation_id;
    } else {
      candidate = record.correlation_id;
    }
  }
  if (typeof candidate === "string" && CORRELATION_ID.test(candidate)) return candidate;
  if (header !== null && CORRELATION_ID.test(header)) return header;
  return null;
}

function codeFrom(body: unknown): string | null {
  const code = isRecord(body) && isRecord(body.error) ? body.error.code : null;
  return typeof code === "string" && /^[a-z_]{1,64}$/.test(code) ? code : null;
}

function retryAfter(header: string | null): number | null {
  if (header === null || !/^[0-9]{1,4}$/.test(header)) return null;
  return Math.min(Number(header), 60);
}

/** The body as JSON, read in chunks and abandoned as soon as it exceeds MAX_RESPONSE_BYTES. */
export async function readBody(response: Response): Promise<unknown> {
  const declared = Number(response.headers.get("Content-Length") ?? "0");
  if (declared > MAX_RESPONSE_BYTES || response.body === null) {
    await response.body?.cancel();
    return null;
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_RESPONSE_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  if (total === 0) return null;
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)) as unknown;
  } catch {
    return null;
  }
}

export interface RequestOptions {
  readonly method: "GET" | "POST" | "DELETE";
  /** Path below the API base URL, starting with "/". */
  readonly path: string;
  readonly body?: unknown;
  readonly signal?: AbortSignal;
}

export async function apiRequest(
  config: AppConfig,
  options: RequestOptions,
  fetchImpl: typeof fetch = (...args) => window.fetch(...args),
): Promise<ApiResponse> {
  if (!options.path.startsWith("/") || options.path.includes("..") || options.path.includes("//")) {
    throw new Error("invalid API path");
  }
  const session = getSession();
  if (session === null) throw new SessionExpiredError();

  const headers: Record<string, string> = { Authorization: session.idToken };
  const init: RequestInit = {
    method: options.method,
    headers,
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    mode: "cors",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  if (options.signal) init.signal = options.signal;

  const response = await fetchImpl(`${config.apiBaseUrl}${options.path}`, init);
  const body = await readBody(response);
  if (response.status === 401) {
    // The authorizer refused the token (expired, revoked or not an ID token): sign in again. Not when
    // the answer is late and belongs to a session that has already been replaced.
    if (getSession() === session) clearSession();
    throw new SessionExpiredError();
  }
  if (!response.ok) {
    const code = codeFrom(body);
    throw new ApiError(
      response.status,
      correlationIdFrom(body, response.headers.get("X-Correlation-Id")),
      retryAfter(response.headers.get("Retry-After")),
      response.status === 429 && code === "limit_reached",
      code,
    );
  }
  return { status: response.status, body };
}
