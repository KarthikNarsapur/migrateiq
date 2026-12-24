import { afterEach, describe, expect, it, vi } from "vitest";
import {
  UnexpectedResponseError,
  UploadFailedError,
  parseState,
  parseUploadTicket,
  uploadFile,
} from "../src/api/assessments";
import { CSV_TYPE, XLSX_TYPE } from "../src/upload/guard";
import { clearSession } from "../src/auth/tokenStore";
import { fakePolicy, testConfig } from "./helpers";

const config = testConfig();
const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";

function ticketBody(overrides: Record<string, unknown> = {}, fieldOverrides: Record<string, unknown> = {}) {
  return {
    assessment_id: ID,
    expires_in: 300,
    upload: {
      url: `${config.uploadOrigin}/`,
      fields: {
        "Content-Type": XLSX_TYPE,
        "x-amz-server-side-encryption": "aws:kms",
        key: `incoming/t1/${ID}/f2b6b0e4-1111-4222-8333-444455556666`,
        "x-amz-algorithm": "AWS4-HMAC-SHA256",
        policy: fakePolicy(),
        "x-amz-signature": "abc123",
        ...fieldOverrides,
      },
    },
    ...overrides,
  };
}

afterEach(() => clearSession());

describe("parseUploadTicket", () => {
  it("accepts the backend's pre-signed POST form", () => {
    const ticket = parseUploadTicket(ticketBody(), config, XLSX_TYPE);
    expect(ticket.assessmentId).toBe(ID);
    expect(ticket.url).toBe(`${config.uploadOrigin}/`);
    expect(ticket.fields).toContainEqual(["Content-Type", XLSX_TYPE]);
  });

  it.each([
    ["an upload URL on another origin", { upload: { url: "https://evil.example.com/", fields: {} } }, {}],
    ["an http upload URL", { upload: { url: "http://example-uploads.s3.ap-south-1.amazonaws.com/", fields: {} } }, {}],
    ["credentials in the upload URL", { upload: { url: `${config.uploadOrigin.replace("https://", "https://u:p@")}/`, fields: {} } }, {}],
    ["a path on the upload URL", { upload: { url: `${config.uploadOrigin}/other`, fields: {} } }, {}],
    ["a non-UUID assessment id", { assessment_id: "../x" }, {}],
    ["a long expiry", { expires_in: 86400 }, {}],
  ])("rejects %s", (_label, overrides, fieldOverrides) => {
    const body = ticketBody(overrides, fieldOverrides);
    expect(() => parseUploadTicket(body, config, XLSX_TYPE)).toThrow(UnexpectedResponseError);
  });

  it("rejects a form whose signed Content-Type differs from the file's type", () => {
    expect(() => parseUploadTicket(ticketBody(), config, CSV_TYPE)).toThrow(UnexpectedResponseError);
  });

  it("rejects a form with a key outside incoming/, a file field or non-string values", () => {
    for (const fields of [{ key: "results/t1/x" }, { file: "x" }, { policy: 7 }, { "bad name": "x" }]) {
      expect(() => parseUploadTicket(ticketBody({}, fields), config, XLSX_TYPE)).toThrow(UnexpectedResponseError);
    }
  });
});

describe("uploadFile", () => {
  it("posts the signed fields first and the file last, with the exact type and no token", async () => {
    const ticket = parseUploadTicket(ticketBody(), config, XLSX_TYPE);
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    await uploadFile(ticket, new Blob(["PK.."], { type: "application/zip" }), XLSX_TYPE, fetchMock);

    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe(`${config.uploadOrigin}/`);
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("omit");
    expect(init?.headers).toBeUndefined();
    const form = init?.body as FormData;
    const names = [...form.keys()];
    expect(names.at(-1)).toBe("file");
    expect(names.slice(0, -1)).toEqual(ticket.fields.map(([name]) => name));
    expect((form.get("file") as Blob).type).toBe(XLSX_TYPE);
  });

  it("reports an S3 refusal (expired form, size outside the signed range)", async () => {
    const ticket = parseUploadTicket(ticketBody(), config, XLSX_TYPE);
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response("<Error/>", { status: 403 }));
    await expect(uploadFile(ticket, new Blob(["x"]), XLSX_TYPE, fetchMock)).rejects.toThrow(UploadFailedError);
  });
});

