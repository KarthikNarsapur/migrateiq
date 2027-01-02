import { createHash } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  PENDING_KEY,
  SignInError,
  beginSignIn,
  beginSignUp,
  completeSignIn,
  resumeSignIn,
  safeReturnPath,
  signOut,
  type AuthDeps,
} from "../src/auth/oauth";
import { IdTokenError } from "../src/auth/idToken";
import { clearSession, getSession } from "../src/auth/tokenStore";
import { MemoryStorage, idClaims, jsonResponse, makeIdToken, testConfig } from "./helpers";

const config = testConfig();
const NOW_MS = 1_800_000_000_000;
const NOW = NOW_MS / 1000;

function deps(overrides: Partial<AuthDeps> = {}): AuthDeps & { storage: MemoryStorage; navigated: string[] } {
  const navigated: string[] = [];
  return {
    fetch: vi.fn<typeof fetch>(),
    storage: new MemoryStorage(),
    navigate: (url: string) => navigated.push(url),
    now: () => NOW_MS,
    navigated,
    ...overrides,
  } as AuthDeps & { storage: MemoryStorage; navigated: string[] };
}

async function begin(d: ReturnType<typeof deps>, returnTo = "/") {
  await beginSignIn(config, returnTo, d);
  const authorize = new URL(d.navigated[0] ?? "");
  const pending = JSON.parse(d.storage.getItem(PENDING_KEY) ?? "{}") as Record<string, string>;
  return { authorize, pending };
}

function callback(params: Record<string, string>): string {
  return `${config.redirectUri}?${new URLSearchParams(params).toString()}`;
}

/** Every page behind the sign-in but the overview, which is "/". */
const PAGES = [
  "/on-prem/new",
  "/on-prem/history",
  "/aws-to-aws",
  "/aws-to-aws/history",
  "/aws-to-aws/connect",
  "/azure-to-aws",
  "/azure-to-aws/connect",
  "/gcp-to-aws",
  "/gcp-to-aws/history",
  "/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10",
];

afterEach(() => clearSession());

describe("resumeSignIn", () => {
  it("goes to the managed login from a page behind the sign-in, and comes back to that page", async () => {
    for (const page of PAGES) {
      const d = deps();
      expect(await resumeSignIn(config, page, d), page).toBe(true);
      const authorize = new URL(d.navigated[0] ?? "");
      expect(authorize.origin + authorize.pathname).toBe(`${config.cognitoDomain}/oauth2/authorize`);
      expect(authorize.searchParams.get("code_challenge_method")).toBe("S256");
      const pending = JSON.parse(d.storage.getItem(PENDING_KEY) ?? "{}") as Record<string, string>;
      expect(authorize.searchParams.get("state")).toBe(pending.state);
      expect(pending.returnTo).toBe(page);
    }
  });

  it("stays on the public page for the start page and unknown paths", async () => {
    for (const path of ["/", "/x", "/auth/callback", "//evil.example.com"]) {
      const d = deps();
      expect(await resumeSignIn(config, path, d), path).toBe(false);
      expect(d.navigated).toEqual([]);
      expect(d.storage.getItem(PENDING_KEY)).toBeNull();
    }
  });
});

describe("beginSignIn", () => {
  it("sends the browser to the managed login with code flow, PKCE S256, state and nonce", async () => {
    const d = deps();
    const { authorize, pending } = await begin(d);
    expect(authorize.origin).toBe(config.cognitoDomain);
    expect(authorize.pathname).toBe("/oauth2/authorize");
    const q = authorize.searchParams;
    expect(q.get("response_type")).toBe("code");
    expect(q.get("client_id")).toBe(config.clientId);
    expect(q.get("redirect_uri")).toBe(config.redirectUri);
    expect(q.get("scope")).toBe("openid email");
    expect(q.get("code_challenge_method")).toBe("S256");
    expect(q.get("state")).toBe(pending.state);
    expect(q.get("nonce")).toBe(pending.nonce);
    expect(q.get("code_challenge")).toBe(
      createHash("sha256").update(pending.verifier ?? "").digest("base64url"),
    );
    // The verifier itself never goes to the authorize endpoint.
    expect(authorize.toString()).not.toContain(pending.verifier);
    expect(pending.state).not.toBe(pending.nonce);
  });

  it("only remembers a known app path to return to", async () => {
    expect(safeReturnPath("/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10")).toBe(
      "/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10",
    );
    for (const page of PAGES) expect(safeReturnPath(page), page).toBe(page);
    for (const bad of [
      "//evil.example.com",
      "https://evil.example.com/",
      "/auth/callback",
      "/x",
      "/assessments/not-an-id",
      ...PAGES.flatMap((page) => [`${page}/`, `/${page}`, `${page}?next=x`, `${page}#x`, `${page}\n`, `\\${page}`]),
    ]) {
      expect(safeReturnPath(bad), bad).toBe("/");
    }
    const d = deps();
    const { pending } = await begin(d, "//evil.example.com");
    expect(pending.returnTo).toBe("/");
  });
});

