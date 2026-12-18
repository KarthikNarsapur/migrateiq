import { createHash } from "node:crypto";
import { describe, expect, it, vi } from "vitest";
import { codeChallengeS256, createCodeVerifier, isValidCodeVerifier, randomToken } from "../src/auth/pkce";

describe("PKCE", () => {
  it("matches the RFC 7636 appendix B example", async () => {
    const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
    expect(await codeChallengeS256(verifier)).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });

  it("creates verifiers of 43 URL-safe characters that differ every time", async () => {
    const seen = new Set<string>();
    for (let i = 0; i < 50; i += 1) {
      const verifier = createCodeVerifier();
      expect(verifier).toMatch(/^[A-Za-z0-9_-]{43}$/);
      expect(isValidCodeVerifier(verifier)).toBe(true);
      seen.add(verifier);
      const expected = createHash("sha256").update(verifier).digest("base64url");
      expect(await codeChallengeS256(verifier)).toBe(expected);
    }
    expect(seen.size).toBe(50);
  });

  it("uses the CSPRNG", () => {
    const spy = vi.spyOn(crypto, "getRandomValues");
    randomToken(32);
    expect(spy).toHaveBeenCalledOnce();
  });

  it("refuses short or malformed verifiers and weak token sizes", async () => {
    await expect(codeChallengeS256("short")).rejects.toThrow(RangeError);
    await expect(codeChallengeS256("a".repeat(42) + "!")).rejects.toThrow(RangeError);
    expect(() => randomToken(8)).toThrow(RangeError);
  });
});
