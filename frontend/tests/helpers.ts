import { act } from "react";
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

/** An invented account. Setting it turns the page for connecting an account on. */
export const READER_ROLE_ARN = "arn:aws:iam::111122223333:role/migrateiq-account-reader-dev";

/** Values that must never become part of a policy. */
export const BAD_ROLE_ARNS = [
  "",
  "*",
  ` ${READER_ROLE_ARN}`,
  `${READER_ROLE_ARN}\n`,
  `${READER_ROLE_ARN}","*`,
  `${READER_ROLE_ARN}/x`,
  "arn:aws:iam::111122223333:root",
  "arn:aws:iam::11112222333:role/migrateiq-account-reader-dev",
  "arn:aws:iam::1111222233334:role/migrateiq-account-reader-dev",
  "arn:aws:iam::*:role/migrateiq-account-reader-dev",
  "arn:aws-cn:iam::111122223333:role/migrateiq-account-reader-dev",
  "arn:aws:iam::111122223333:user/migrateiq-account-reader-dev",
  "arn:aws:iam::111122223333:role/migrateiq-account-reader-",
  "arn:aws:iam::111122223333:role/migrateiq-account-reader-Dev",
  "arn:aws:iam::111122223333:role/migrateiq-account-reader-*",
  "arn:aws:iam::111122223333:role/path/migrateiq-account-reader-dev",
  "arn:aws:iam::111122223333:role/other",
  // Longer than the 64 characters of a role name.
  `arn:aws:iam::111122223333:role/migrateiq-account-reader-${"a".repeat(40)}`,
];

/** An invented account and address. Setting them turns the page for connecting Azure on. */
export const AZURE_READER = {
  issuer: "https://0a1b2c3d-1111-4222-8333-444455556666.tokens.sts.global.api.aws",
  roleArn: "arn:aws:iam::111122223333:role/migrateiq-azure-reader-dev",
} as const;

/** Values that must never get into the commands that a customer runs as Owner. */
export const BAD_ISSUERS = [
  "",
  "http://issuer.example.com",
  "https://issuer",
  "https://issuer.example.com/",
  "https://issuer.example.com/path",
  "https://issuer.example.com:8443",
  "https://user@issuer.example.com",
  "https://Issuer.example.com",
  "https://issuer.example.com\n",
  " https://issuer.example.com",
  "https://issuer.example.com'",
  "https://issuer.example.com';id;'",
  "https://$(id).example.com",
  "https://`id`.example.com",
  "https://issuer.example.com?x=$HOME",
  `https://${"a".repeat(250)}.com`,
];
export const BAD_AZURE_ROLE_ARNS = [
  // One name is 2 characters shorter, so the one that is too long needs more.
  ...BAD_ROLE_ARNS.map((arn) => arn.replaceAll("account-reader", "azure-reader").replace(/a{40}$/, "a".repeat(42))),
  READER_ROLE_ARN,
  `${AZURE_READER.roleArn}'`,
  `${AZURE_READER.roleArn}$(id)`,
  `${AZURE_READER.roleArn}';id;'`,
  `${AZURE_READER.roleArn}\nid`,
];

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

/** Choose an option of a select, as a user does. */
export function choose(select: HTMLSelectElement, value: string): void {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set?.call(select, value);
  act(() => void select.dispatchEvent(new Event("change", { bubbles: true })));
}

/** The distinct AWS region codes a page names. Mumbai is ap-south-1, so the city must go with it. */
export function regionsNamed(view: HTMLElement): string[] {
  const page = view.textContent ?? "";
  const regions = new Set(page.match(/\b[a-z]{2}-(?:north|south|east|west|central)[a-z]*-\d\b/g) ?? []);
  if (page.includes("Mumbai")) regions.add("ap-south-1");
  return [...regions];
}
