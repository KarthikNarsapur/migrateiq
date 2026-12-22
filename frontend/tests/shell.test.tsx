/** The signed-in frame (src/shell) and the upload screen: drawer, sign out, drop zone. Menu: nav.test.tsx. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../src/auth/oauth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/auth/oauth")>();
  return { ...actual, signOut: vi.fn() };
});

import { App } from "../src/App";
import { signOut } from "../src/auth/oauth";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { MAX_SERVERS } from "../src/components/UploadScreen";
import { resetThemeChoice } from "../src/landing/theme";
import { REGION_GROUPS } from "../src/regions";
import { choose, pageRequests, regionsNamed, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const UPLOAD = "/on-prem/new";
let root: Root | null = null;
let container: HTMLElement | null = null;

function render({ signedIn = true, path = "/" } = {}): HTMLElement {
  if (signedIn) {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: "user@example.com" });
  }
  window.history.replaceState(null, "", path);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<App config={testConfig()} signInError={null} />));
  return container;
}

/** Answer the shell's width query only; the returned function changes the width. */
function screen(compact: boolean): (compact: boolean) => void {
  let matches = compact;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return query.includes("max-width") && matches;
    },
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  }));
  return (next) => {
    matches = next;
    act(() => listeners.forEach((fn) => fn()));
  };
}

function get<T extends HTMLElement>(view: HTMLElement, selector: string): T {
  const found = view.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
}

function button(view: HTMLElement, label: string): HTMLButtonElement {
  const found = [...view.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`no button ${label}`);
  return found;
}

const menuButton = (view: HTMLElement) => get<HTMLButtonElement>(view, "button[aria-controls=app-sidebar]");
const sidebar = (view: HTMLElement) => get(view, "#app-sidebar");
const firstItem = (view: HTMLElement) => get<HTMLAnchorElement>(view, "nav[aria-label=Main] a");

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  resetThemeChoice();
  vi.mocked(signOut).mockClear();
  window.history.replaceState(null, "", "/");
});

describe("sidebar menu", () => {
  it.each(["/", UPLOAD, `/assessments/${ID}`])("frames %s with one h1 and one main", (path) => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    const view = render({ path });
    expect(view.querySelectorAll("h1")).toHaveLength(1);
    expect(view.querySelectorAll("main")).toHaveLength(1);
    expect(get(view, "a.skip-link").getAttribute("href")).toBe("#main");
    expect(view.querySelector("main#main")).not.toBeNull();
  });

  it("goes to the overview from an assessment and moves the focus to the main region", () => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    const view = render({ path: `/assessments/${ID}` });
    act(() => firstItem(view).click());
    expect(window.location.pathname).toBe("/");
    expect(get(view, "h1").textContent).toBe("On-Prem to AWS");
    expect(document.activeElement).toBe(get(view, "main"));
  });

  it("is absent when signed out, and goes away with the session", () => {
    const view = render({ signedIn: false });
    expect(view.querySelector("#app-sidebar")).toBeNull();
    expect(view.textContent).not.toContain("On-Prem to AWS");
    act(() => setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null }));
    expect(view.querySelector("#app-sidebar")).not.toBeNull();
    act(() => clearSession());
    expect(view.querySelector("#app-sidebar")).toBeNull();
  });

  it("collapses to icons on wide screens and keeps the item's name", () => {
    const view = render();
    expect(menuButton(view).getAttribute("aria-expanded")).toBe("true");
    act(() => menuButton(view).click());
    expect(menuButton(view).getAttribute("aria-expanded")).toBe("false");
    expect(firstItem(view).textContent).toBe("On-Prem to AWS");
    expect(sidebar(view).hasAttribute("inert")).toBe(false);
    expect(sidebar(view).getAttribute("role")).toBeNull();
  });
});

/** Dispatch a drag event carrying these types; returns whether the app took it over. */
function drag(name: "dragover" | "drop", types: string[], target: Element): boolean {
  const event = new Event(name, { bubbles: true, cancelable: true });
  Object.defineProperty(event, "dataTransfer", { value: { files: [], types } });
  target.dispatchEvent(event);
  return event.defaultPrevented;
}

describe("a file dropped outside the drop zone", () => {
  it.each(["/", UPLOAD, `/assessments/${ID}`])("cannot navigate away from %s, and text still drops", (path) => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    render({ path });
    for (const name of ["dragover", "drop"] as const) {
      expect(drag(name, ["Files"], document.body), name).toBe(true);
      expect(drag(name, ["text/plain"], document.body), name).toBe(false);
    }
    act(() => root?.unmount());
    expect(drag("drop", ["Files"], document.body)).toBe(false);
  });
});

