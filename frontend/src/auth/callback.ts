/**
 * Finish the managed login redirect without leaving the authorization code in the address bar.
 *
 * The callback URL is captured, then the address bar and history entry are replaced with "/"
 * before the code exchange starts, so the code is never in history, never in a Referer header
 * (index.html also sets no-referrer) and never visible to anything that reads location while
 * the exchange runs. After the exchange the app moves to the remembered return path.
 */

import type { AppConfig } from "../config";
import { completeSignIn } from "./oauth";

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
