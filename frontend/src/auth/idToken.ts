/**
 * Claim checks on the ID token, for the user experience only.
 *
 * The browser does not verify the signature, and nothing here is a security boundary: API
 * Gateway's Cognito authorizer verifies every token, and the backend reads the tenant from the
 * verified claims (common.auth). These checks stop the app from holding a token that is plainly
 * not ours (wrong issuer or audience, an access token, a replayed response with another nonce,
 * already expired), so the user is sent to sign in again instead of meeting a 401 later.
 */

export interface ExpectedClaims {
  readonly issuer: string;
  readonly clientId: string;
  readonly nonce: string;
}

export interface CheckedIdToken {
  readonly expiresAt: number;
  readonly email: string | null;
}

export class IdTokenError extends Error {
  constructor(readonly reason: string) {
    super(`ID token rejected: ${reason}`);
    this.name = "IdTokenError";
  }
}

const MAX_TOKEN_LENGTH = 16_384;
const SEGMENT = /^[A-Za-z0-9_-]+$/;
const CLOCK_SKEW_SECONDS = 300;

function decodeSegment(segment: string): unknown {
  if (!SEGMENT.test(segment)) throw new IdTokenError("malformed");
  const base64 = segment.replace(/-/g, "+").replace(/_/g, "/");
  const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
  let text: string;
  try {
    const binary = atob(padded);
    const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    return JSON.parse(text) as unknown;
  } catch {
    throw new IdTokenError("malformed");
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function checkIdToken(
  token: string,
  expected: ExpectedClaims,
  nowSeconds: number = Date.now() / 1000,
): CheckedIdToken {
  if (typeof token !== "string" || token.length > MAX_TOKEN_LENGTH) {
    throw new IdTokenError("malformed");
  }
  const parts = token.split(".");
  if (parts.length !== 3 || !parts[2]) throw new IdTokenError("malformed");
  const header = decodeSegment(parts[0] ?? "");
  const claims = decodeSegment(parts[1] ?? "");
  if (!isRecord(header) || !isRecord(claims)) throw new IdTokenError("malformed");
  if (header.alg !== "RS256") throw new IdTokenError("alg");

  if (claims.iss !== expected.issuer) throw new IdTokenError("iss");
  // Cognito ID tokens carry a single audience string: the app client ID.
  if (claims.aud !== expected.clientId) throw new IdTokenError("aud");
  if (claims.token_use !== "id") throw new IdTokenError("token_use");
  if (typeof claims.nonce !== "string" || claims.nonce !== expected.nonce) {
    throw new IdTokenError("nonce");
  }
  const exp = claims.exp;
  if (typeof exp !== "number" || !Number.isFinite(exp) || exp <= nowSeconds) {
    throw new IdTokenError("exp");
  }
  const iat = claims.iat;
  if (typeof iat !== "number" || iat > nowSeconds + CLOCK_SKEW_SECONDS) {
    throw new IdTokenError("iat");
  }
  const email = typeof claims.email === "string" && claims.email.length <= 320 ? claims.email : null;
  return { expiresAt: exp, email };
}
