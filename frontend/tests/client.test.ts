import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, MAX_RESPONSE_BYTES, SessionExpiredError, apiRequest, readBody } from "../src/api/client";
import { clearSession, getSession, setSession } from "../src/auth/tokenStore";
import { jsonResponse, makeIdToken, testConfig } from "./helpers";

const config = testConfig();
const ID_TOKEN = makeIdToken({ token_use: "id" });

function signIn(): void {
  setSession({ idToken: ID_TOKEN, expiresAt: Date.now() / 1000 + 1800, email: null });
}

afterEach(() => clearSession());

describe("apiRequest", () => {
  it("sends the ID token, unmodified, as the Authorization header and no cookies", async () => {
    signIn();
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(200, { ok: true }));
    await apiRequest(config, { method: "POST", path: "/assessments/upload-url", body: { a: 1 } }, fetchMock);
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe(`${config.apiBaseUrl}/assessments/upload-url`);
    const headers = init?.headers as Record<string, string>;
    expect(headers.Authorization).toBe(ID_TOKEN);
    expect(headers["Content-Type"]).toBe("application/json");
    expect(init?.credentials).toBe("omit");
    expect(init?.redirect).toBe("error");
    // The tenant is never sent by the client: it comes from the verified token only.
    expect(String(init?.body)).not.toMatch(/tenant/i);
  });

  it("refuses to call without a session or with an expired one", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    await expect(apiRequest(config, { method: "GET", path: "/x" }, fetchMock)).rejects.toThrow(SessionExpiredError);
    setSession({ idToken: ID_TOKEN, expiresAt: Date.now() / 1000 + 30, email: null });
    await expect(apiRequest(config, { method: "GET", path: "/x" }, fetchMock)).rejects.toThrow(SessionExpiredError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("tells a used up limit from API Gateway's own 429", async () => {
    signIn();
    const limited = (status: number, body: unknown) =>
      apiRequest(config, { method: "GET", path: "/x" }, () => Promise.resolve(jsonResponse(status, body))).catch(
        (error: unknown) => (error as ApiError).limitReached,
      );
    expect(await limited(429, { error: { code: "limit_reached", correlation_id: "abcd-1234" } })).toBe(true);
    expect(await limited(429, { error: "request_rejected", correlation_id: "abcd-1234" })).toBe(false);
    expect(await limited(429, { error: { code: "other" } })).toBe(false);
    expect(await limited(429, null)).toBe(false);
    expect(await limited(503, { error: { code: "limit_reached" } })).toBe(false);
  });

  it("drops the session on 401 so the user signs in again", async () => {
    signIn();
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(401, { error: "request_rejected", correlation_id: "req-12345678" }),
    );
    await expect(apiRequest(config, { method: "GET", path: "/x" }, fetchMock)).rejects.toThrow(SessionExpiredError);
    expect(getSession()).toBeNull();
  });

  it("keeps only status, correlation ID and Retry-After from an error, never the server text", async () => {
    signIn();
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(
        503,
        { error: { code: "service_unavailable", message: "<b>detail</b>", correlation_id: "abcd-1234-efgh" } },
        { "Retry-After": "5" },
      ),
    );
    const error = await apiRequest(config, { method: "GET", path: "/x" }, fetchMock).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 503, correlationId: "abcd-1234-efgh", retryAfterSeconds: 5 });
    expect(String((error as Error).message)).not.toContain("detail");
  });

  it("reads the API Gateway error shape and ignores a malformed correlation ID", async () => {
    signIn();
    const gateway = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(429, { error: "request_rejected", correlation_id: "gw-req-1234" }),
    );
    await expect(apiRequest(config, { method: "GET", path: "/x" }, gateway)).rejects.toMatchObject({
      status: 429,
      correlationId: "gw-req-1234",
    });
    const bad = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(500, { error: { correlation_id: "<script>alert(1)</script>" } }),
    );
    await expect(apiRequest(config, { method: "GET", path: "/x" }, bad)).rejects.toMatchObject({
      status: 500,
      correlationId: null,
    });
  });

  it("rejects paths that could leave the API base", async () => {
    signIn();
    const fetchMock = vi.fn<typeof fetch>();
    for (const path of ["x", "//evil.example.com/x", "/../x"]) {
      await expect(apiRequest(config, { method: "GET", path }, fetchMock)).rejects.toThrow("invalid API path");
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("stops reading a body that grows past the limit", async () => {
    let pulled = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulled += 1;
        controller.enqueue(new Uint8Array(1024 * 1024).fill(0x20));
      },
    });
    await expect(readBody(new Response(stream))).resolves.toBeNull();
    expect(pulled).toBeLessThanOrEqual(MAX_RESPONSE_BYTES / (1024 * 1024) + 2);
    await expect(readBody(jsonResponse(200, { a: 1 }))).resolves.toEqual({ a: 1 });
    await expect(readBody(new Response("not json"))).resolves.toBeNull();
  });
});