describe("parseState", () => {
  const presentable = {
    status: "COMPLETED",
    assessment_id: ID,
    summary: { servers_total: 2, is_complete: true },
    tco: { current_monthly: "1000.00", customer_presentable: true, pricing_source: "aws-price-list", currency: "USD" },
    servers: [{ name: "<img src=x onerror=alert(1)>", vcpu: 4, notes: ["a", 1] }],
  };

  it("parses every status the API can return", () => {
    for (const status of ["READING", "PENDING", "QUEUED", "REJECTED", "FAILED", "EXPIRED"]) {
      expect(parseState({ status, message: "ignored server text" })).toEqual({ status });
    }
    expect(parseState({ status: "INVALID", errors: ["3:CPUs:invalid_number", 7] })).toEqual({
      status: "INVALID",
      errors: ["3:CPUs:invalid_number"],
    });
    expect(parseState({ status: "COMPLETED", assessment_id: ID })).toEqual({ status: "COMPLETED", result: null });
  });

  it("keeps the code of a failed reading, and nothing else of a failure", () => {
    expect(parseState({ status: "FAILED", message: "server text", code: "role_refused" })).toEqual({ status: "FAILED", code: "role_refused" });
    expect(parseState({ status: "FAILED", code: 7 })).toEqual({ status: "FAILED" });
    expect(parseState({ status: "EXPIRED", code: "role_refused" })).toEqual({ status: "EXPIRED" });
  });

  it("keeps customer data as plain text values", () => {
    const state = parseState(presentable);
    if (state.status !== "COMPLETED" || state.result === null || state.result.kind !== undefined) throw new Error("expected a result");
    expect(state.result.servers[0]?.name).toBe("<img src=x onerror=alert(1)>");
    expect(state.result.servers[0]?.notes).toEqual(["a"]);
  });

  it("parses the optional estimate blocks, and leaves out malformed or absent ones", () => {
    const blocks = {
      service_summary: {
        total_monthly: "10.00",
        lines: [{ id: "ec2", service: "Amazon EC2 (compute)", servers: 1, monthly: "8.00" }],
      },
      licences_not_included: { by_kind: [{ id: "rhel", label: "Red Hat Enterprise Linux", servers: 2 }] },
      assumptions: [{ id: "storage_basis", text: "Provisioned.", value: "Provisioned size" }],
      pricing_region: { code: "eu-west-1", name: "Europe (Ireland)" },
    };
    const state = parseState({ ...presentable, ...blocks });
    if (state.status !== "COMPLETED" || state.result === null || state.result.kind !== undefined) throw new Error("expected a result");
    expect(state.result.serviceSummary?.lines[0]?.service).toBe("Amazon EC2 (compute)");
    expect(state.result.serviceSummary?.totalMonthly).toBe("10.00");
    expect(state.result.licences?.[0]?.servers).toBe(2);
    expect(state.result.assumptions?.[0]?.value).toBe("Provisioned size");
    expect(state.result.pricingRegion).toEqual({ code: "eu-west-1", name: "Europe (Ireland)" });

    const bad = parseState({ ...presentable, service_summary: { lines: "x" }, assumptions: [1], pricing_region: { code: 1 } });
    if (bad.status !== "COMPLETED" || bad.result === null || bad.result.kind !== undefined) throw new Error("expected a result");
    expect(bad.result.serviceSummary).toBeUndefined();
    expect(bad.result.assumptions).toBeUndefined();
    expect(bad.result.pricingRegion).toBeUndefined();
    const old = parseState(presentable);
    if (old.status !== "COMPLETED" || old.result === null || old.result.kind !== undefined) throw new Error("expected a result");
    expect(old.result.licences).toBeUndefined();
    expect(old.result.pricingRegion).toBeUndefined();
  });

  it.each([
    ["customer_presentable false", { customer_presentable: false }],
    ["customer_presentable missing", { customer_presentable: undefined }],
    ["customer_presentable as a string", { customer_presentable: "true" }],
    ["the fixture price source", { pricing_source: "fixture" }],
  ])("refuses to show a result with %s (rule 13)", (_label, tcoOverride) => {
    const body = { ...presentable, tco: { ...presentable.tco, ...tcoOverride } };
    expect(() => parseState(body)).toThrow(UnexpectedResponseError);
  });

  it("rejects unknown statuses and shapes", () => {
    for (const body of [null, [], "COMPLETED", { status: "PROCESSING" }, { status: "COMPLETED", tco: {}, servers: {} }]) {
      expect(() => parseState(body)).toThrow(UnexpectedResponseError);
    }
  });
});
