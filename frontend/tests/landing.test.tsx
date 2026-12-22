/**
 * The public landing page shown to signed-out visitors (src/landing).
 *
 * Both calls to action start the existing Cognito managed login flow (beginSignIn / beginSignUp, PKCE), with
 * the same return path the bare sign-in screen used. Signed-in users never see the page. The page
 * loads nothing from another origin and carries no inline style or handler (the CSP allows
 * style-src 'self' and script-src 'self' only).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../src/auth/oauth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/auth/oauth")>();
  return {
    ...actual,
    beginSignIn: vi.fn(() => Promise.resolve("")),
    beginSignUp: vi.fn(() => Promise.resolve("")),
  };
});

import { App } from "../src/App";
import { beginSignIn, beginSignUp, SignInError } from "../src/auth/oauth";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { resetThemeChoice } from "../src/landing/theme";
import { regionsNamed, testConfig } from "./helpers";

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
  vi.mocked(beginSignUp).mockClear();
  vi.mocked(beginSignUp).mockImplementation(() => Promise.resolve(""));
  vi.mocked(beginSignIn).mockImplementation(() => Promise.resolve(""));
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  resetThemeChoice();
  window.history.replaceState(null, "", "/");
});

describe("landing page (signed out)", () => {
  it("renders for signed-out visitors with one h1 and the page landmarks", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.querySelectorAll("h1")).toHaveLength(1);
    expect(view.querySelector("h1")?.textContent).toBe("MigrateIQ");
    expect(view.querySelectorAll("main")).toHaveLength(1);
    expect(view.querySelector("header nav")).not.toBeNull();
    expect(view.querySelector("footer")).not.toBeNull();
    for (const id of ["capabilities", "how-it-works", "what-you-get", "security", "faq"]) {
      expect(view.querySelector(`section#${id}`), id).not.toBeNull();
    }
    expect(view.querySelector("footer")?.textContent).toContain("by CloudThat");
    expect(view.querySelector("footer")?.textContent).toContain("© 2026 CloudThat Technologies");
    expect(view.querySelectorAll("section#capabilities li.lp-card")).toHaveLength(8);
    expect(view.querySelector("input[type=file]")).toBeNull();
  });

  it("sends Login and Sign in to sign-in, and Signup, Get Started and Sign up to sign-up", () => {
    const config = testConfig();
    const view = render(<App config={config} signInError={null} />);
    const nav = view.querySelector("header") as HTMLElement;
    expect(buttonsNamed(nav, /^Login$/)).toHaveLength(1);
    expect(buttonsNamed(nav, /^Signup$/)).toHaveLength(1);
    const signIns = buttonsNamed(view, /^(Login|Sign in)$/);
    const signUps = buttonsNamed(view, /^(Signup|Get Started|Sign up)$/);
    // header Login, final Login, footer Sign in; header Signup, hero + final Get Started, footer Sign up
    expect(signIns).toHaveLength(3);
    expect(signUps).toHaveLength(4);
    for (const button of signIns) act(() => button.click());
    expect(vi.mocked(beginSignUp)).not.toHaveBeenCalled();
    for (const button of signUps) act(() => button.click());
    for (const mock of [vi.mocked(beginSignIn), vi.mocked(beginSignUp)]) {
      for (const [usedConfig, returnTo] of mock.mock.calls) {
        expect(usedConfig).toBe(config);
        expect(returnTo).toBe("/");
      }
    }
    expect(vi.mocked(beginSignIn)).toHaveBeenCalledTimes(3);
    expect(vi.mocked(beginSignUp)).toHaveBeenCalledTimes(4);
  });

  it("hides Signup and Sign up when selfSignUpEnabled is false, and Get Started then signs in", () => {
    const view = render(<App config={{ ...testConfig(), selfSignUpEnabled: false }} signInError={null} />);
    expect(buttonsNamed(view, /^(Signup|Sign up)$/)).toHaveLength(0);
    expect(view.textContent).not.toContain("Create an account");
    expect(buttonsNamed(view, /^(Login|Sign in)$/)).toHaveLength(3);
    for (const button of buttonsNamed(view, /^Get Started/)) act(() => button.click());
    expect(vi.mocked(beginSignUp)).not.toHaveBeenCalled();
    expect(vi.mocked(beginSignIn)).toHaveBeenCalledTimes(2);
  });

  it("keeps the signed-out assessment path for sign-up too", () => {
    const id = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
    window.history.replaceState(null, "", `/assessments/${id}`);
    const view = render(<App config={testConfig()} signInError={null} />);
    const [signUp] = buttonsNamed(view, /^Signup$/);
    act(() => signUp?.click());
    expect(vi.mocked(beginSignUp).mock.calls[0]?.[1]).toBe(`/assessments/${id}`);
  });

  it("toggles between light and dark themes, starting from the system preference", () => {
    const listeners: Array<() => void> = [];
    const query = {
      matches: true,
      addEventListener: (_: string, fn: () => void) => listeners.push(fn),
      removeEventListener: vi.fn(),
    };
    vi.stubGlobal("matchMedia", vi.fn(() => query));
    const view = render(<App config={testConfig()} signInError={null} />);
    const landing = view.querySelector(".landing") as HTMLElement;
    const toggle = view.querySelector("button[aria-label='Dark mode']") as HTMLButtonElement;
    expect(landing.dataset.theme).toBe("dark");
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    act(() => toggle.click());
    expect(landing.dataset.theme).toBe("light");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    // An explicit choice wins over later system changes.
    query.matches = true;
    expect(listeners.length).toBeGreaterThan(0);
    act(() => listeners.forEach((fn) => fn()));
    expect(landing.dataset.theme).toBe("light");
    expect(vi.mocked(beginSignIn)).not.toHaveBeenCalled();
  });

  it.each([
    { reduced: false, wipes: 1 },
    { reduced: true, wipes: 0 },
  ])("switches theme with $wipes wipe(s) when reduced motion is $reduced", async ({ reduced, wipes }) => {
    vi.stubGlobal("matchMedia", (media: string) => ({
      matches: media.includes("reduced-motion") && reduced,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const view = render(<App config={testConfig()} signInError={null} />);
    const landing = view.querySelector(".landing") as HTMLElement;
    let finish = (): void => undefined;
    const finished = new Promise<void>((resolve) => (finish = resolve));
    const themesInWipe: Array<string | undefined> = [];
    const start = vi.fn((update: () => void) => {
      update();
      themesInWipe.push(landing.dataset.theme);
      return { ready: Promise.resolve(), finished };
    });
    const animate = vi.fn();
    const toggle = view.querySelector("button[aria-label='Dark mode']") as HTMLButtonElement;
    toggle.getBoundingClientRect = () => new DOMRect(window.innerWidth - 50, 10, 40, 40);
    Object.defineProperty(document.documentElement, "animate", { value: animate, configurable: true });
    Object.defineProperty(document, "startViewTransition", { value: start, configurable: true });
    try {
      await act(async () => toggle.click());
      expect(landing.dataset.theme).toBe("dark");
      // During a wipe the theme still changes, but no second transition starts (it crashes Chromium).
      await act(async () => toggle.click());
      expect(landing.dataset.theme).toBe("light");
      expect(start).toHaveBeenCalledTimes(wipes);
      await act(async () => finish());
      await act(async () => toggle.click());
      expect(landing.dataset.theme).toBe("dark");
    } finally {
      Reflect.deleteProperty(document.documentElement, "animate");
      Reflect.deleteProperty(document, "startViewTransition");
    }
    expect(start).toHaveBeenCalledTimes(wipes * 2);
    expect(themesInWipe).toEqual(reduced ? [] : ["dark", "dark"]); // rendered before the browser's snapshot
    expect(animate).toHaveBeenCalledTimes(wipes * 2);
    if (!reduced) {
      const [frames, options] = animate.mock.calls[0] as [{ clipPath: string[] }, { pseudoElement: string }];
      const [x, y] = [window.innerWidth - 30, 30]; // the button's centre
      const radius = Math.hypot(x, window.innerHeight - y); // to the farthest corner
      expect(frames.clipPath).toEqual([`circle(0 at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`]);
      expect(options.pseudoElement).toBe("::view-transition-new(root)");
    }
  });

  it("defaults to light without matchMedia, and follows a system change before any choice", () => {
    const first = render(<App config={testConfig()} signInError={null} />);
    expect((first.querySelector(".landing") as HTMLElement).dataset.theme).toBe("light");
    act(() => root?.unmount());
    first.remove();

    const listeners: Array<() => void> = [];
    const query = { matches: false, addEventListener: (_: string, fn: () => void) => listeners.push(fn), removeEventListener: vi.fn() };
    vi.stubGlobal("matchMedia", vi.fn(() => query));
    const view = render(<App config={testConfig()} signInError={null} />);
    const landing = view.querySelector(".landing") as HTMLElement;
    expect(landing.dataset.theme).toBe("light");
    query.matches = true;
    act(() => listeners.forEach((fn) => fn()));
    expect(landing.dataset.theme).toBe("dark");
  });

  it("keeps the deep-link return path for a signed-out assessment URL", () => {
    const id = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
    window.history.replaceState(null, "", `/assessments/${id}`);
    const view = render(<App config={testConfig()} signInError={null} />);
    const [signIn] = buttonsNamed(view, /^Login$/);
    act(() => signIn?.click());
    expect(vi.mocked(beginSignIn).mock.calls[0]?.[1]).toBe(`/assessments/${id}`);
  });

  it("shows a sign-in error from the redirect, and a failure to start sign-in, as a generic alert", async () => {
    const view = render(<App config={testConfig()} signInError={new SignInError("state_mismatch")} />);
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Sign-in could not be completed");

    vi.mocked(beginSignUp).mockImplementation(() => Promise.reject(new SignInError("x")));
    const [getStarted] = buttonsNamed(view, /^Get Started/);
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
    expect(faq?.textContent).toMatch(/Powered-off and suspended VMs.*left out of the total.*listed separately/);
    expect(faq?.textContent).toMatch(/A CSV carries no power state, so every row counts as running/);
    expect(faq?.textContent).not.toMatch(/currently included in the estimate/);
    expect(faq?.textContent).toMatch(/5,000/);
    expect(faq?.textContent).toMatch(/Not available/);
    expect(faq?.textContent).toMatch(/You choose the AWS Region/);
    expect(faq?.textContent).toMatch(/For an existing AWS account, it is the \.json file that our read-only script writes/);
    expect(faq?.textContent).toMatch(/MigrateIQ shows what is in it and what it costs/);
  });
});

describe("landing page claims", () => {
  it("promises the prices of no particular region", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(regionsNamed(view)).toEqual([]);
  });

  it("does not promise an instance type for every server", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.textContent).toMatch(/where one fits/);
    expect(view.textContent).not.toMatch(/EC2 instance type and EBS storage for every server|sizes every server/);
  });
});

describe("landing page (signed in)", () => {
  it("is never shown: signed-in users go straight to the app", () => {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: "user@example.com" });
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.querySelector("section#how-it-works")).toBeNull();
    expect(buttonsNamed(view, /^Get Started/)).toHaveLength(0);
    expect(view.querySelector(".landing")).toBeNull();
    expect(view.querySelector("h1")?.textContent).toBe("On-Prem to AWS");
  });
});

describe("failure to start the redirect", () => {
  it("shows the same generic alert when sign-in fails to start from Login", async () => {
    vi.mocked(beginSignIn).mockImplementation(() => Promise.reject(new SignInError("x")));
    const view = render(<App config={testConfig()} signInError={null} />);
    const [login] = buttonsNamed(view, /^Login$/);
    act(() => login?.click());
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Sign-in could not be completed");
  });

  it("shows the same generic alert when sign-up fails to start from Signup", async () => {
    vi.mocked(beginSignUp).mockImplementation(() => Promise.reject(new SignInError("x")));
    const view = render(<App config={testConfig()} signInError={null} />);
    const [signup] = buttonsNamed(view, /^Signup$/);
    act(() => signup?.click());
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Sign-in could not be completed");
  });
});
