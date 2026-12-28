import { describe, expect, it } from "vitest";
import { ConfigError, loadConfig } from "../src/config";
import { AZURE_READER, READER_ROLE_ARN, VALID_ENV } from "./helpers";

function withEnv(overrides: Record<string, string | undefined>) {
  return { ...VALID_ENV, ...overrides };
}

describe("loadConfig selfSignUpEnabled", () => {
  it("defaults to true and honours VITE_SELF_SIGNUP_ENABLED=false", () => {
    expect(loadConfig(VALID_ENV).selfSignUpEnabled).toBe(true);
    expect(loadConfig(withEnv({ VITE_SELF_SIGNUP_ENABLED: "true" })).selfSignUpEnabled).toBe(true);
    expect(loadConfig(withEnv({ VITE_SELF_SIGNUP_ENABLED: "false" })).selfSignUpEnabled).toBe(false);
    expect(() => loadConfig(withEnv({ VITE_SELF_SIGNUP_ENABLED: "no" }))).toThrow(ConfigError);
  });
});

describe("loadConfig accountReaderRoleArn", () => {
  it("is off when absent or empty, and takes only the exact role name", () => {
    expect(loadConfig(VALID_ENV).accountReaderRoleArn).toBeNull();
    expect(loadConfig(withEnv({ VITE_ACCOUNT_READER_ROLE_ARN: "" })).accountReaderRoleArn).toBeNull();
    expect(loadConfig(withEnv({ VITE_ACCOUNT_READER_ROLE_ARN: READER_ROLE_ARN })).accountReaderRoleArn).toBe(READER_ROLE_ARN);
    expect(() => loadConfig(withEnv({ VITE_ACCOUNT_READER_ROLE_ARN: `${READER_ROLE_ARN}/x` }))).toThrow(ConfigError);
  });

  it("takes the two values for Azure together or not at all", () => {
    const both = { VITE_AZURE_ISSUER: AZURE_READER.issuer, VITE_AZURE_READER_ROLE_ARN: AZURE_READER.roleArn };
    expect(loadConfig(VALID_ENV).azureReader).toBeNull();
    expect(loadConfig(withEnv({ VITE_AZURE_ISSUER: "", VITE_AZURE_READER_ROLE_ARN: "" })).azureReader).toBeNull();
    expect(loadConfig(withEnv(both)).azureReader).toEqual(AZURE_READER);
    expect(() => loadConfig(withEnv({ ...both, VITE_AZURE_ISSUER: "" }))).toThrow("VITE_AZURE_ISSUER");
    expect(() => loadConfig(withEnv({ ...both, VITE_AZURE_READER_ROLE_ARN: "" }))).toThrow("VITE_AZURE_READER_ROLE_ARN");
  });
});

describe("loadConfig", () => {
  it("accepts a valid configuration and derives issuer, origins and logout URI", () => {
    const config = loadConfig(VALID_ENV);
    expect(config.issuer).toBe("https://cognito-idp.ap-south-1.amazonaws.com/ap-south-1_EXAMPLE00");
    expect(config.apiOrigin).toBe("https://abc123defg.execute-api.ap-south-1.amazonaws.com");
    expect(config.logoutUri).toBe("https://d1234example.cloudfront.net/");
    expect(Object.isFrozen(config)).toBe(true);
  });

  it.each(Object.keys(VALID_ENV))("rejects a missing %s", (name) => {
    expect(() => loadConfig(withEnv({ [name]: undefined }))).toThrow(ConfigError);
    expect(() => loadConfig(withEnv({ [name]: "" }))).toThrow(ConfigError);
    expect(() => loadConfig(withEnv({ [name]: " padded " }))).toThrow(ConfigError);
  });

  it.each([
    ["VITE_API_BASE_URL", "http://abc.execute-api.ap-south-1.amazonaws.com/dev"],
    ["VITE_API_BASE_URL", "https://abc.execute-api.ap-south-1.amazonaws.com/dev/"],
    ["VITE_API_BASE_URL", "https://abc.execute-api.ap-south-1.amazonaws.com/dev?x=1"],
    ["VITE_API_BASE_URL", "https://user:pw@abc.execute-api.ap-south-1.amazonaws.com/dev"],
    ["VITE_API_BASE_URL", "javascript:alert(1)"],
    ["VITE_COGNITO_DOMAIN", "https://example-dev.auth.ap-south-1.amazoncognito.com/"],
    ["VITE_COGNITO_DOMAIN", "https://example-dev.auth.ap-south-1.amazoncognito.com/login"],
    ["VITE_COGNITO_DOMAIN", "http://example-dev.auth.ap-south-1.amazoncognito.com"],
    ["VITE_COGNITO_DOMAIN", "http://localhost:8080"],
    ["VITE_COGNITO_CLIENT_ID", "has spaces"],
    ["VITE_COGNITO_CLIENT_ID", "x".repeat(129)],
    ["VITE_COGNITO_USER_POOL_ID", "us-east-1_EXAMPLE00"],
    ["VITE_COGNITO_USER_POOL_ID", "ap-south-1_bad/value"],
    ["VITE_AWS_REGION", "mumbai"],
    ["VITE_REDIRECT_URI", "https://d1234example.cloudfront.net/"],
    ["VITE_REDIRECT_URI", "https://d1234example.cloudfront.net/auth/callback#x"],
    ["VITE_REDIRECT_URI", "http://d1234example.cloudfront.net/auth/callback"],
    ["VITE_UPLOAD_ORIGIN", "https://example-uploads.s3.amazonaws.com"],
    ["VITE_UPLOAD_ORIGIN", "https://example-uploads.s3.us-east-1.amazonaws.com"],
    ["VITE_UPLOAD_ORIGIN", "https://example-uploads.s3.ap-south-1.amazonaws.com/"],
    ["VITE_UPLOAD_ORIGIN", "https://evil.example.com"],
    ["VITE_REPORTS_ORIGIN", "https://example-reports.s3.amazonaws.com"],
    ["VITE_REPORTS_ORIGIN", "https://example-reports.s3.us-east-1.amazonaws.com"],
    ["VITE_REPORTS_ORIGIN", "https://example-reports.s3.ap-south-1.amazonaws.com:8443"],
    ["VITE_REPORTS_ORIGIN", "https://evil.example.com"],
  ])("rejects %s = %s", (name, value) => {
    expect(() => loadConfig(withEnv({ [name]: value }))).toThrow(ConfigError);
  });

  it("allows http only for a localhost redirect, for local development", () => {
    const config = loadConfig(withEnv({ VITE_REDIRECT_URI: "http://localhost:5173/auth/callback" }));
    expect(config.logoutUri).toBe("http://localhost:5173/");
  });

  it("names the bad variable without echoing its value", () => {
    try {
      loadConfig(withEnv({ VITE_COGNITO_CLIENT_ID: "secret-looking value" }));
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ConfigError);
      expect((error as ConfigError).variable).toBe("VITE_COGNITO_CLIENT_ID");
      expect(String(error)).not.toContain("secret-looking");
    }
  });
});
