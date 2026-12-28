/** The four migration options in the menu, the overview page and the paths behind them. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { CSV_COLUMNS, CSV_ENVIRONMENTS } from "../src/components/OverviewScreen";
import { parseRoute, pathFor, type Route } from "../src/router";
import { jsonResponse, pageRequests, regionsNamed, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const UPLOAD = "/on-prem/new";
const HISTORY = "/on-prem/history";
const OPTIONS = ["On-Prem to AWS", "AWS to AWS", "Azure to AWS", "GCP to AWS"];
const LATER = OPTIONS.slice(3);
let root: Root | null = null;
let container: HTMLElement | null = null;
let fetchMock: ReturnType<typeof vi.spyOn>;

function render(path = "/"): HTMLElement {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
  window.history.replaceState(null, "", path);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<App config={testConfig()} signInError={null} />));
  return container;
}

function small(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width"),
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

function get<T extends HTMLElement>(view: HTMLElement, selector: string): T {
  const found = view.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
}

const groups = (view: HTMLElement) => [...view.querySelectorAll<HTMLElement>("nav[aria-label=Main] > ul > li")];
function group(view: HTMLElement, label: string): HTMLElement {
  const found = groups(view)[OPTIONS.indexOf(label)];
  if (!found) throw new Error(`no option ${label}`);
  return found;
}
const toggle = (view: HTMLElement, label: string) => get<HTMLButtonElement>(group(view, label), "button[aria-expanded]");
const entries = (view: HTMLElement, label: string) => get(group(view, label), "ul");
const expanded = (view: HTMLElement) =>
  OPTIONS.filter((label) => {
    const open = toggle(view, label).getAttribute("aria-expanded") === "true";
    expect(entries(view, label).hidden, label).toBe(!open);
    return open;
  });
const current = (view: HTMLElement) =>
  [...view.querySelectorAll("nav[aria-label=Main] [aria-current]")].map((el) => [
    el.textContent,
    el.getAttribute("aria-current"),
  ]);
const link = (view: HTMLElement, href: string) => get<HTMLAnchorElement>(view, `nav[aria-label=Main] a[href="${href}"]`);
const h1 = (view: HTMLElement) => get(view, "h1").textContent;

beforeEach(() => {
  fetchMock = vi.spyOn(window, "fetch").mockReturnValue(new Promise(() => undefined));
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

describe("routes", () => {
  it.each<[string, Route]>([
    ["/", { name: "overview" }],
    [UPLOAD, { name: "upload" }],
    [HISTORY, { name: "history" }],
    ["/aws-to-aws", { name: "aws-to-aws" }],
    ["/aws-to-aws/history", { name: "aws-history" }],
    ["/aws-to-aws/connect", { name: "aws-connect" }],
    ["/azure-to-aws", { name: "azure-to-aws" }],
    ["/azure-to-aws/history", { name: "azure-history" }],
    ["/azure-to-aws/connect", { name: "azure-connect" }],
    ["/gcp-to-aws", { name: "gcp-to-aws" }],
    [`/assessments/${ID}`, { name: "assessment", assessmentId: ID }],
  ])("%s goes both ways", (path, route) => {
    expect(parseRoute(path)).toEqual(route);
    expect(pathFor(route)).toBe(path);
  });

  it.each(["/x", "/aws-to-aws/", "/aws-to-aws/new", "/aws-to-aws/history/", "/azure-to-aws/connect/", "/azure-to-aws/new", "/gcp-to-aws/history", "/AWS-to-AWS", "/oracle-to-aws", "/on-prem", "/on-prem/history/x", "/on-prem/new/x", "/assessments", "/assessments/new", `/assessments/${ID}/x`, "//evil.example.com", "/auth/callback", "/__proto__"])(
    "unknown path %s shows the overview and asks for nothing of its own",
    (path) => {
      expect(parseRoute(path)).toEqual({ name: "overview" });
      if (!path.startsWith("//")) expect(h1(render(path))).toBe("On-Prem to AWS");
      expect(pageRequests(fetchMock.mock.calls)).toEqual([]);
    },
  );

  it("New assessment on an assessment whose kind is not known opens the overview", () => {
    const view = render(`/assessments/${ID}`);
    act(() => [...view.querySelectorAll<HTMLElement>("main button")].find((b) => b.textContent === "New assessment")?.click());
    expect(window.location.pathname).toBe("/");
  });
});

describe("menu", () => {
  it("has exactly the four options in order, each with New assessment and History", () => {
    const view = render();
    expect(groups(view)).toHaveLength(4);
    groups(view).forEach((item, index) => {
      expect(get(item, ".app-nav-link").textContent).toBe(OPTIONS[index]);
      const names = [...get(item, "ul").children].map((li) => li.textContent);
      expect(names).toEqual(
        index < 3 ? ["New assessment", "History"] : ["New assessment Coming soon", "History Coming soon"],
      );
    });
  });

  it("uses disclosures: named buttons tied to their lists, no menu roles", () => {
    const view = render();
    for (const label of OPTIONS) {
      const button = toggle(view, label);
      expect(button.tagName).toBe("BUTTON");
      expect(button.getAttribute("aria-label") ?? button.textContent).toContain(label);
      expect(document.getElementById(button.getAttribute("aria-controls") ?? "")).toBe(entries(view, label));
    }
    expect(view.querySelector("[role=menu], [role=menuitem]")).toBeNull();
  });

  it.each(["/", UPLOAD, HISTORY])("opens only the option that holds %s", (path) => {
    expect(expanded(render(path))).toEqual(["On-Prem to AWS"]);
  });

  it.each(OPTIONS)("opens and closes %s from its focusable button, without leaving the page", (label) => {
    const view = render(UPLOAD);
    const button = toggle(view, label);
    button.focus();
    expect(document.activeElement).toBe(button);
    const before = button.getAttribute("aria-expanded");
    // Enter and Space on a native button arrive as a click.
    act(() => button.click());
    expect(button.getAttribute("aria-expanded")).not.toBe(before);
    act(() => button.click());
    expect(button.getAttribute("aria-expanded")).toBe(before);
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
    expect(document.activeElement).toBe(button);
    expect(window.location.pathname).toBe(UPLOAD);
  });

  it("shows unavailable entries as text that leads nowhere", () => {
    const view = render(UPLOAD);
    for (const label of LATER) {
      act(() => toggle(view, label).click());
      expect(entries(view, label).querySelector("a, button")).toBeNull();
    }
    const soon = [...view.querySelectorAll<HTMLElement>(".app-nav-soon")];
    expect(soon).toHaveLength(2);
    for (const entry of soon) {
      expect(entry.closest("a, button, [tabindex]")).toBeNull();
      expect(entry.textContent).toContain("Coming soon");
      act(() => entry.click());
    }
    expect(window.location.pathname).toBe(UPLOAD);
    expect(pageRequests(fetchMock.mock.calls)).toEqual([]);
  });

  it("On-Prem to AWS opens the overview and its list", () => {
    const view = render(UPLOAD);
    act(() => toggle(view, "On-Prem to AWS").click());
    expect(expanded(view)).toEqual([]);
    act(() => link(view, "/").click());
    expect(window.location.pathname).toBe("/");
    expect(h1(view)).toBe("On-Prem to AWS");
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
    // Again, on the page itself: the list opens, no second history entry.
    act(() => toggle(view, "On-Prem to AWS").click());
    const length = window.history.length;
    act(() => link(view, "/").click());
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
    expect(window.history.length).toBe(length);
  });

  it("marks the current page, or the option when no visible entry is the page", () => {
    const view = render();
    expect(current(view)).toEqual([["On-Prem to AWS", "page"]]);
    act(() => link(view, UPLOAD).click());
    expect(view.querySelector("input[type=file]")).not.toBeNull();
    expect(current(view)).toEqual([["New assessment", "page"]]);
    act(() => toggle(view, "On-Prem to AWS").click());
    expect(current(view)[0]).toEqual(["On-Prem to AWS", "true"]);
  });

  it("opens the history and marks it as the current page", () => {
    const view = render();
    act(() => link(view, HISTORY).click());
    expect(window.location.pathname).toBe(HISTORY);
    expect(h1(view)).toBe("On-Prem to AWS history");
    expect(current(view)).toEqual([["History", "page"]]);
    expect(document.activeElement).toBe(get(view, "main"));
    act(() => toggle(view, "On-Prem to AWS").click());
    expect(current(view)[0]).toEqual(["On-Prem to AWS", "true"]);
  });

  it("gives each option its own history", () => {
    const view = render("/aws-to-aws/history");
    expect(h1(view)).toBe("AWS to AWS history");
    expect(expanded(view)).toEqual(["AWS to AWS"]);
    expect(current(view)).toEqual([["History", "page"]]);
    act(() => toggle(view, "On-Prem to AWS").click());
    act(() => link(view, HISTORY).click());
    expect(h1(view)).toBe("On-Prem to AWS history");
    expect(get(entries(view, "On-Prem to AWS"), "[aria-current]").textContent).toBe("History");
    expect(current(view)).toHaveLength(1);
  });

  it.each([
    ["servers", "On-Prem to AWS", HISTORY],
    ["aws_account", "AWS to AWS", "/aws-to-aws/history"],
    ["azure_estate", "Azure to AWS", "/azure-to-aws/history"],
  ])("marks the option on an assessment as soon as its kind (%s) is known, and does not guess before", async (kind, label, path) => {
    let answer: (response: Response) => void = () => undefined;
    fetchMock.mockImplementation((url: unknown) =>
      String(url).endsWith("/assessments") ? new Promise<Response>((done) => (answer = done)) : new Promise(() => undefined),
    );
    const view = render(`/assessments/${ID}`);
    expect(current(view)).toEqual([]);
    expect(expanded(view)).toEqual([]);
    expect(view.querySelector(".back-link")?.textContent).toBe("Back to overview");
    expect(view.querySelector(".back-link")?.getAttribute("href")).toBe("/");
    const created_at = new Date().toISOString().replace(/\.\d+Z/, "Z");
    const row = { assessment_id: ID, file_name: "f", created_at, status: "COMPLETED", servers_total: 1, kind, connected: false };
    answer(jsonResponse(200, { window_days: 7, truncated: false, assessments: [row] }));
    await act(() => new Promise((done) => setTimeout(done, 20)));
    expect(current(view)).toEqual([[label, "true"]]);
    expect(expanded(view)).toEqual([label]);
    const back = get<HTMLAnchorElement>(view, ".back-link");
    expect(back.textContent).toBe(`Back to ${label} history`);
    act(() => back.click());
    expect(window.location.pathname).toBe(path);
    expect(h1(view)).toBe(`${label} history`);
  });

  it("narrowed to icons, keeps the names and widens to open an option", () => {
    const view = render();
    const menu = get<HTMLButtonElement>(view, "button[aria-controls=app-sidebar]");
    act(() => menu.click());
    expect(view.querySelectorAll("nav[aria-label=Main] ul ul:not([hidden])")).toHaveLength(0);
    expect(groups(view).map((item) => get(item, ".app-nav-link").textContent)).toEqual(OPTIONS);
    act(() => link(view, "/gcp-to-aws").click());
    expect(window.location.pathname).toBe("/gcp-to-aws");
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    expect(expanded(view)).toEqual(["On-Prem to AWS", "GCP to AWS"]);
  });
});

const go = (step: () => void) =>
  act(async () => {
    const arrived = new Promise((done) => window.addEventListener("popstate", done, { once: true }));
    step();
    await arrived;
  });

describe("menu and history", () => {
  it("On-Prem to AWS, narrowed to icons, opens the overview and widens the menu", () => {
    const view = render(UPLOAD);
    const menu = get<HTMLButtonElement>(view, "button[aria-controls=app-sidebar]");
    act(() => menu.click());
    act(() => link(view, "/").click());
    expect(window.location.pathname).toBe("/");
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
  });

  it("follows Back and Forward with the marker and the open list", async () => {
    const view = render();
    act(() => link(view, UPLOAD).click());
    act(() => toggle(view, "On-Prem to AWS").click());
    expect(expanded(view)).toEqual([]);
    await go(() => window.history.back());
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
    expect(current(view)).toEqual([["On-Prem to AWS", "page"]]);
    act(() => toggle(view, "On-Prem to AWS").click());
    await go(() => window.history.forward());
    expect(expanded(view)).toEqual(["On-Prem to AWS"]);
    expect(current(view)).toEqual([["New assessment", "page"]]);
  });
});

describe("menu on small screens", () => {
  function open(): HTMLElement {
    small();
    const view = render();
    act(() => get<HTMLButtonElement>(view, "button[aria-controls=app-sidebar]").click());
    return view;
  }
  const isOpen = (view: HTMLElement) => get(view, "#app-sidebar").getAttribute("role") === "dialog";

  it("stays open while options are opened and closed", () => {
    const view = open();
    act(() => toggle(view, "GCP to AWS").click());
    expect(expanded(view)).toEqual(["On-Prem to AWS", "GCP to AWS"]);
    act(() => get(entries(view, "GCP to AWS"), ".app-nav-soon").click());
    expect(isOpen(view)).toBe(true);
  });

  it("closes when New assessment opens the upload screen", () => {
    const view = open();
    act(() => link(view, UPLOAD).click());
    expect(isOpen(view)).toBe(false);
    expect(window.location.pathname).toBe(UPLOAD);
    expect(document.activeElement).toBe(get(view, "main"));
  });
});

describe("the options that are not available yet", () => {
  const PLANNED = [
    ["GCP to AWS", "/gcp-to-aws", "existing Google Cloud"],
  ] as const;

  it.each(PLANNED)("%s: its name opens its own page and list, and only it is current", (label, path, source) => {
    const view = render();
    act(() => link(view, path).click());
    expect(window.location.pathname).toBe(path);
    expect(h1(view)).toBe(label);
    const main = get(view, "main");
    for (const text of ["Coming soon", `will turn an inventory of your ${source} servers into an AWS migration plan`, "No assessment can be started here"]) {
      expect(main.textContent).toContain(text);
    }
    expect(main.querySelector("button, input, form")).toBeNull();
    expect([...main.querySelectorAll(".app-content a")].map((a) => a.getAttribute("href"))).toEqual(["/"]);
    expect(current(view)).toEqual([[label, "page"]]);
    expect(expanded(view)).toContain(label);
    expect(document.activeElement).toBe(main);
    expect(pageRequests(fetchMock.mock.calls)).toEqual([]);
    act(() => get<HTMLAnchorElement>(main, 'a[href="/"]').click());
    expect(h1(view)).toBe("On-Prem to AWS");
    expect(current(view)).toEqual([["On-Prem to AWS", "page"]]);
  });

  it.each(PLANNED)("%s: has the on-prem steps and outcomes, as plans only", (_label, path) => {
    const overview = render();
    const titles = (view: HTMLElement) => [...view.querySelectorAll(".overview-steps h3")].map((h) => h.textContent);
    const outcomes = (view: HTMLElement) =>
      [...view.querySelectorAll("[aria-labelledby=get-heading] .side-list h3")].map((h) => h.textContent);
    const onPrem = [titles(overview), outcomes(overview)];
    expect(onPrem.map((list) => list.length)).toEqual([4, 4]);
    act(() => link(overview, path).click());
    const main = get(overview, "main");
    expect([titles(overview), outcomes(overview)]).toEqual(onPrem);
    expect([...main.querySelectorAll("h2")].map((h) => h.textContent)).toEqual([
      "Not available yet",
      "From inventory to plan",
      "What you will supply",
      "What you will get",
    ]);
    for (const step of main.querySelectorAll(".overview-steps p")) expect(step.textContent).toContain(" will ");
    expect(main.textContent).toContain("The inventory format, and the tool that exports it, are not decided yet.");
  });

  it.each(PLANNED)("%s: claims nothing that is only true of on-prem, or not decided", (label, path, source) => {
    const main = get(render(path), "main");
    const copy = main.textContent ?? "";
    expect(copy).not.toMatch(/RVTools|vCenter|VMware|vInfo|\.xlsx|CSV|PDF|MiB|5,000|Mumbai|utilisation|History|20\d\d/i);
    expect(regionsNamed(main)).toEqual([]);
    for (const column of CSV_COLUMNS.filter((name) => name.includes("_"))) expect(copy).not.toContain(column);
    for (const other of OPTIONS.slice(1)) if (other !== label) expect(copy).not.toContain(other);
    expect(copy).toContain(`your ${source} servers`);
  });

  it.each(PLANNED)("%s: opened by its address, only its own list is open", (label, path) => {
    const view = render(path);
    expect(h1(view)).toBe(label);
    expect(expanded(view)).toEqual([label]);
    expect(current(view)).toEqual([[label, "page"]]);
  });

  it.each(PLANNED)("%s: the name and the chevron are separate, native keyboard stops", (label, path) => {
    const view = render(UPLOAD);
    const stops = [...group(view, label).querySelectorAll<HTMLElement>(".app-nav-row > *")];
    expect(stops.map((stop) => [stop.tagName, stop.getAttribute("href")])).toEqual([["A", path], ["BUTTON", null]]);
    for (const stop of stops) {
      stop.focus();
      expect(document.activeElement).toBe(stop);
    }
  });

  it("Back and Forward show the right option", async () => {
    const view = render();
    act(() => link(view, "/gcp-to-aws").click());
    act(() => link(view, "/azure-to-aws").click());
    expect(h1(view)).toBe("Azure to AWS");
    await go(() => window.history.back());
    expect(h1(view)).toBe("GCP to AWS");
    expect(current(view)).toEqual([["GCP to AWS", "page"]]);
    await go(() => window.history.back());
    expect(h1(view)).toBe("On-Prem to AWS");
    await go(() => window.history.forward());
    expect(current(view)).toEqual([["GCP to AWS", "page"]]);
  });

  it.each(PLANNED)("%s: on a small screen the menu closes and the page gets the focus", (label, path) => {
    small();
    const view = render();
    act(() => get<HTMLButtonElement>(view, "button[aria-controls=app-sidebar]").click());
    act(() => link(view, path).click());
    expect(get(view, "#app-sidebar").getAttribute("role")).toBeNull();
    expect(h1(view)).toBe(label);
    expect(document.activeElement).toBe(get(view, "main"));
  });
});

describe("overview", () => {
  it("leads to the upload screen", () => {
    const view = render();
    const start = [...view.querySelectorAll<HTMLElement>("main button")];
    expect(start.map((b) => b.textContent)).toEqual(["Start a new assessment"]);
    act(() => start[0]?.click());
    expect(window.location.pathname).toBe(UPLOAD);
    expect(view.querySelector("input[type=file]")).not.toBeNull();
    expect(document.activeElement).toBe(get(view, "main"));
  });

  it("says what to supply, the steps, what comes out and what it does not do", () => {
    const main = get(render(), "main");
    expect([...main.querySelectorAll("h2")].map((h) => h.textContent)).toEqual([
      "From inventory to plan",
      "What you supply",
      "What you get",
    ]);
    expect(main.querySelectorAll(".overview-steps li")).toHaveLength(4);
    for (const text of [
      ".xlsx, up to 10 MiB",
      "up to 5 MiB",
      "Up to 5,000 servers",
      "does not connect to your servers or to vCenter",
      "does not schedule or carry out the move",
    ]) {
      expect(main.textContent).toContain(text);
    }
  });

  it("shows no amounts, and names no region: the user chooses it", () => {
    const view = render();
    expect(get(view, "main").textContent).not.toMatch(/[$₹%]|USD\s*\d/);
    expect(regionsNamed(view)).toEqual([]);
  });

  it("lists the parser's own CSV columns", () => {
    const parser = readFileSync(resolve(import.meta.dirname, "../../backend/src/migrateiq/core/inventory.py"), "utf8");
    const block = /^CSV_COLUMNS = \(([^)]*)\)/m.exec(parser)?.[1] ?? "";
    expect([...block.matchAll(/"(\w+)"/g)].map((m) => m[1])).toEqual([...CSV_COLUMNS]);
    const environments = /^_ENVIRONMENTS = \{([^}]*)\}/m.exec(parser)?.[1] ?? "";
    expect([...environments.matchAll(/"([^"]+)":/g)].map((m) => m[1])).toEqual([...CSV_ENVIRONMENTS]);
    const copy = get(render(), "main").textContent;
    expect(copy).toContain(CSV_ENVIRONMENTS.join(", "));
    expect(copy).toContain("vInfo tab saved as CSV is accepted");
  });
});
