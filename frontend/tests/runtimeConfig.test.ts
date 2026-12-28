import { afterEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { ConfigError, RUNTIME_CONFIG_KEYS, parseRuntimeConfig, resolveConfig } from "../src/config";
import { loadAppConfig } from "../src/startup";
import { AZURE_READER, BAD_AZURE_ROLE_ARNS, BAD_ISSUERS, BAD_ROLE_ARNS, READER_ROLE_ARN, VALID_ENV, testConfig } from "./helpers";

const APP_ORIGIN = "https://d1234example.cloudfront.net";
const RUNTIME = {
  apiBaseUrl: VALID_ENV.VITE_API_BASE_URL,
  cognitoDomain: VALID_ENV.VITE_COGNITO_DOMAIN,
  clientId: VALID_ENV.VITE_COGNITO_CLIENT_ID,
  userPoolId: VALID_ENV.VITE_COGNITO_USER_POOL_ID,
  region: VALID_ENV.VITE_AWS_REGION,
  redirectUri: VALID_ENV.VITE_REDIRECT_URI,
  logoutUri: `${APP_ORIGIN}/`,
  uploadOrigin: VALID_ENV.VITE_UPLOAD_ORIGIN,
  reportsOrigin: VALID_ENV.VITE_REPORTS_ORIGIN,
};

function jsonFile(body: unknown, status = 200, type = "application/json"): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": type } });
}

afterEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("runtime config (/config.json)", () => {
  it("loads, validates and matches the build-time result", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(jsonFile(RUNTIME));
    const config = await resolveConfig({}, APP_ORIGIN, fetchMock);
    expect(config).toEqual(testConfig());
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/config.json");
    expect(init).toMatchObject({ cache: "no-store", credentials: "omit", redirect: "error" });
  });

  it("prefers build-time VITE_* values when present and does not fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    await expect(resolveConfig(VALID_ENV, APP_ORIGIN, fetchMock)).resolves.toEqual(testConfig());
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects unknown and missing keys", () => {
    expect(() => parseRuntimeConfig({ ...RUNTIME, extra: "x" }, APP_ORIGIN)).toThrow(ConfigError);
    const missing: Record<string, string> = { ...RUNTIME };
    delete missing.clientId;
    expect(() => parseRuntimeConfig(missing, APP_ORIGIN)).toThrow(ConfigError);
    expect(() => parseRuntimeConfig([RUNTIME], APP_ORIGIN)).toThrow(ConfigError);
    expect(() => parseRuntimeConfig({ ...RUNTIME, clientId: 7 }, APP_ORIGIN)).toThrow(ConfigError);
  });

  it("defaults selfSignUpEnabled to true, and accepts only a boolean", () => {
    expect(parseRuntimeConfig(RUNTIME, APP_ORIGIN).selfSignUpEnabled).toBe(true);
    expect(parseRuntimeConfig({ ...RUNTIME, selfSignUpEnabled: true }, APP_ORIGIN).selfSignUpEnabled).toBe(true);
    expect(parseRuntimeConfig({ ...RUNTIME, selfSignUpEnabled: false }, APP_ORIGIN).selfSignUpEnabled).toBe(false);
    for (const bad of ["false", 0, null, "yes"]) {
      expect(() => parseRuntimeConfig({ ...RUNTIME, selfSignUpEnabled: bad }, APP_ORIGIN)).toThrow(ConfigError);
    }
  });

  it("connects accounts only with the exact ARN of the reader role; absent is off", () => {
    expect(parseRuntimeConfig(RUNTIME, APP_ORIGIN).accountReaderRoleArn).toBeNull();
    expect(parseRuntimeConfig({ ...RUNTIME, accountReaderRoleArn: READER_ROLE_ARN }, APP_ORIGIN).accountReaderRoleArn).toBe(
      READER_ROLE_ARN,
    );
    for (const bad of [...BAD_ROLE_ARNS, null, false, 7, [READER_ROLE_ARN]]) {
      expect(() => parseRuntimeConfig({ ...RUNTIME, accountReaderRoleArn: bad }, APP_ORIGIN), String(bad)).toThrow(ConfigError);
    }
  });

  it("connects Azure only with both exact values; neither is off", () => {
    const both = { azureIssuer: AZURE_READER.issuer, azureReaderRoleArn: AZURE_READER.roleArn };
    expect(parseRuntimeConfig(RUNTIME, APP_ORIGIN).azureReader).toBeNull();
    expect(parseRuntimeConfig({ ...RUNTIME, ...both }, APP_ORIGIN).azureReader).toEqual(AZURE_READER);
    const refused: Record<string, unknown>[] = [
      { azureIssuer: both.azureIssuer },
      { azureReaderRoleArn: both.azureReaderRoleArn },
      ...[...BAD_ISSUERS, null, false, 7, [both.azureIssuer]].map((bad) => ({ ...both, azureIssuer: bad })),
      ...[...BAD_AZURE_ROLE_ARNS, null, false, 7, [both.azureReaderRoleArn]].map((bad) => ({ ...both, azureReaderRoleArn: bad })),
    ];
    for (const bad of refused) {
      expect(() => parseRuntimeConfig({ ...RUNTIME, ...bad }, APP_ORIGIN), JSON.stringify(bad)).toThrow(ConfigError);
    }
  });

  it.each([
    ["apiBaseUrl", "http://abc123defg.execute-api.ap-south-1.amazonaws.com/dev"],
    ["cognitoDomain", "http://example-dev.auth.ap-south-1.amazoncognito.com"],
    ["redirectUri", "http://d1234example.cloudfront.net/auth/callback"],
    ["redirectUri", "http://localhost:5173/auth/callback"],
    ["logoutUri", "http://d1234example.cloudfront.net/"],
    ["uploadOrigin", "http://example-uploads.s3.ap-south-1.amazonaws.com"],
    ["reportsOrigin", "http://example-reports.s3.ap-south-1.amazonaws.com"],
  ])("rejects http for %s", (key, value) => {
    expect(() => parseRuntimeConfig({ ...RUNTIME, [key]: value }, APP_ORIGIN)).toThrow(ConfigError);
  });

  it("rejects a logout URI or callback on another origin than the app", () => {
    expect(() => parseRuntimeConfig({ ...RUNTIME, logoutUri: "https://evil.example.com/" }, APP_ORIGIN)).toThrow(
      ConfigError,
    );
    expect(() => parseRuntimeConfig(RUNTIME, "https://other.cloudfront.net")).toThrow(ConfigError);
  });

  it.each([
    ["a missing file", () => new Response("not found", { status: 404 })],
    ["the SPA fallback (index.html with 200)", () => new Response("<!doctype html>", { status: 200, headers: { "Content-Type": "text/html" } })],
    ["invalid JSON", () => new Response("{", { status: 200, headers: { "Content-Type": "application/json" } })],
    ["an http value", () => jsonFile({ ...RUNTIME, apiBaseUrl: "http://x.example.com/dev" })],
  ])("shows the configuration error page for %s", async (_label, respond) => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const root = document.createElement("div");
    const config = await loadAppConfig(root, {}, APP_ORIGIN, vi.fn<typeof fetch>().mockResolvedValue(respond()));
    expect(config).toBeNull();
    expect(root.textContent).toContain("MigrateIQ is not configured");
    expect(root.querySelector("script")).toBeNull();
    expect(setItem).not.toHaveBeenCalled();
  });

  it("shows the configuration error page when the fetch itself fails", async () => {
    const root = document.createElement("div");
    const config = await loadAppConfig(root, {}, APP_ORIGIN, vi.fn<typeof fetch>().mockRejectedValue(new TypeError("x")));
    expect(config).toBeNull();
    expect(root.textContent).toContain("config.json");
  });

  it("writes nothing to web storage on success", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const root = document.createElement("div");
    await loadAppConfig(root, {}, APP_ORIGIN, vi.fn<typeof fetch>().mockResolvedValue(jsonFile(RUNTIME)));
    expect(setItem).not.toHaveBeenCalled();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("has exactly the keys of the dev stack's frontend_build_env output", () => {
    const outputs = readFileSync(
      resolve(dirname(fileURLToPath(import.meta.url)), "../../infra/envs/dev/outputs.tf"),
      "utf8",
    );
    const block = outputs.slice(outputs.indexOf('output "frontend_build_env"'));
    const value = block.slice(block.indexOf("value = merge({"), block.indexOf("\n  })\n"));
    const keys = [...value.matchAll(/^\s{4}([A-Za-z]+)\s+=/gm)].map((m) => m[1]);
    expect([...keys].sort()).toEqual([...RUNTIME_CONFIG_KEYS, "accountReaderRoleArn"].sort());
    expect(Object.keys(RUNTIME).sort()).toEqual([...RUNTIME_CONFIG_KEYS].sort());
  });
});