describe("beginSignUp", () => {
  it("opens the managed login sign-up page with the same PKCE, state and nonce parameters", async () => {
    const inD = deps();
    const upD = deps();
    const { authorize: signIn } = await begin(inD, "/");
    await beginSignUp(config, "/", upD);
    const signUp = new URL(upD.navigated[0] ?? "");
    const pending = JSON.parse(upD.storage.getItem(PENDING_KEY) ?? "{}") as Record<string, string>;
    expect(signUp.origin).toBe(config.cognitoDomain);
    expect(signUp.pathname).toBe("/signup");
    const q = signUp.searchParams;
    expect([...q.keys()].sort()).toEqual([...signIn.searchParams.keys()].sort());
    expect(q.get("response_type")).toBe("code");
    expect(q.get("client_id")).toBe(config.clientId);
    expect(q.get("redirect_uri")).toBe(config.redirectUri);
    expect(q.get("scope")).toBe("openid email");
    expect(q.get("code_challenge_method")).toBe("S256");
    expect(q.get("state")).toBe(pending.state);
    expect(q.get("nonce")).toBe(pending.nonce);
    expect(q.get("code_challenge")).toBe(
      createHash("sha256").update(pending.verifier ?? "").digest("base64url"),
    );
    expect(signUp.toString()).not.toContain(pending.verifier);
  });

  it("stores state, nonce, verifier and return path exactly like beginSignIn", async () => {
    const d = deps();
    await beginSignUp(config, "/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10", d);
    const pending = JSON.parse(d.storage.getItem(PENDING_KEY) ?? "{}") as Record<string, unknown>;
    expect(Object.keys(pending).sort()).toEqual(["createdAt", "nonce", "returnTo", "state", "verifier"]);
    expect(pending.returnTo).toBe("/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10");
    expect(pending.createdAt).toBe(NOW_MS);
    expect(d.storage.items.size).toBe(1);
  });

  it("falls back to the start page for an unknown return path", async () => {
    const d = deps();
    await beginSignUp(config, "//evil.example.com", d);
    const pending = JSON.parse(d.storage.getItem(PENDING_KEY) ?? "{}") as Record<string, string>;
    expect(pending.returnTo).toBe("/");
  });
});

describe("sign-up redirect failures", () => {
  it("rejects a wrong state after beginSignUp, and the pending entry is gone afterwards", async () => {
    const d = deps();
    await beginSignUp(config, "/", d);
    await expect(completeSignIn(config, callback({ code: "auth-code-123", state: "x" }), d)).rejects.toMatchObject({
      reason: "state_mismatch",
    });
    expect(d.storage.getItem(PENDING_KEY)).toBeNull();
    expect(d.fetch).not.toHaveBeenCalled();
  });

  it("rejects a callback with no pending entry (for example another tab or browser)", async () => {
    const d = deps();
    await expect(completeSignIn(config, callback({ code: "auth-code-123", state: "x" }), d)).rejects.toMatchObject({
      reason: "no_pending_sign_in",
    });
    expect(d.fetch).not.toHaveBeenCalled();
  });
});

