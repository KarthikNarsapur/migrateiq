import { describe, expect, it, vi } from "vitest";
import { UnexpectedResponseError } from "../src/api/assessments";
import { downloadReport, parseReportLink } from "../src/api/reports";
import { testConfig } from "./helpers";

const config = testConfig();
const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const OTHER = "11111111-2222-4333-8444-555555555555";
const ATTEMPT = "f2b6b0e4-1111-4222-8333-444455556666";
const GOOD = `${config.reportsOrigin}/results/tenant-a/${ID}/${ATTEMPT}.pdf?response-content-disposition=attachment&X-Amz-Expires=300&X-Amz-Signature=abc`;
const body = (url: string, extra: Record<string, unknown> = {}) => ({
  assessment_id: ID,
  format: "pdf",
  url,
  expires_in: 300,
  ...extra,
});

describe("parseReportLink (docs/reports.md contract)", () => {
  it("accepts a short-lived link to this assessment's report in the configured bucket", () => {
    expect(parseReportLink(body(GOOD), config, ID, "pdf")).toBe(GOOD);
  });

  it.each([
    ["javascript URL", "javascript:alert(1)"],
    ["non-S3 host", "https://evil.example.com/reports/t/x/r.pdf?X-Amz-Signature=a"],
    ["another bucket in the same region", GOOD.replace("example-reports", "attacker-bucket")],
    ["http", GOOD.replace("https:", "http:")],
    ["other region", GOOD.replace("ap-south-1", "us-east-1")],
    ["credentials in the URL", GOOD.replace("https://", "https://user:pw@")],
    ["a port", GOOD.replace(".amazonaws.com/", ".amazonaws.com:8443/")],
    ["another assessment's key", GOOD.replace(ID, OTHER)],
    ["the wrong format", GOOD.replace(".pdf?", ".csv?")],
    ["a key outside results/", GOOD.replace("/results/", "/reports/")],
    ["a non-UUID attempt", GOOD.replace(ATTEMPT, "report")],
    ["an upper-case tenant", GOOD.replace("tenant-a", "Tenant-A")],
    ["a traversal", GOOD.replace("tenant-a", "..%2F..")],
    ["no signature", GOOD.replace("&X-Amz-Signature=abc", "")],
    ["a fragment", `${GOOD}#x`],
  ])("rejects %s", (_label, url) => {
    expect(() => parseReportLink(body(url), config, ID, "pdf")).toThrow(UnexpectedResponseError);
  });

  it("rejects a long or missing expiry and a mismatched echo of the id or format", () => {
    for (const extra of [
      { expires_in: 86_400 },
      { expires_in: undefined },
      { assessment_id: OTHER },
      { format: "csv" },
      { format: undefined },
    ]) {
      expect(() => parseReportLink(body(GOOD, extra), config, ID, "pdf")).toThrow(UnexpectedResponseError);
    }
  });
});

describe("downloadReport", () => {
  it("navigates the current tab to the link and opens no window", async () => {
    const assign = vi.fn();
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    await downloadReport(async () => GOOD, { assign });
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith(GOOD);
    expect(open).not.toHaveBeenCalled();
    open.mockRestore();
  });

  it("does not navigate when the link cannot be fetched", async () => {
    const assign = vi.fn();
    const failure = new Error("nope");
    await expect(downloadReport(() => Promise.reject(failure), { assign })).rejects.toBe(failure);
    expect(assign).not.toHaveBeenCalled();
  });

  it("does not navigate when the link is on the wrong origin", async () => {
    const assign = vi.fn();
    const evil = GOOD.replace("example-reports", "attacker-bucket");
    await expect(
      downloadReport(async () => parseReportLink(body(evil), config, ID, "pdf"), { assign }),
    ).rejects.toBeInstanceOf(UnexpectedResponseError);
    expect(assign).not.toHaveBeenCalled();
  });

  it("does not navigate to a javascript: URL or another assessment's key", async () => {
    const assign = vi.fn();
    for (const url of ["javascript:alert(1)", GOOD.replace(ID, OTHER)]) {
      await expect(
        downloadReport(async () => parseReportLink(body(url), config, ID, "pdf"), { assign }),
      ).rejects.toBeInstanceOf(UnexpectedResponseError);
    }
    expect(assign).not.toHaveBeenCalled();
  });
});

describe("report error messages", () => {
  it("explains a 409 on a report and keeps the correlation ID", async () => {
    const { describeError } = await import("../src/messages");
    const { ApiError } = await import("../src/api/client");
    const message = describeError(new ApiError(409, "abcd-1234-efgh"), "report");
    expect(message.text).toMatch(/report for this assessment is not available/);
    expect(message.correlationId).toBe("abcd-1234-efgh");
  });

  it("tells a used up number of uploads from a busy service", async () => {
    const { describeError } = await import("../src/messages");
    const { ApiError } = await import("../src/api/client");
    expect(describeError(new ApiError(429, null, null, true)).text).toMatch(/30 uploads a day/);
    expect(describeError(new ApiError(429, null)).text).toMatch(/Too many requests/);
  });
});
