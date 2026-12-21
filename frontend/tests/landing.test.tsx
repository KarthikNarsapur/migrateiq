/**
 * The public landing page shown to signed-out visitors (src/landing).
 *
 * Both calls to action start the existing Cognito managed login flow (beginSignIn, PKCE), with
 * the same return path the bare sign-in screen used. Signed-in users never see the page. The page
 * loads nothing from another origin and carries no inline style or handler (the CSP allows
 * style-src 'self' and script-src 'self' only).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../src/auth/oauth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/auth/oauth")>();
  return { ...actual, beginSignIn: vi.fn(() => Promise.resolve("")) };
});

import { App } from "../src/App";
import { beginSignIn, SignInError } from "../src/auth/oauth";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLElement | null = null;

function render(element: React.ReactElement): HTMLElement {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(element));
  return container;
}

function buttonsNamed(view: HTMLElement, name: RegExp): HTMLButtonElement[] {
  return [...view.querySelectorAll("button")].filter((b) => name.test(b.textContent ?? ""));
}

beforeEach(() => {
  vi.mocked(beginSignIn).mockClear();
  vi.mocked(beginSignIn).mockImplementation(() => Promise.resolve(""));
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

describe("landing page (signed out)", () => {
  it("renders for signed-out visitors with one h1 and the page landmarks", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.querySelectorAll("h1")).toHaveLength(1);
    expect(view.querySelector("h1")?.textContent).toMatch(/AWS/);
    expect(view.querySelectorAll("main")).toHaveLength(1);
    expect(view.querySelector("header nav")).not.toBeNull();
    expect(view.querySelector("footer")).not.toBeNull();
    for (const id of ["how-it-works", "features", "what-you-get", "security", "faq"]) {
      expect(view.querySelector(`section#${id}`), id).not.toBeNull();
    }
    expect(view.textContent).toContain("by CloudThat");
    expect(view.querySelector("input[type=file]")).toBeNull();
  });

  it("offers Sign in and Get started, and both start the existing managed login flow", () => {
    const config = testConfig();
    const view = render(<App config={config} signInError={null} />);
    const signIn = buttonsNamed(view, /^Sign in$/);
    const getStarted = buttonsNamed(view, /^Get started/);
    expect(signIn.length).toBeGreaterThanOrEqual(1);
    expect(getStarted.length).toBeGreaterThanOrEqual(2); // nav and hero at least
    for (const button of [...signIn, ...getStarted]) {
      act(() => button.click());
    }
    const calls = vi.mocked(beginSignIn).mock.calls;
    expect(calls).toHaveLength(signIn.length + getStarted.length);
    for (const [usedConfig, returnTo] of calls) {
      expect(usedConfig).toBe(config);
      expect(returnTo).toBe("/");
    }
  });

  it("keeps the deep-link return path for a signed-out assessment URL", () => {
    const id = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
    window.history.replaceState(null, "", `/assessments/${id}`);
    const view = render(<App config={testConfig()} signInError={null} />);
    const [signIn] = buttonsNamed(view, /^Sign in$/);
    act(() => signIn?.click());
    expect(vi.mocked(beginSignIn).mock.calls[0]?.[1]).toBe(`/assessments/${id}`);
  });

  it("shows a sign-in error from the redirect, and a failure to start sign-in, as a generic alert", async () => {
    const view = render(<App config={testConfig()} signInError={new SignInError("state_mismatch")} />);
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Sign-in could not be completed");

    vi.mocked(beginSignIn).mockImplementation(() => Promise.reject(new SignInError("x")));
    const [getStarted] = buttonsNamed(view, /^Get started/);
    act(() => getStarted?.click());
    expect(view.querySelector("[role=alert]")).toBeNull(); // cleared on a new attempt
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Sign-in could not be completed");
  });

  it("loads nothing from another origin and has no inline style or handler", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    const html = view.innerHTML;
    expect(html).not.toMatch(/https?:\/\//i);
    expect(html).not.toMatch(/\sstyle=/i);
    expect(html).not.toMatch(/\son[a-z]+=/i);
    expect(view.querySelector("img, iframe, script, link, object, embed")).toBeNull();
    for (const anchor of view.querySelectorAll("a")) {
      const href = anchor.getAttribute("href") ?? "";
      expect(href, href).toMatch(/^#[a-z-]+$/);
      expect(view.querySelector(href), href).not.toBeNull();
    }
  });

  it("labels the navigation and hides decorative icons from assistive technology", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    for (const nav of view.querySelectorAll("nav")) {
      expect(nav.getAttribute("aria-label")).toBeTruthy();
    }
    for (const svg of view.querySelectorAll("svg")) {
      const decorative = svg.getAttribute("aria-hidden") === "true";
      const labelled = svg.getAttribute("role") === "img" && Boolean(svg.getAttribute("aria-label"));
      expect(decorative || labelled).toBe(true);
      expect(svg.getAttribute("focusable")).toBe("false");
    }
    const skip = view.querySelector("a.skip-link");
    expect(skip?.getAttribute("href")).toBe("#main");
    expect(view.querySelector("main#main")).not.toBeNull();
  });

  it("answers the FAQ with native disclosure elements", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    const faq = view.querySelector("section#faq");
    const items = faq?.querySelectorAll("details > summary") ?? [];
    expect(items.length).toBeGreaterThanOrEqual(4);
    expect(faq?.textContent).toMatch(/BYOL/);
    expect(faq?.textContent).toMatch(/powered-off/i);
    expect(faq?.textContent).toMatch(/ap-south-1/);
  });
});

describe("landing page (signed in)", () => {
  it("is never shown: signed-in users go straight to the app", () => {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: "user@example.com" });
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.querySelector("section#how-it-works")).toBeNull();
    expect(buttonsNamed(view, /^Get started/)).toHaveLength(0);
    expect(view.querySelector("input[type=file]")).not.toBeNull();
  });
});
