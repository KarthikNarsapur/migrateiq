/**
 * Finish the managed login redirect without leaving the authorization code in the address bar.
 *
 * The callback URL is captured, then the address bar and history entry are replaced with "/"
 * before the code exchange starts, so the code is never in history, never in a Referer header
 * (index.html also sets no-referrer) and never visible to anything that reads location while
 * the exchange runs. After the exchange the app moves to the remembered return path.
 */

import type { AppConfig } from "../config";
import { SignInError, completeSignIn, resumeSignIn } from "./oauth";

export interface CallbackDeps {
  readonly href: string;
  readonly replaceUrl: (path: string) => void;
  readonly complete: (config: AppConfig, callbackUrl: string) => Promise<string>;
}

/** Returns the sign-in error, or null when the session is now set. */
export async function finishRedirect(
  config: AppConfig,
  deps: CallbackDeps = {
    href: window.location.href,
    replaceUrl: (path) => window.history.replaceState(null, "", path),
    complete: (c, url) => completeSignIn(c, url),
  },
): Promise<unknown> {
  const callbackUrl = deps.href;
  deps.replaceUrl("/");
  try {
    deps.replaceUrl(await deps.complete(config, callbackUrl));
    return null;
  } catch (error) {
    return error;
  }
}

/**
 * What to do about sign-in before the app is shown: finish a redirect, or leave for the managed
 * login when a page behind the sign-in was opened. A redirect that came back after the time limit
 * starts again for the same page; each start has its own limit, so that cannot loop.
 */
export async function openSession(
  config: AppConfig,
  callbackHref: string | null,
  path: string,
  finish: typeof finishRedirect = finishRedirect,
  resume: (config: AppConfig, path: string) => Promise<boolean> = resumeSignIn,
): Promise<{ readonly leaving: boolean; readonly error: unknown }> {
  let error: unknown = null;
  let page: string | null = path;
  if (callbackHref !== null) {
    error = await finish(config, {
      href: callbackHref,
      replaceUrl: (next) => window.history.replaceState(null, "", next),
      complete: completeSignIn,
    });
    page = error instanceof SignInError ? error.restartAt : null;
  }
  try {
    return { leaving: page !== null && (await resume(config, page)), error };
  } catch (failure) {
    return { leaving: false, error: failure };
  }
}
