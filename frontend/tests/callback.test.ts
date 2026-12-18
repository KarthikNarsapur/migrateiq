import { describe, expect, it } from "vitest";
import { finishRedirect } from "../src/auth/callback";
import { SignInError } from "../src/auth/oauth";
import { testConfig } from "./helpers";

const config = testConfig();
const HREF = `${config.redirectUri}?code=secret-code-123&state=${"A".repeat(43)}`;

describe("finishRedirect", () => {
  it("removes the code from the address bar before the exchange starts", async () => {
    const events: string[] = [];
    const error = await finishRedirect(config, {
      href: HREF,
      replaceUrl: (path) => events.push(`replace ${path}`),
      complete: async (_c, url) => {
        events.push(`exchange ${url === HREF ? "with captured url" : url}`);
        return "/assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
      },
    });
    expect(error).toBeNull();
    expect(events).toEqual([
      "replace /",
      "exchange with captured url",
      "replace /assessments/0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10",
    ]);
  });

  it("leaves the address bar at / and returns the error when sign-in fails", async () => {
    const replaced: string[] = [];
    const failure = new SignInError("state_mismatch");
    const error = await finishRedirect(config, {
      href: HREF,
      replaceUrl: (path) => replaced.push(path),
      complete: async () => {
        throw failure;
      },
    });
    expect(error).toBe(failure);
    expect(replaced).toEqual(["/"]);
  });

  it("uses the real history by default", async () => {
    window.history.replaceState(null, "", `/auth/callback?code=secret-code-123&state=x`);
    const pending = finishRedirect(config);
    expect(window.location.search).toBe("");
    expect(window.location.pathname).toBe("/");
    await expect(pending).resolves.toBeInstanceOf(SignInError);
  });
});
