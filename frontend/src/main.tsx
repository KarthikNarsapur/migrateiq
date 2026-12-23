import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { App } from "./App";
import { loadAppConfig } from "./startup";
import { openSession } from "./auth/callback";
import { CALLBACK_PATH } from "./router";

async function boot(root: HTMLElement): Promise<void> {
  // Take the authorization code out of the address bar before anything else runs, including
  // the configuration fetch. finishRedirect works from the captured URL.
  const callbackHref = window.location.pathname === CALLBACK_PATH ? window.location.href : null;
  if (callbackHref !== null) window.history.replaceState(null, "", "/");

  const config = await loadAppConfig(root, import.meta.env, window.location.origin);
  if (config === null) return;

  const { leaving, error } = await openSession(config, callbackHref, window.location.pathname);
  if (leaving) return;

  createRoot(root).render(
    <StrictMode>
      <App config={config} signInError={error} />
    </StrictMode>,
  );
}

const root = document.getElementById("root");
if (root !== null) void boot(root);
