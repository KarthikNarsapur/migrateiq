/**
 * Sign-in through the Cognito managed login: OAuth 2.0 authorization code flow with PKCE (S256),
 * a `state` bound to this tab, and an OpenID Connect `nonce` checked in the ID token.
 *
 * The user pool enforces MFA (mfa_configuration = ON), so the managed login asks for the TOTP
 * code; the app never sees a password or an MFA code.
 *
 * The redirect round trip leaves this page, so the verifier, state and nonce have to survive it.
 * They are kept in sessionStorage (this tab only, gone when the tab closes) under one key, read
 * once and removed before the code is exchanged. They are single-use values that are worthless
 * without the authorization code Cognito sends back to the registered redirect URI. Tokens are
 * never put in sessionStorage or any other storage: see tokenStore.ts.
 */

import type { AppConfig } from "../config";
import { checkIdToken } from "./idToken";
import { codeChallengeS256, createCodeVerifier, isValidCodeVerifier, randomToken } from "./pkce";
import { parseRoute, pathFor } from "../router";
import { clearSession, setSession } from "./tokenStore";

export const PENDING_KEY = "migrateiq.oauth.pending";
const PENDING_MAX_AGE_MS = 10 * 60 * 1000;
const STATE = /^[A-Za-z0-9_-]{43}$/;
const CODE = /^[A-Za-z0-9._~-]{1,1024}$/;
const MAX_TOKEN_RESPONSE_BYTES = 64 * 1024;

export const SCOPES = "openid email";

interface PendingSignIn {
  state: string;
  nonce: string;
  verifier: string;
  returnTo: string;
  createdAt: number;
}

export class SignInError extends Error {
  /** `restartAt`: the page to sign in for again. Only when nothing but the time limit was wrong. */
  constructor(readonly reason: string, readonly restartAt: string | null = null) {
    super(`Sign-in failed: ${reason}`);
    this.name = "SignInError";
  }
}

export interface AuthDeps {
  readonly fetch: typeof fetch;
  readonly storage: Pick<Storage, "getItem" | "setItem" | "removeItem">;
  readonly navigate: (url: string) => void;
  readonly now: () => number;
}

function defaultDeps(replace = false): AuthDeps {
  return {
    fetch: (...args) => window.fetch(...args),
    storage: window.sessionStorage,
    navigate: (url) => (replace ? window.location.replace(url) : window.location.assign(url)),
    now: () => Date.now(),
  };
}

/**
 * The path the app may return to after sign-in: exactly the path of one of its own pages
 * (router.ts), otherwise the start page.
 */
export function safeReturnPath(path: string): string {
  return pathFor(parseRoute(path)) === path ? path : "/";
}

/** Cognito managed login endpoints: the sign-in page and the sign-up page take the same query. */
type Entry = "/oauth2/authorize" | "/signup";

async function beginFlow(
  entry: Entry,
  config: AppConfig,
  returnTo: string,
  deps: AuthDeps,
): Promise<string> {
  const pending: PendingSignIn = {
    state: randomToken(32),
    nonce: randomToken(32),
    verifier: createCodeVerifier(),
    returnTo: safeReturnPath(returnTo),
    createdAt: deps.now(),
  };
  const challenge = await codeChallengeS256(pending.verifier);
  deps.storage.setItem(PENDING_KEY, JSON.stringify(pending));

  const url = new URL(entry, config.cognitoDomain);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    scope: SCOPES,
    state: pending.state,
    nonce: pending.nonce,
    code_challenge: challenge,
    code_challenge_method: "S256",
  }).toString();
  deps.navigate(url.toString());
  return url.toString();
}

/** Build the authorize URL, remember the one-time values for this tab, and leave for Cognito. */
export function beginSignIn(
  config: AppConfig,
  returnTo: string,
  deps: AuthDeps = defaultDeps(),
): Promise<string> {
  return beginFlow("/oauth2/authorize", config, returnTo, deps);
}

/**
 * A page behind the sign-in was opened or reloaded without a session: go to the managed login at
 * once, and come back to that page. While Cognito's own session lasts, it does not ask again.
 * Returns false, and does nothing, on the public start page, where a failed sign-in and a sign-out
 * also end, so this cannot loop. It replaces the history entry, so that Back does not lead here.
 */
