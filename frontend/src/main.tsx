import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { App } from "./App";
import { ConfigError, loadConfig, type AppConfig } from "./config";
import { completeSignIn } from "./auth/oauth";
import { CALLBACK_PATH } from "./router";

function showConfigError(root: HTMLElement, error: ConfigError): void {
  // Plain DOM text: no React needed to say the build is misconfigured.
  const main = document.createElement("main");
  const heading = document.createElement("h1");
  heading.textContent = "MigrateIQ is not configured";
  const detail = document.createElement("p");
  detail.textContent = `${error.variable} is missing or invalid in this build.`;
  main.append(heading, detail);
  root.replaceChildren(main);
}

async function boot(root: HTMLElement): Promise<void> {
  let config: AppConfig;
  try {
    config = loadConfig(import.meta.env);
  } catch (error) {
    if (error instanceof ConfigError) {
      showConfigError(root, error);
      return;
    }
    throw error;
  }

  let signInError: unknown = null;
  if (window.location.pathname === CALLBACK_PATH) {
    let next = "/";
    try {
      next = await completeSignIn(config, window.location.href);
    } catch (error) {
      signInError = error;
    }
    // Take the code and state out of the address bar and history either way.
    window.history.replaceState(null, "", next);
  }

  createRoot(root).render(
    <StrictMode>
      <App config={config} signInError={signInError} />
    </StrictMode>,
  );
}

const root = document.getElementById("root");
if (root !== null) void boot(root);