describe("completeSignIn", () => {
  async function ready(tokenClaims?: (nonce: string) => Record<string, unknown>) {
    const d = deps();
    const { pending } = await begin(d, "/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10");
    const nonce = pending.nonce ?? "";
    const claims = tokenClaims ? tokenClaims(nonce) : idClaims(config, nonce, NOW);
    const idToken = makeIdToken(claims);
    vi.mocked(d.fetch).mockResolvedValue(
      jsonResponse(200, {
        id_token: idToken,
        access_token: "access-token-value",
        refresh_token: "refresh-token-value",
        expires_in: 1800,
        token_type: "Bearer",
      }),
    );
    return { d, pending, idToken };
  }

  it("exchanges the code with the verifier and keeps only the ID token, in memory", async () => {
    const { d, pending, idToken } = await ready();
    const next = await completeSignIn(config, callback({ code: "auth-code-123", state: pending.state ?? "" }), d);
    expect(next).toBe("/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10");

    const [url, init] = vi.mocked(d.fetch).mock.calls[0] ?? [];
    expect(url).toBe(`${config.cognitoDomain}/oauth2/token`);
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("omit");
    const body = new URLSearchParams(String(init?.body));
    expect(body.get("grant_type")).toBe("authorization_code");
    expect(body.get("code")).toBe("auth-code-123");
    expect(body.get("code_verifier")).toBe(pending.verifier);
    expect(body.get("redirect_uri")).toBe(config.redirectUri);
    expect(body.get("client_id")).toBe(config.clientId);
    expect(body.has("client_secret")).toBe(false);

    const session = getSession(NOW);
    expect(session?.idToken).toBe(idToken);
    expect(JSON.stringify(session)).not.toContain("access-token-value");
    expect(JSON.stringify(session)).not.toContain("refresh-token-value");
    // The one-time values are gone after use.
    expect(d.storage.items.size).toBe(0);
  });

  it("rejects a callback whose state does not match, without calling the token endpoint", async () => {
    const { d } = await ready();
    await expect(
      completeSignIn(config, callback({ code: "auth-code-123", state: "A".repeat(43) }), d),
    ).rejects.toThrow(new SignInError("state_mismatch"));
    expect(d.fetch).not.toHaveBeenCalled();
    expect(getSession(NOW)).toBeNull();
    expect(d.storage.items.size).toBe(0);
  });

  it("rejects a callback with no state or no pending sign-in (login CSRF)", async () => {
    const { d } = await ready();
    await expect(completeSignIn(config, callback({ code: "auth-code-123" }), d)).rejects.toThrow(SignInError);
    // The pending values were consumed by the first attempt: a replay finds nothing.
    await expect(
      completeSignIn(config, callback({ code: "auth-code-123", state: "A".repeat(43) }), d),
    ).rejects.toThrow(new SignInError("no_pending_sign_in"));
    expect(d.fetch).not.toHaveBeenCalled();
  });

  it("rejects a pending sign-in older than ten minutes", async () => {
    const { d, pending } = await ready();
    const late = { ...d, now: () => NOW_MS + 11 * 60 * 1000 };
    await expect(
      completeSignIn(config, callback({ code: "c", state: pending.state ?? "" }), late),
    ).rejects.toMatchObject({ reason: "sign_in_too_old", restartAt: pending.returnTo });
    expect(d.fetch).not.toHaveBeenCalled();
  });

  it("does not offer a restart to an old sign-in with a wrong state", async () => {
    const { d } = await ready();
    const late = { ...d, now: () => NOW_MS + 11 * 60 * 1000 };
    await expect(
      completeSignIn(config, callback({ code: "c", state: "A".repeat(43) }), late),
    ).rejects.toMatchObject({ reason: "state_mismatch", restartAt: null });
  });

  it("rejects an ID token whose nonce does not match", async () => {
    const { d, pending } = await ready(() => idClaims(config, "B".repeat(43), NOW));
    await expect(
      completeSignIn(config, callback({ code: "c", state: pending.state ?? "" }), d),
    ).rejects.toThrow(new IdTokenError("nonce"));
    expect(getSession(NOW)).toBeNull();
  });

  it.each([
    ["iss", { iss: "https://cognito-idp.ap-south-1.amazonaws.com/ap-south-1_OTHER" }],
    ["aud", { aud: "someotherclient" }],
    ["token_use", { token_use: "access" }],
    ["exp", { exp: NOW - 1 }],
  ])("rejects an ID token with a wrong %s", async (reason, extra) => {
    const { d, pending } = await ready((nonce) => idClaims(config, nonce, NOW, extra));
    await expect(
      completeSignIn(config, callback({ code: "c", state: pending.state ?? "" }), d),
    ).rejects.toThrow(new IdTokenError(reason));
    expect(getSession(NOW)).toBeNull();
  });

  it("treats an error from the authorize endpoint as a failed sign-in", async () => {
    const { d, pending } = await ready();
    await expect(
      completeSignIn(config, callback({ error: "access_denied", state: pending.state ?? "" }), d),
    ).rejects.toThrow(new SignInError("authorization_denied"));
    expect(d.fetch).not.toHaveBeenCalled();
  });

  it("fails when the token endpoint refuses the code", async () => {
    const { d, pending } = await ready();
    vi.mocked(d.fetch).mockResolvedValue(jsonResponse(400, { error: "invalid_grant" }));
    await expect(
      completeSignIn(config, callback({ code: "c", state: pending.state ?? "" }), d),
    ).rejects.toThrow(new SignInError("token_exchange_failed"));
  });
});

describe("signOut", () => {
  it("drops the session and ends the managed login session", async () => {
    const d = deps();
    const { pending } = await begin(d);
    vi.mocked(d.fetch).mockResolvedValue(
      jsonResponse(200, { id_token: makeIdToken(idClaims(config, pending.nonce ?? "", NOW)) }),
    );
    await completeSignIn(config, callback({ code: "c", state: pending.state ?? "" }), d);
    expect(getSession(NOW)).not.toBeNull();

    signOut(config, d);
    expect(getSession(NOW)).toBeNull();
    const logout = new URL(d.navigated.at(-1) ?? "");
    expect(logout.origin).toBe(config.cognitoDomain);
    expect(logout.pathname).toBe("/logout");
    expect(logout.searchParams.get("client_id")).toBe(config.clientId);
    expect(logout.searchParams.get("logout_uri")).toBe(config.logoutUri);
  });
});