describe("scroll position on navigation", () => {
  const page = document.documentElement;
  afterEach(() => {
    page.scrollTop = 0;
  });

  it("opens a page reached in the app at its top, focused without scrolling", () => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    const view = render({ path: `/assessments/${ID}` });
    const focus = vi.spyOn(get(view, "main"), "focus");
    page.scrollTop = 357;
    act(() => firstItem(view).click());
    expect(page.scrollTop).toBe(0);
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  it("leaves the scroll position to the browser on Back", async () => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    const view = render({ path: `/assessments/${ID}` });
    act(() => firstItem(view).click());
    const focus = vi.spyOn(get(view, "main"), "focus");
    page.scrollTop = 357;
    await act(async () => {
      window.history.back();
      await new Promise((done) => setTimeout(done, 50));
    });
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
    expect(page.scrollTop).toBe(357);
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });
});

describe("progress stages", () => {
  it("is at Results, not sizing, while the finished document is still loading", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout"] });
    try {
      const answers = [{ status: "QUEUED", assessment_id: ID }, { status: "COMPLETED", assessment_id: ID }];
      vi.spyOn(window, "fetch").mockImplementation((input) => {
        const body = String(input).endsWith(ID) ? answers.shift() : undefined;
        return body ? Promise.resolve(new Response(JSON.stringify(body))) : new Promise(() => undefined);
      });
      const view = render({ path: `/assessments/${ID}` });
      const current = () => view.querySelector("[aria-current=step]")?.textContent;
      await act(() => vi.advanceTimersByTimeAsync(100));
      expect(current()).toContain("Sizing and pricing");
      await act(() => vi.advanceTimersByTimeAsync(3_100));
      expect(current()).toContain("Results");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("account", () => {
  it.each([false, true])("shows the email once and signs out (compact: %s)", (compact) => {
    screen(compact);
    const view = render();
    expect(view.textContent?.split("user@example.com")).toHaveLength(2);
    act(() => button(view, "Sign out").click());
    expect(vi.mocked(signOut)).toHaveBeenCalledTimes(1);
  });
});

describe("drawer on small screens", () => {
  function open(view: HTMLElement): void {
    menuButton(view).focus();
    act(() => menuButton(view).click());
  }

  function expectClosed(view: HTMLElement): void {
    expect(menuButton(view).getAttribute("aria-expanded")).toBe("false");
    expect(sidebar(view).hasAttribute("inert")).toBe(true);
    expect(sidebar(view).getAttribute("role")).toBeNull();
    expect(get(view, "main").hasAttribute("inert")).toBe(false);
    expect(get(view, "header").hasAttribute("inert")).toBe(false);
  }

  it("starts closed and out of reach", () => {
    screen(true);
    expectClosed(render());
  });

  it("opens as a modal dialog: focus inside, everything else inert", () => {
    screen(true);
    const view = render();
    open(view);
    expect(menuButton(view).getAttribute("aria-expanded")).toBe("true");
    expect(sidebar(view).getAttribute("role")).toBe("dialog");
    expect(sidebar(view).getAttribute("aria-modal")).toBe("true");
    expect(sidebar(view).getAttribute("aria-label")).toBeTruthy();
    expect(sidebar(view).hasAttribute("inert")).toBe(false);
    expect(sidebar(view).contains(document.activeElement)).toBe(true);
    for (const selector of ["main", "header", "a.skip-link"]) {
      expect(get(view, selector).hasAttribute("inert"), selector).toBe(true);
    }
  });

  it.each<[string, (view: HTMLElement) => void]>([
    ["Escape", () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))],
    ["the close button", (view) => get(view, "button[aria-label='Close menu']").click()],
    ["the scrim", (view) => get(view, ".app-scrim").click()],
    ["the item for the page already shown", (view) => firstItem(view).click()],
  ])("closes with %s and gives the focus back", (_, close) => {
    screen(true);
    const view = render();
    open(view);
    act(() => close(view));
    expectClosed(view);
    expect(document.activeElement).toBe(menuButton(view));
  });

  it("closes on navigation and moves the focus to the new page", () => {
    vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
    screen(true);
    const view = render({ path: `/assessments/${ID}` });
    open(view);
    act(() => firstItem(view).click());
    expect(window.location.pathname).toBe("/");
    expectClosed(view);
    expect(document.activeElement).toBe(get(view, "main"));
  });

  it("does not leave the page inert, or reopen, when the window grows and shrinks", () => {
    const resize = screen(true);
    const view = render();
    open(view);
    resize(false);
    expect(get(view, "main").hasAttribute("inert")).toBe(false);
    expect(sidebar(view).hasAttribute("inert")).toBe(false);
    resize(true);
    expectClosed(view);
  });
});

describe("upload screen", () => {
  function drop(view: HTMLElement, files: File[]): void {
    const event = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "dataTransfer", { value: { files, types: ["Files"] } });
    act(() => void get(view, ".dropzone").dispatchEvent(event));
    expect(event.defaultPrevented).toBe(true);
  }

  function setCost(view: HTMLElement, value: string): void {
    const input = get<HTMLInputElement>(view, "#cost");
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    act(() => void input.dispatchEvent(new Event("input", { bubbles: true })));
  }

  async function submit(view: HTMLElement): Promise<void> {
    await act(async () => {
      button(view, "Upload and assess").click();
      await new Promise((done) => setTimeout(done, 20));
    });
  }

  it("shows a dropped file, and removes it", () => {
    const view = render({ path: UPLOAD });
    drop(view, [new File(["a,b\n"], "estate.csv", { type: "text/csv" })]);
    expect(get(view, ".chosen-file").textContent).toContain("estate.csv");
    expect(get(view, ".chosen-file").textContent).toContain("4 bytes");
    act(() => button(view, "Remove file").click());
    expect(view.querySelector(".chosen-file")).toBeNull();
    expect(document.activeElement).toBe(get(view, "input[type=file]"));
  });

  it("checks a dropped file with the same guard as a picked one, before any request", async () => {
    const fetchMock = vi.spyOn(window, "fetch");
    const view = render({ path: UPLOAD });
    // The name says .xlsx, the content is not a zip archive: only checkFile's byte check sees it.
    drop(view, [new File(["not a zip"], "estate.xlsx")]);
    setCost(view, "12500");
    choose(get<HTMLSelectElement>(view, "#region"), "eu-west-1");
    await submit(view);
    expect(get(view, "[role=alert]").textContent).toContain("Choose an RVTools .xlsx export or a .csv file.");
    expect(get(view, "input[type=file]").getAttribute("aria-invalid")).toBe("true");
    expect(pageRequests(fetchMock.mock.calls)).toEqual([]);
  });

  it("refuses several files at once", () => {
    const view = render({ path: UPLOAD });
    drop(view, [new File(["a"], "a.csv"), new File(["b"], "b.csv")]);
    expect(get(view, "[role=alert]").textContent).toContain("one file at a time");
    expect(view.querySelector(".chosen-file")).toBeNull();
  });

  it("highlights the drop zone for files only", () => {
    const view = render({ path: UPLOAD });
    act(() => void drag("dragover", ["text/plain"], get(view, ".dropzone")));
    expect(view.querySelector(".dropzone-over")).toBeNull();
    act(() => void drag("dragover", ["Files"], get(view, ".dropzone")));
    expect(view.querySelector(".dropzone-over")).not.toBeNull();
  });

  it("names no region outside the list to choose from", () => {
    const view = render({ path: UPLOAD });
    get(view, "#region").remove();
    expect(regionsNamed(view)).toEqual([]);
  });

  it("asks for a region: labelled, required, grouped, and none preselected", () => {
    const view = render({ path: UPLOAD });
    const select = get<HTMLSelectElement>(view, "#region");
    expect(get(view, "label[for=region]").textContent).toBe("AWS Region for prices");
    expect(select.required).toBe(true);
    expect(select.value).toBe("");
    expect(select.selectedOptions[0]?.textContent).toBe("Choose a region");
    expect(select.selectedOptions[0]?.disabled).toBe(true);
    const codes = [...select.querySelectorAll("optgroup option")].map((o) => (o as HTMLOptionElement).value);
    expect(new Set(codes)).toEqual(new Set(REGION_GROUPS.flatMap((g) => g.regions.map((r) => r.code))));
    expect(codes.length).toBe(new Set(codes).size);
    expect(select.textContent).toContain("Asia Pacific (Mumbai), ap-south-1");
    for (const id of select.getAttribute("aria-describedby")?.split(" ") ?? []) {
      if (id !== "region-problem") get(view, `#${id}`);
    }
  });

  it("refuses to go on without a region, at its field and before any request, until one is chosen", async () => {
    const fetchMock = vi.spyOn(window, "fetch");
    const view = render({ path: UPLOAD });
    drop(view, [new File(["a,b\n"], "estate.csv", { type: "text/csv" })]);
    setCost(view, "12500");
    await submit(view);
    const select = get<HTMLSelectElement>(view, "#region");
    expect(get(view, "#region-problem").textContent).toContain("Choose the AWS Region whose prices to use.");
    expect(select.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(select);
    expect(pageRequests(fetchMock.mock.calls)).toEqual([]);
    choose(select, "sa-east-1");
    expect(select.value).toBe("sa-east-1");
    expect(view.querySelector("#region-problem")).toBeNull();
    expect(select.getAttribute("aria-invalid")).toBe("false");
  });

  it("does not promise an instance type for every server", () => {
    const view = render({ path: UPLOAD });
    expect(view.textContent).toContain("matched to an EC2 instance type where one fits");
    expect(view.textContent).toContain("Servers that cannot be sized are listed");
  });

  it("puts a refused cost next to its field, with the focus on it", async () => {
    const view = render({ path: UPLOAD });
    drop(view, [new File(["a,b\n"], "estate.csv", { type: "text/csv" })]);
    setCost(view, "12,500");
    await submit(view);
    const input = get(view, "#cost");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(input);
    expect(get(view, "#cost-problem").textContent).toContain("plain number");
  });

  it("states the parser's own server limit", () => {
    const parser = readFileSync(
      resolve(import.meta.dirname, "../../backend/src/migrateiq/core/inventory.py"),
      "utf8",
    );
    expect(Number(/^MAX_ROWS = (\d+)$/m.exec(parser)?.[1])).toBe(MAX_SERVERS);
    expect(render({ path: UPLOAD }).textContent).toContain("Up to 5,000 servers");
  });
});
