/**
 * Acceptance (T1-5): no token is written to localStorage. Tokens are not written to any web
 * storage at all; sessionStorage holds only the one-time PKCE values during the redirect.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { PENDING_KEY, beginSignIn, completeSignIn } from "../src/auth/oauth";
import { clearSession, getSession, setSession } from "../src/auth/tokenStore";
import { idClaims, jsonResponse, makeIdToken, testConfig } from "./helpers";

const config = testConfig();

afterEach(() => {
  clearSession();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.cookie.split(";").forEach((c) => {
    document.cookie = `${c.split("=")[0]}=; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
  });
});

describe("token storage", () => {
  it("never writes a token to localStorage, sessionStorage or cookies during a full sign-in", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const navigated: string[] = [];
    const fetchMock = vi.fn<typeof fetch>();
    const deps = {
      fetch: fetchMock,
      storage: window.sessionStorage,
      navigate: (url: string) => navigated.push(url),
      now: () => Date.now(),
    };

    await beginSignIn(config, "/", deps);
    const pending = JSON.parse(window.sessionStorage.getItem(PENDING_KEY) ?? "{}") as Record<string, string>;
    const now = Math.floor(Date.now() / 1000);
    const idToken = makeIdToken(idClaims(config, pending.nonce ?? "", now));
    fetchMock.mockResolvedValue(
      jsonResponse(200, { id_token: idToken, access_token: "ACCESS.TOKEN.X", refresh_token: "REFRESH-X" }),
    );
    await completeSignIn(
      config,
      `${config.redirectUri}?code=abc&state=${encodeURIComponent(pending.state ?? "")}`,
      deps,
    );
    expect(getSession()?.idToken).toBe(idToken);

    // Exactly one write ever happened: the PKCE round-trip record, to sessionStorage.
    expect(setItem).toHaveBeenCalledTimes(1);
    expect(setItem.mock.contexts[0]).toBe(window.sessionStorage);
    expect(setItem.mock.calls[0]?.[0]).toBe(PENDING_KEY);
    for (const [, value] of setItem.mock.calls) {
      expect(value).not.toContain(idToken);
      expect(value).not.toContain("ACCESS.TOKEN.X");
      expect(value).not.toContain("REFRESH-X");
    }
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    expect(document.cookie).toBe("");
  });

  it("keeps a session in memory only and drops it at expiry", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    setSession({ idToken: "a.b.c", expiresAt: 2_000, email: null });
    expect(getSession(1_000)?.idToken).toBe("a.b.c");
    // Within the 60 second skew it already counts as expired.
    expect(getSession(1_950)).toBeNull();
    expect(getSession(1_000)).toBeNull();
    expect(setItem).not.toHaveBeenCalled();
    expect(window.localStorage.length).toBe(0);
  });
});