export async function resumeSignIn(
  config: AppConfig,
  path: string,
  deps: AuthDeps = defaultDeps(true),
): Promise<boolean> {
  const returnTo = safeReturnPath(path);
  if (returnTo === "/") return false;
  await beginSignIn(config, returnTo, deps);
  return true;
}

/**
 * Same as beginSignIn (PKCE, state, nonce, redirect URI, ID token only) but opens the managed
 * login sign-up page. After sign-up the user is sent through the same authorization code flow
 * and returns to the same callback, so completeSignIn handles both.
 */
export function beginSignUp(
  config: AppConfig,
  returnTo: string,
  deps: AuthDeps = defaultDeps(),
): Promise<string> {
  return beginFlow("/signup", config, returnTo, deps);
}

function takePending(deps: AuthDeps): PendingSignIn {
  const raw = deps.storage.getItem(PENDING_KEY);
  // Single use: removed before anything else, whatever happens next.
  deps.storage.removeItem(PENDING_KEY);
  if (raw === null || raw.length > 2048) throw new SignInError("no_pending_sign_in");
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new SignInError("no_pending_sign_in");
  }
  if (typeof parsed !== "object" || parsed === null) throw new SignInError("no_pending_sign_in");
  const p = parsed as Record<string, unknown>;
  if (
    typeof p.state !== "string" ||
    !STATE.test(p.state) ||
    typeof p.nonce !== "string" ||
    !STATE.test(p.nonce) ||
    typeof p.verifier !== "string" ||
    !isValidCodeVerifier(p.verifier) ||
    typeof p.returnTo !== "string" ||
    typeof p.createdAt !== "number"
  ) {
    throw new SignInError("no_pending_sign_in");
  }
  return {
    state: p.state,
    nonce: p.nonce,
    verifier: p.verifier,
    returnTo: safeReturnPath(p.returnTo),
    createdAt: p.createdAt,
  };
}

async function readLimitedJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text.length > MAX_TOKEN_RESPONSE_BYTES) throw new SignInError("token_response_too_large");
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new SignInError("token_response_invalid");
  }
}

/**
 * Finish the redirect: check `state`, exchange the code with the PKCE verifier, check the ID
 * token's claims (including the nonce) and keep only the ID token, in memory.
 * Returns the path to show next.
 */
export async function completeSignIn(
  config: AppConfig,
  callbackUrl: string,
  deps: AuthDeps = defaultDeps(),
): Promise<string> {
  const pending = takePending(deps);
  const params = new URL(callbackUrl).searchParams;
  const state = params.get("state");
  if (state === null || state !== pending.state) throw new SignInError("state_mismatch");
  const age = deps.now() - pending.createdAt;
  if (age < 0) throw new SignInError("sign_in_too_old");
  if (age > PENDING_MAX_AGE_MS) throw new SignInError("sign_in_too_old", pending.returnTo);
  if (params.has("error")) throw new SignInError("authorization_denied");
  const code = params.get("code");
  if (code === null || !CODE.test(code)) throw new SignInError("missing_code");

  const response = await deps.fetch(new URL("/oauth2/token", config.cognitoDomain).toString(), {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: config.clientId,
      code,
      redirect_uri: config.redirectUri,
      code_verifier: pending.verifier,
    }).toString(),
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
  });
  if (!response.ok) throw new SignInError("token_exchange_failed");
  const body = await readLimitedJson(response);
  const idToken =
    typeof body === "object" && body !== null ? (body as Record<string, unknown>).id_token : null;
  if (typeof idToken !== "string") throw new SignInError("no_id_token");

  // The access and refresh tokens in `body` are deliberately not kept anywhere.
  const checked = checkIdToken(
    idToken,
    { issuer: config.issuer, clientId: config.clientId, nonce: pending.nonce },
    deps.now() / 1000,
  );
  setSession({ idToken, expiresAt: checked.expiresAt, email: checked.email });
  return pending.returnTo;
}

/** Forget the session here, then end the Cognito managed login session too. */
export function signOut(config: AppConfig, deps: AuthDeps = defaultDeps()): void {
  clearSession();
  deps.storage.removeItem(PENDING_KEY);
  const url = new URL("/logout", config.cognitoDomain);
  url.search = new URLSearchParams({
    client_id: config.clientId,
    logout_uri: config.logoutUri,
  }).toString();
  deps.navigate(url.toString());
}
