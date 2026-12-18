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
  function fakeWindow() {
    return { opener: {} as unknown, location: { replace: vi.fn() }, close: vi.fn() } as unknown as Window & {
      location: { replace: ReturnType<typeof vi.fn> };
      close: ReturnType<typeof vi.fn>;
    };
  }

  it("opens the window synchronously, cuts the opener, then sets its location", async () => {
    const win = fakeWindow();
    const open = vi.fn(() => win);
    let resolve: (url: string) => void = () => undefined;
    const pending = downloadReport(() => new Promise<string>((r) => (resolve = r)), { open, assign: vi.fn() });
    // Before the link arrives, still inside the click's user gesture.
    expect(open).toHaveBeenCalledWith("about:blank", "_blank");
    expect(win.opener).toBeNull();
    resolve(GOOD);
    await pending;
    expect(win.location.replace).toHaveBeenCalledWith(GOOD);
  });

  it("closes the window when the link cannot be fetched", async () => {
    const win = fakeWindow();
    const failure = new Error("nope");
    await expect(
      downloadReport(() => Promise.reject(failure), { open: () => win, assign: vi.fn() }),
    ).rejects.toBe(failure);
    expect(win.close).toHaveBeenCalled();
    expect(win.location.replace).not.toHaveBeenCalled();
  });

  it("navigates the current tab when the browser blocks the window", async () => {
    const assign = vi.fn();
    await downloadReport(async () => GOOD, { open: () => null, assign });
    expect(assign).toHaveBeenCalledWith(GOOD);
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
});
