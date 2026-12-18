import { ConfigError, resolveConfig, type AppConfig } from "./config";

type Env = Parameters<typeof resolveConfig>[0];

export function showConfigError(root: HTMLElement, error: ConfigError): void {
  // Plain DOM text: no React needed to say the app is misconfigured.
  const main = document.createElement("main");
  const heading = document.createElement("h1");
  heading.textContent = "MigrateIQ is not configured";
  const detail = document.createElement("p");
  detail.textContent = `${error.variable} is missing or invalid.`;
  main.append(heading, detail);
  root.replaceChildren(main);
}

/** The validated configuration, or null after showing the configuration error page. */
export async function loadAppConfig(
  root: HTMLElement,
  env: Env,
  appOrigin: string,
  fetchImpl?: typeof fetch,
): Promise<AppConfig | null> {
  try {
    return await resolveConfig(env, appOrigin, fetchImpl);
  } catch (error) {
    if (error instanceof ConfigError) {
      showConfigError(root, error);
      return null;
    }
    throw error;
  }
}
