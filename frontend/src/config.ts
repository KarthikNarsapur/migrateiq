/**
 * Build-time configuration (Vite `VITE_*` variables), validated once at startup.
 *
 * Nothing here is a secret: the client has no secret, and every value ends up in the public
 * bundle. Validation is strict so that a typo fails loudly on the first page load instead of
 * sending tokens or files somewhere unexpected.
 */

export interface AppConfig {
  /** API stage invoke URL, https, no trailing slash, no query or fragment. */
  readonly apiBaseUrl: string;
  /** Origin of apiBaseUrl, for the CSP check and for comparisons. */
  readonly apiOrigin: string;
  /** Cognito managed login origin, https://<prefix>.auth.<region>.amazoncognito.com or a custom domain. */
  readonly cognitoDomain: string;
  readonly clientId: string;
  readonly userPoolId: string;
  readonly region: string;
  /** Expected `iss` of every ID token. */
  readonly issuer: string;
  readonly redirectUri: string;
  /** Where Cognito sends the browser after sign-out: the app root. */
  readonly logoutUri: string;
  /** Origin that pre-signed uploads must be posted to. */
  readonly uploadOrigin: string;
}

export class ConfigError extends Error {
  constructor(readonly variable: string) {
    super(`Invalid or missing configuration value: ${variable}`);
    this.name = "ConfigError";
  }
}

type Env = Readonly<Record<string, string | boolean | undefined>>;

const REGION = /^[a-z]{2}(-[a-z]+)+-[0-9]$/;
const CLIENT_ID = /^[a-z0-9]{1,128}$/;
const USER_POOL_ID = /^([a-z]{2}(-[a-z]+)+-[0-9])_[A-Za-z0-9]{1,55}$/;
const HOST = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;
const UPLOAD_HOST = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\.s3\.([a-z]{2}(-[a-z]+)+-[0-9])\.amazonaws\.com$/;

function read(env: Env, name: string): string {
  const value = env[name];
  if (typeof value !== "string" || value.trim() !== value || value === "") {
    throw new ConfigError(name);
  }
  return value;
}

function isLocalhost(url: URL): boolean {
  return url.hostname === "localhost" || url.hostname === "127.0.0.1";
}

function parseUrl(name: string, value: string): URL {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new ConfigError(name);
  }
  const secure = url.protocol === "https:" || (url.protocol === "http:" && isLocalhost(url));
  if (!secure || url.username || url.password || url.search || url.hash) {
    throw new ConfigError(name);
  }
  if (!isLocalhost(url) && !HOST.test(url.hostname)) {
    throw new ConfigError(name);
  }
  return url;
}

/** An origin only: scheme, host and optional port, no path (a bare "/" is not allowed either). */
function parseOrigin(name: string, value: string): URL {
  const url = parseUrl(name, value);
  if (value !== url.origin) {
    throw new ConfigError(name);
  }
  return url;
}

export function loadConfig(env: Env): AppConfig {
  const region = read(env, "VITE_AWS_REGION");
  if (!REGION.test(region)) throw new ConfigError("VITE_AWS_REGION");

  const apiRaw = read(env, "VITE_API_BASE_URL");
  const api = parseUrl("VITE_API_BASE_URL", apiRaw);
  if (api.protocol !== "https:" && !isLocalhost(api)) throw new ConfigError("VITE_API_BASE_URL");
  if (apiRaw.endsWith("/") || `${api.origin}${api.pathname}` !== apiRaw) {
    throw new ConfigError("VITE_API_BASE_URL");
  }

  const cognitoDomain = parseOrigin("VITE_COGNITO_DOMAIN", read(env, "VITE_COGNITO_DOMAIN"));
  if (cognitoDomain.protocol !== "https:") throw new ConfigError("VITE_COGNITO_DOMAIN");

  const clientId = read(env, "VITE_COGNITO_CLIENT_ID");
  if (!CLIENT_ID.test(clientId)) throw new ConfigError("VITE_COGNITO_CLIENT_ID");

  const userPoolId = read(env, "VITE_COGNITO_USER_POOL_ID");
  const pool = USER_POOL_ID.exec(userPoolId);
  if (!pool || pool[1] !== region) throw new ConfigError("VITE_COGNITO_USER_POOL_ID");

  const redirectRaw = read(env, "VITE_REDIRECT_URI");
  const redirect = parseUrl("VITE_REDIRECT_URI", redirectRaw);
  if (redirect.href !== redirectRaw || redirect.pathname === "/") {
    throw new ConfigError("VITE_REDIRECT_URI");
  }

  const upload = parseOrigin("VITE_UPLOAD_ORIGIN", read(env, "VITE_UPLOAD_ORIGIN"));
  const uploadMatch = UPLOAD_HOST.exec(upload.hostname);
  if (upload.protocol !== "https:" || !uploadMatch || uploadMatch[1] !== region) {
    throw new ConfigError("VITE_UPLOAD_ORIGIN");
  }

  return Object.freeze({
    apiBaseUrl: apiRaw,
    apiOrigin: api.origin,
    cognitoDomain: cognitoDomain.origin,
    clientId,
    userPoolId,
    region,
    issuer: `https://cognito-idp.${region}.amazonaws.com/${userPoolId}`,
    redirectUri: redirect.href,
    logoutUri: `${redirect.origin}/`,
    uploadOrigin: upload.origin,
  });
}
