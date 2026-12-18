/**
 * The signed-in session, held in module memory only.
 *
 * Tokens are never written to localStorage, sessionStorage, cookies or IndexedDB. A reload
 * or a new tab signs in again through the Cognito managed login (which keeps its own session),
 * so a script that runs later cannot read a token out of storage. Only the ID token is kept:
 * the API authorizer needs it (CLAUDE.md rule 1), and the access and refresh tokens are dropped
 * as soon as the code exchange returns, so an expired session ends with a new sign-in.
 */

export interface Session {
  readonly idToken: string;
  /** Expiry of the ID token, epoch seconds, from its `exp` claim. */
  readonly expiresAt: number;
  /** Display only. Never used for any authorisation decision. */
  readonly email: string | null;
}

/** Treat a token as expired this many seconds early, so a request does not race the expiry. */
export const EXPIRY_SKEW_SECONDS = 60;

let current: Session | null = null;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

export function setSession(session: Session): void {
  current = Object.freeze({ ...session });
  notify();
}

export function clearSession(): void {
  if (current === null) return;
  current = null;
  notify();
}

/** The session if its ID token is still valid now, otherwise null (and the session is dropped). */
export function getSession(nowSeconds: number = Date.now() / 1000): Session | null {
  if (current !== null && current.expiresAt - EXPIRY_SKEW_SECONDS <= nowSeconds) {
    clearSession();
  }
  return current;
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
