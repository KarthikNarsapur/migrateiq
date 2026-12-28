/**
 * App configuration, validated once at startup. It comes from build-time Vite `VITE_*` variables
 * when they are present (local development), otherwise from `/config.json` on the app's own
 * origin, which the deploy workflow writes from `terraform output -json frontend_build_env`
 * (the build job has no AWS access, so it cannot bake the values in). Both sources go through
 * the same strict validator.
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
  /** Origin of the reports bucket that pre-signed report downloads must point at. */
  readonly reportsOrigin: string;
  /**
   * Whether the landing page offers sign-up buttons. Optional in config.json and the build
   * environment, true when absent. It only hides buttons: Cognito's own sign-up setting decides
   * whether anyone can actually sign up.
   */
  readonly selfSignUpEnabled: boolean;
  /**
   * The role that signs in to customers' AWS accounts (docs/aws-connect-design.md). Optional. Null when
   * absent: then the page for connecting an account does not exist.
   */
  readonly accountReaderRoleArn: string | null;
  /** How we sign in to customers' Azure. Optional, null when absent: then the page for connecting Azure does not exist. */
  readonly azureReader: AzureReader | null;
}

/** What a customer's Azure must trust (docs/azure-connect-design.md). */
export interface AzureReader {
  /** The address that AWS signs our notes with. */
  readonly issuer: string;
  /** The role that gets such notes. */
  readonly roleArn: string;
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
const S3_HOST = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\.s3\.([a-z]{2}(-[a-z]+)+-[0-9])\.amazonaws\.com$/;

/** Exactly this role: it becomes the principal that customers' roles trust. A role name has at most 64 characters. */
export const ACCOUNT_READER_ROLE_ARN = /^arn:aws:iam::[0-9]{12}:role\/migrateiq-account-reader-[a-z0-9-]{1,39}$/;

/** The same for customers' Azure. The end of the name is the environment. */
export const AZURE_READER_ROLE_ARN = /^arn:aws:iam::[0-9]{12}:role\/migrateiq-azure-reader-([a-z0-9-]{1,41})$/;
/** A host only, without a port, a path or a slash at the end: Azure compares it letter by letter. */
export const AZURE_ISSUER = /^(?=.{1,255}$)https:\/\/[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;

/** The fields both sources provide, named as in config.json. */
export const RUNTIME_CONFIG_KEYS = [
  "apiBaseUrl",
  "cognitoDomain",
  "clientId",
  "userPoolId",
  "region",
  "redirectUri",
  "logoutUri",
  "uploadOrigin",
  "reportsOrigin",
] as const;
/** Optional keys in config.json. Unlike RUNTIME_CONFIG_KEYS they may be absent. */
export const OPTIONAL_RUNTIME_CONFIG_KEYS = ["selfSignUpEnabled", "accountReaderRoleArn", "azureIssuer", "azureReaderRoleArn"] as const;
const SELF_SIGNUP_ENV_NAME = "VITE_SELF_SIGNUP_ENABLED";
const READER_ROLE_ENV_NAME = "VITE_ACCOUNT_READER_ROLE_ARN";
const AZURE_ISSUER_ENV_NAME = "VITE_AZURE_ISSUER";
const AZURE_READER_ROLE_ENV_NAME = "VITE_AZURE_READER_ROLE_ARN";
type Field = (typeof RUNTIME_CONFIG_KEYS)[number];
type RawConfig = Readonly<Record<Field, unknown>>;

/** VITE_* variable for each field. logoutUri is derived from the redirect URI at build time. */
const ENV_NAMES: Readonly<Record<Exclude<Field, "logoutUri">, string>> = {
  apiBaseUrl: "VITE_API_BASE_URL",
  cognitoDomain: "VITE_COGNITO_DOMAIN",
  clientId: "VITE_COGNITO_CLIENT_ID",
  userPoolId: "VITE_COGNITO_USER_POOL_ID",
  region: "VITE_AWS_REGION",
  redirectUri: "VITE_REDIRECT_URI",
  uploadOrigin: "VITE_UPLOAD_ORIGIN",
  reportsOrigin: "VITE_REPORTS_ORIGIN",
};

interface Rules {
  /** How a field is named in an error. */
  readonly name: (field: Field) => string;
  /** http://localhost is allowed only for local development builds. */
  readonly allowLocalhost: boolean;
}

function isLocalhost(url: URL): boolean {
  return url.hostname === "localhost" || url.hostname === "127.0.0.1";
}

/** Undefined means that the key is absent. Any other value must fit. */
function optional(value: unknown, pattern: RegExp, name: string): string | null {
  if (value === undefined) return null;
  if (typeof value !== "string" || !pattern.test(value)) throw new ConfigError(name);
  return value;
}

/** Both or neither: one alone is a mistake. */
function azureReader(rawIssuer: unknown, rawRole: unknown, issuerName: string, roleName: string): AzureReader | null {
  const issuer = optional(rawIssuer, AZURE_ISSUER, issuerName);
  const roleArn = optional(rawRole, AZURE_READER_ROLE_ARN, roleName);
  if (issuer !== null && roleArn !== null) return { issuer, roleArn };
  if (issuer !== null) throw new ConfigError(roleName);
  if (roleArn !== null) throw new ConfigError(issuerName);
  return null;
}

type Optional = Pick<AppConfig, "selfSignUpEnabled" | "accountReaderRoleArn" | "azureReader">;

function validate(raw: RawConfig, rules: Rules, extra: Optional): AppConfig {
  const fail = (field: Field): never => {
    throw new ConfigError(rules.name(field));
  };
  const str = (field: Field): string => {
    const value = raw[field];
    if (typeof value !== "string" || value.trim() !== value || value === "" || value.length > 2048) {
      return fail(field);
    }
    return value;
  };
  const url = (field: Field): URL => {
    const value = str(field);
    let parsed: URL;
    try {
      parsed = new URL(value);
    } catch {
      return fail(field);
    }
    const local = rules.allowLocalhost && isLocalhost(parsed);
    const secure = parsed.protocol === "https:" || (parsed.protocol === "http:" && local);
    if (!secure || parsed.username || parsed.password || parsed.search || parsed.hash) fail(field);
    if (!local && !HOST.test(parsed.hostname)) fail(field);
    return parsed;
  };
  /** An origin only: scheme, host and optional port, no path (a bare "/" is not allowed either). */
  const origin = (field: Field): URL => {
    const parsed = url(field);
    if (str(field) !== parsed.origin) fail(field);
    return parsed;
  };

  const region = str("region");
  if (!REGION.test(region)) fail("region");

  /** An https regional virtual-host S3 bucket origin in the app's region. */
  const s3Origin = (field: Field): URL => {
    const parsed = origin(field);
    const match = S3_HOST.exec(parsed.hostname);
    if (parsed.protocol !== "https:" || parsed.port !== "" || !match || match[1] !== region) fail(field);
    return parsed;
  };

  const apiRaw = str("apiBaseUrl");
  const api = url("apiBaseUrl");
  if (apiRaw.endsWith("/") || `${api.origin}${api.pathname}` !== apiRaw) fail("apiBaseUrl");

  const cognitoDomain = origin("cognitoDomain");
  if (cognitoDomain.protocol !== "https:") fail("cognitoDomain");

  const clientId = str("clientId");
  if (!CLIENT_ID.test(clientId)) fail("clientId");

  const userPoolId = str("userPoolId");
  const pool = USER_POOL_ID.exec(userPoolId);
  if (!pool || pool[1] !== region) fail("userPoolId");

  const redirect = url("redirectUri");
  if (redirect.href !== str("redirectUri") || redirect.pathname === "/") fail("redirectUri");

  // Sign-out returns to the app root, on the same origin as the sign-in callback.
  const logout = url("logoutUri");
  if (str("logoutUri") !== `${redirect.origin}/` || logout.href !== `${redirect.origin}/`) fail("logoutUri");

  const upload = s3Origin("uploadOrigin");
  const reports = s3Origin("reportsOrigin");

  return Object.freeze({
    apiBaseUrl: apiRaw,
    apiOrigin: api.origin,
    cognitoDomain: cognitoDomain.origin,
    clientId,
    userPoolId,
    region,
    issuer: `https://cognito-idp.${region}.amazonaws.com/${userPoolId}`,
    redirectUri: redirect.href,
    logoutUri: logout.href,
    uploadOrigin: upload.origin,
    reportsOrigin: reports.origin,
    ...extra,
  });
}

/** Configuration from build-time VITE_* variables. */
export function loadConfig(env: Env): AppConfig {
  const raw: Record<Field, unknown> = {
    apiBaseUrl: env[ENV_NAMES.apiBaseUrl],
    cognitoDomain: env[ENV_NAMES.cognitoDomain],
    clientId: env[ENV_NAMES.clientId],
    userPoolId: env[ENV_NAMES.userPoolId],
    region: env[ENV_NAMES.region],
    redirectUri: env[ENV_NAMES.redirectUri],
    logoutUri: undefined,
    uploadOrigin: env[ENV_NAMES.uploadOrigin],
    reportsOrigin: env[ENV_NAMES.reportsOrigin],
  };
  const redirect = raw.redirectUri;
  try {
    if (typeof redirect === "string") raw.logoutUri = `${new URL(redirect).origin}/`;
  } catch {
    // Reported as an invalid redirect URI below.
  }
  const flag = env[SELF_SIGNUP_ENV_NAME];
  if (flag !== undefined && flag !== "" && !["true", "false", true, false].includes(flag)) {
    throw new ConfigError(SELF_SIGNUP_ENV_NAME);
  }
  return validate(
    raw,
    {
      name: (field) => (field === "logoutUri" ? ENV_NAMES.redirectUri : ENV_NAMES[field]),
      allowLocalhost: true,
    },
    {
      selfSignUpEnabled: flag !== false && flag !== "false",
      accountReaderRoleArn: optional(env[READER_ROLE_ENV_NAME] || undefined, ACCOUNT_READER_ROLE_ARN, READER_ROLE_ENV_NAME),
      azureReader: azureReader(
        env[AZURE_ISSUER_ENV_NAME] || undefined,
        env[AZURE_READER_ROLE_ENV_NAME] || undefined,
        AZURE_ISSUER_ENV_NAME,
        AZURE_READER_ROLE_ENV_NAME,
      ),
    },
  );
}

/** True when this build carries VITE_* configuration (local development). */
export function hasBuildConfig(env: Env): boolean {
  return Object.values(ENV_NAMES).some((name) => env[name] !== undefined && env[name] !== "");
}

export const RUNTIME_CONFIG_PATH = "/config.json";
const MAX_RUNTIME_CONFIG_BYTES = 16 * 1024;

/**
 * Validate the parsed /config.json. Exactly the known keys, string values, https only, and the
 * sign-in URLs must belong to the origin the app is actually served from.
 */
export function parseRuntimeConfig(value: unknown, appOrigin: string): AppConfig {
  const name = (field: Field): string => `config.json ${field}`;
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new ConfigError("config.json");
  }
  const record = value as Record<string, unknown>;
  for (const key of Object.keys(record)) {
    const known =
      (RUNTIME_CONFIG_KEYS as readonly string[]).includes(key) ||
      (OPTIONAL_RUNTIME_CONFIG_KEYS as readonly string[]).includes(key);
    if (!known) throw new ConfigError("config.json");
  }
  const flag = record.selfSignUpEnabled;
  if (flag !== undefined && typeof flag !== "boolean") throw new ConfigError("config.json selfSignUpEnabled");
  const raw = Object.fromEntries(RUNTIME_CONFIG_KEYS.map((f) => [f, record[f]])) as RawConfig;
  const config = validate(raw, { name, allowLocalhost: false }, {
    selfSignUpEnabled: flag !== false,
    accountReaderRoleArn: optional(record.accountReaderRoleArn, ACCOUNT_READER_ROLE_ARN, "config.json accountReaderRoleArn"),
    azureReader: azureReader(
      record.azureIssuer,
      record.azureReaderRoleArn,
      "config.json azureIssuer",
      "config.json azureReaderRoleArn",
    ),
  });
  if (new URL(config.redirectUri).origin !== appOrigin) throw new ConfigError(name("redirectUri"));
  return config;
}

/** Build-time configuration if present, otherwise /config.json from the app's own origin. */
export async function resolveConfig(
  env: Env,
  appOrigin: string,
  fetchImpl: typeof fetch = (...args) => window.fetch(...args),
): Promise<AppConfig> {
  if (hasBuildConfig(env)) return loadConfig(env);
  let response: Response;
  try {
    response = await fetchImpl(RUNTIME_CONFIG_PATH, {
      method: "GET",
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new ConfigError("config.json");
  }
  // CloudFront (error mapping) and Cloudflare Pages (the `_redirects` fallback) answer a missing
  // object with index.html and a 200, so the type matters.
  const type = response.headers.get("Content-Type") ?? "";
  if (!response.ok || !/^application\/json(;|$)/i.test(type)) throw new ConfigError("config.json");
  const text = await response.text();
  if (text.length > MAX_RUNTIME_CONFIG_BYTES) throw new ConfigError("config.json");
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new ConfigError("config.json");
  }
  return parseRuntimeConfig(parsed, appOrigin);
}
