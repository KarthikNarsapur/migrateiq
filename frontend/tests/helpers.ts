import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { loadConfig, type AppConfig } from "../src/config";

export const VALID_ENV = {
  VITE_API_BASE_URL: "https://abc123defg.execute-api.ap-south-1.amazonaws.com/dev",
  VITE_COGNITO_DOMAIN: "https://example-dev.auth.ap-south-1.amazoncognito.com",
  VITE_COGNITO_CLIENT_ID: "exampleclientid0000000000",
  VITE_COGNITO_USER_POOL_ID: "ap-south-1_EXAMPLE00",
  VITE_AWS_REGION: "ap-south-1",
  VITE_REDIRECT_URI: "https://d1234example.cloudfront.net/auth/callback",
  VITE_UPLOAD_ORIGIN: "https://example-uploads.s3.ap-south-1.amazonaws.com",
  VITE_REPORTS_ORIGIN: "https://example-reports.s3.ap-south-1.amazonaws.com",
} as const;

export function testConfig(): AppConfig {
  return loadConfig(VALID_ENV);
}

function b64url(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

/** A dummy, built at runtime so no token-shaped literal is committed. Signatures are verified by API Gateway, not here. */
export function makeIdToken(claims: Record<string, unknown>, header: Record<string, unknown> = {}): string {
  return `${b64url({ alg: "RS256", kid: "test", ...header })}.${b64url(claims)}.${Buffer.from("signature").toString("base64url")}`;
}

export function idClaims(config: AppConfig, nonce: string, nowSeconds: number, extra: Record<string, unknown> = {}) {
  return {
    iss: config.issuer,
    aud: config.clientId,
    token_use: "id",
    nonce,
    iat: nowSeconds,
    exp: nowSeconds + 1800,
    email: "user@example.com",
    ...extra,
  };
}

export class MemoryStorage {
  readonly items = new Map<string, string>();
  getItem(key: string): string | null {
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.items.set(key, value);
  }
  removeItem(key: string): void {
    this.items.delete(key);
  }
}

export function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** A base64 S3 POST policy placeholder, built at runtime. */
export function fakePolicy(): string {
  return Buffer.from(JSON.stringify({ expiration: "" })).toString("base64");
}

/** The requests a page made, without the list that the tracker asks for once at the start of a session. */
export function pageRequests(calls: ReadonlyArray<readonly unknown[]>): string[] {
  const list = `${testConfig().apiBaseUrl}/assessments`;
  return calls.map(([url]) => String(url)).filter((url) => url !== list);
}

/** The region every price in the backend's snapshot is for. */
export function priceSnapshotRegion(): string {
  const path = resolve(import.meta.dirname, "../../backend/src/migrateiq/core/price_snapshot.json");
  return (JSON.parse(readFileSync(path, "utf8")) as { region: string }).region;
}

/** The distinct AWS region codes a page names. Mumbai is ap-south-1, so the city must go with it. */
export function regionsNamed(view: HTMLElement): string[] {
  const page = view.textContent ?? "";
  const regions = new Set(page.match(/\b[a-z]{2}-(?:north|south|east|west|central)[a-z]*-\d\b/g) ?? []);
  if (page.includes("Mumbai")) regions.add("ap-south-1");
  return [...regions];
}
