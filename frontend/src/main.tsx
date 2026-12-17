import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { App } from "./App";
import { loadAppConfig } from "./startup";
import { finishRedirect } from "./auth/callback";
import { completeSignIn } from "./auth/oauth";
import { CALLBACK_PATH } from "./router";

async function boot(root: HTMLElement): Promise<void> {
  // Take the authorization code out of the address bar before anything else runs, including
  // the configuration fetch. finishRedirect works from the captured URL.
  const callbackHref = window.location.pathname === CALLBACK_PATH ? window.location.href : null;
  if (callbackHref !== null) window.history.replaceState(null, "", "/");

  const config = await loadAppConfig(root, import.meta.env, window.location.origin);
  if (config === null) return;

  const signInError =
    callbackHref === null
      ? null
      : await finishRedirect(config, {
          href: callbackHref,
          replaceUrl: (path) => window.history.replaceState(null, "", path),
          complete: completeSignIn,
        });

  createRoot(root).render(
    <StrictMode>
      <App config={config} signInError={signInError} />
    </StrictMode>,
  );
}

const root = document.getElementById("root");
if (root !== null) void boot(root);
