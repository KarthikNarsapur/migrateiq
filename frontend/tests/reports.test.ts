import { describe, expect, it, vi } from "vitest";
import { UnexpectedResponseError } from "../src/api/assessments";
import { openDownload, parseReportLink } from "../src/api/reports";
import { testConfig } from "./helpers";

const config = testConfig();
const GOOD = "https://migrateiq-dev-reports.s3.ap-south-1.amazonaws.com/reports/t/a/r.pdf?X-Amz-Signature=abc";

describe("report download (isolated, contract pending T1-4)", () => {
  it("accepts a short-lived https S3 link in the app's region", () => {
    expect(parseReportLink({ url: GOOD, expires_in: 300 }, config)).toBe(GOOD);
  });

  it.each([
    ["javascript URL", { url: "javascript:alert(1)", expires_in: 300 }],
    ["non-S3 host", { url: "https://evil.example.com/r.pdf", expires_in: 300 }],
    ["http", { url: GOOD.replace("https:", "http:"), expires_in: 300 }],
    ["other region", { url: GOOD.replace("ap-south-1", "us-east-1"), expires_in: 300 }],
    ["long expiry", { url: GOOD, expires_in: 86_400 }],
    ["missing expiry", { url: GOOD }],
  ])("rejects a %s", (_label, body) => {
    expect(() => parseReportLink(body, config)).toThrow(UnexpectedResponseError);
  });

  it("opens the link without an opener or referrer", () => {
    const open = vi.fn<typeof window.open>();
    openDownload(GOOD, open);
    expect(open).toHaveBeenCalledWith(GOOD, "_blank", "noopener,noreferrer");
  });
});
