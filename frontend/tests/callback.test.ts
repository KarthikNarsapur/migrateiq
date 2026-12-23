import { describe, expect, it, vi } from "vitest";
import { finishRedirect, openSession } from "../src/auth/callback";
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

describe("openSession", () => {
  const PAGE = "/aws-to-aws/history";

  it("leaves for the managed login from a page behind the sign-in, not from the public page", async () => {
    const finish = vi.fn(async () => null);
    const resume = vi.fn(async (_c: unknown, path: string) => path !== "/");
    expect(await openSession(config, null, PAGE, finish, resume)).toEqual({ leaving: true, error: null });
    expect(await openSession(config, null, "/", finish, resume)).toEqual({ leaving: false, error: null });
    expect(resume.mock.calls.map(([, path]) => path)).toEqual([PAGE, "/"]);
    expect(finish).not.toHaveBeenCalled();
  });

  it("shows the public page with the error when the browser blocks the redirect's storage", async () => {
    const blocked = new Error("blocked");
    const resume = vi.fn(() => Promise.reject(blocked));
    expect(await openSession(config, null, PAGE, undefined, resume)).toEqual({ leaving: false, error: blocked });
  });

  it("shows the app after a good redirect and the error after a bad one, without another sign-in", async () => {
    const resume = vi.fn(async () => true);
    for (const error of [null, new SignInError("authorization_denied"), new SignInError("state_mismatch")]) {
      expect(await openSession(config, HREF, "/", async () => error, resume)).toEqual({ leaving: false, error });
    }
    expect(resume).not.toHaveBeenCalled();
  });

  it("starts again for the same page when only the time limit was over", async () => {
    const late = new SignInError("sign_in_too_old", PAGE);
    const resume = vi.fn(async () => true);
    expect((await openSession(config, HREF, "/", async () => late, resume)).leaving).toBe(true);
    expect(resume).toHaveBeenCalledWith(config, PAGE);
  });
});
