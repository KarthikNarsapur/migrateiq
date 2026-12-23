/**
 * Assessments that go on while the user is elsewhere: the tracker (src/tracker), the Running label,
 * the panel and the finish notice, against a small fake of the backend and fake timers.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession, getSession, setSession } from "../src/auth/tokenStore";
import { navigate, type Route } from "../src/router";
import { PENDING_MAX_AGE_MS } from "../src/tracker/tracker";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const config = testConfig();
const API = `${config.apiBaseUrl}/assessments`;
const HOUR = 3_600_000;
const id = (n: number) => `0b9f1c1e-4a6e-4f37-9a43-${String(n).padStart(12, "0")}`;
const RESULT = {
  summary: {},
  tco: { customer_presentable: true, pricing_source: "aws-price-list", currency: "USD" },
  servers: [],
};

let root: Root | null = null;
let view: HTMLElement;
/** What the backend says of each assessment. A number is an error status. */
let server: Map<string, string | number>;
let log: string[];
let bodies: unknown[];
let rows: unknown[];
let listStatus: number;
let created: number;
let holdUpload: boolean;
let offline: boolean;
let uploads: Array<(status: number) => void>;
let retryAfter: string;
/** When set, API answers wait here until released, deaf to abort. */
let held: Array<() => void> | null;

function reply(assessmentId: string): Response {
  const status = server.get(assessmentId) ?? 404;
  if (typeof status === "number") {
    return jsonResponse(status, { error: { message: "SECRET", correlation_id: "abcd-1234-efgh" } }, status === 503 ? { "Retry-After": retryAfter } : {});
  }
  return jsonResponse(200, { status, ...(status === "COMPLETED" ? RESULT : {}), ...(status === "INVALID" ? { errors: ["x"] } : {}) });
}

function backend(input: unknown, init?: RequestInit): Promise<Response> {
  const url = String(input);
  if (offline) {
    log.push("offline");
    return Promise.reject(new TypeError("Failed to fetch"));
  }
  if (url.startsWith(config.uploadOrigin)) {
    if (!holdUpload) return Promise.resolve(new Response(null, { status: 204 }));
    return new Promise((done) => uploads.push((status) => done(new Response(null, { status }))));
  }
  const path = url.slice(API.length);
  log.push(`${init?.method ?? ""} ${path.replace(/0b9f1c1e-4a6e-4f37-9a43-0*/, "")}`);
  const answer = (): Response => {
    if (path === "") return jsonResponse(listStatus, { window_days: 7, truncated: false, assessments: rows });
    if (path === "/upload-url") {
      created += 1;
      if (!server.has(id(created))) server.set(id(created), "PENDING");
      const fields = { key: "incoming/x", "Content-Type": "text/csv", policy: fakePolicy() };
      return jsonResponse(200, { assessment_id: id(created), upload: { url: `${config.uploadOrigin}/`, fields }, expires_in: 300 });
    }
    const assessmentId = path.split("/")[1] ?? "";
    if (init?.method === "DELETE") {
      server.delete(assessmentId);
      return jsonResponse(200, { assessment_id: assessmentId, deleted: true });
    }
    if (path.endsWith("/start")) bodies.push(JSON.parse(init?.body as string));
    return reply(assessmentId);
  };
  const waiting = held;
  if (waiting === null) return Promise.resolve(answer());
  return new Promise((done) => waiting.push(() => done(answer())));
}

const immediate = setImmediate;
/** Let `ms` pass, with everything it sets off. */
async function pass(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
    for (let i = 0; i < 8; i += 1) await new Promise((done) => immediate(done));
    await vi.advanceTimersByTimeAsync(0);
  });
}

beforeEach(() => {
  server = new Map();
  log = [];
  bodies = [];
  rows = [];
  listStatus = 200;
  created = 0;
  holdUpload = false;
  offline = false;
  uploads = [];
  retryAfter = "7";
  held = null;
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"], now: Date.parse("2026-12-22T10:00:00Z") });
  vi.spyOn(window, "fetch").mockImplementation(backend);
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  view.remove();
  clearSession();
  vi.useRealTimers();
  window.history.replaceState(null, "", "/");
});

const signIn = (idToken = "a.b.c") => setSession({ idToken, expiresAt: Date.now() / 1000 + 8 * 3600, email: null });

async function open(path = "/on-prem/new", strict = false): Promise<void> {
  signIn();
  window.history.replaceState(null, "", path);
  view = document.createElement("div");
  document.body.append(view);
  root = createRoot(view);
  const app = <App config={config} signInError={null} />;
  act(() => root?.render(strict ? <StrictMode>{app}</StrictMode> : app));
  await pass();
}
function get<T extends HTMLElement>(selector: string): T {
  const found = view.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
}
const go = async (route: Route) => {
  act(() => navigate(route));
  await pass();
};
const show = (n: number) => go({ name: "assessment", assessmentId: id(n) });
const main = () => get("main").textContent ?? "";
const panel = () => view.querySelector(".running-panel")?.textContent ?? "";
const news = () => get(".app-notices").textContent ?? "";
const runningIn = () =>
  [...view.querySelectorAll("nav[aria-label=Main] > ul > li")]
    .filter((li) => li.querySelector(".app-nav-running")?.textContent === "Running")
    .map((li) => li.querySelector(".app-nav-label, .app-nav-link > .visually-hidden")?.textContent);
const press = (label: string) => {
  const found = [...view.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`no button ${label}`);
  act(() => found.click());
};
const calls = (call: string) => log.filter((entry) => entry === call).length;

async function submit(name = "estate.csv", value = "12500.50"): Promise<void> {
  const event = new Event("drop", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "dataTransfer", {
    value: { files: [new File(["a,b\n"], name, { type: "text/csv" })], types: ["Files"] },
  });
  act(() => void get(".dropzone").dispatchEvent(event));
  const cost = get<HTMLInputElement>("#cost");
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, value);
  act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
  choose(get<HTMLSelectElement>("#region"), "eu-west-1");
  press("Upload and assess");
  await pass();
}
function visibility(state: "visible" | "hidden"): void {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(state);
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
}
const row = (n: number, status: string, ageMs: number, name = `old-${n}.csv`, kind = "servers") => ({
  assessment_id: id(n),
  file_name: name,
  created_at: new Date(Date.now() - ageMs).toISOString().replace(/\.\d+Z/, "Z"),
  status,
  servers_total: null,
  connected: false,
  kind,
});

describe("the owner's scenario", () => {
  it("goes on from another page, is shown as running when coming back, and tells when it is done", async () => {
    await open();
    expect(runningIn()).toEqual([]);
    await submit();
    expect(window.location.pathname).toBe(`/assessments/${id(1)}`);
    expect(main()).toContain("Waiting for the malware scan to finish");
    expect(calls("POST /1/start")).toBe(1);

    // To the AWS to AWS page while the scan is pending.
    act(() => get('nav[aria-label=Main] a[href="/aws-to-aws"]').click());
    await pass();
    expect(get("h1").textContent).toBe("AWS to AWS");
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    await pass(3_000);
    expect(calls("POST /1/start")).toBe(2);
    server.set(id(1), "QUEUED");
    await pass(3_000);
    expect(calls("POST /1/start")).toBe(3);
    expect(bodies.at(-1)).toEqual({ current_monthly_cost: "12500.50", region: "eu-west-1" });
    // From QUEUED on it is only read.
    await pass(3_000);
    expect(calls("POST /1/start")).toBe(3);
    expect(calls("GET /1")).toBe(1);

    // Back: what runs is at the top, and the empty form can be used.
    await go({ name: "upload" });
    expect(panel()).toContain("estate.csv");
    expect(panel()).toContain("Assessing the inventory");
    expect(get(".running-panel a").getAttribute("href")).toBe(`/assessments/${id(1)}`);
    expect(get<HTMLInputElement>("#cost").disabled).toBe(false);
    expect(get<HTMLInputElement>("#cost").value).toBe("");
    expect(panel()).not.toContain("12500");

    server.set(id(1), "COMPLETED");
    await go({ name: "aws-to-aws" });
    const focused = document.activeElement;
    await pass(3_000);
    expect(news()).toContain("Assessment complete");
    expect(news()).toContain("estate.csv");
    expect(document.activeElement).toBe(focused);
    expect(runningIn()).toEqual([]);
    const before = log.length;
    await pass(HOUR);
    expect(log.length).toBe(before);

    act(() => get(`.app-notices a[href="/assessments/${id(1)}"]`).click());
    await pass();
    expect(main()).toContain("Assessment complete.");
    expect(news()).toBe("");
    await go({ name: "upload" });
    expect(panel()).toBe("");
  });

  it("left during the upload: starts by itself, without a notice", async () => {
    holdUpload = true;
    await open();
    await submit();
    expect(main()).toContain("Uploading…");
    expect(panel()).toBe(""); // the form itself says so
    await go({ name: "overview" });
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(panel()).toContain("Uploading the file");
    await go({ name: "upload" });
    expect(panel()).toContain("Uploading the file");
    uploads[0]?.(204);
    await pass();
    expect(window.location.pathname).toBe("/on-prem/new");
    expect(calls("POST /1/start")).toBe(1);
    expect(panel()).toContain("Waiting for the malware scan");
    expect(news()).toBe("");
  });

  it("opened while still uploading: the page says so, then follows", async () => {
    holdUpload = true;
    await open();
    await submit();
    await show(1);
    expect(main()).toContain("Uploading the file");
    expect(calls("GET /1")).toBe(0);
    uploads[0]?.(204);
    await pass();
    expect(main()).toContain("Waiting for the malware scan");
    expect(calls("POST /1/start")).toBe(1);
  });

  it("upload failed while its assessment is open: a notice, and the page asks to start", async () => {
    holdUpload = true;
    await open();
    await submit();
    await show(1);
    uploads[0]?.(403);
    await pass();
    expect(news()).toContain("Your upload did not finish");
    expect(runningIn()).toEqual([]);
    expect(view.querySelector("#resume-cost")).not.toBeNull();
  });

  it("works the same under StrictMode", async () => {
    await open("/on-prem/new", true);
    await submit();
    await go({ name: "overview" });
    log = [];
    await pass(3_000);
    expect(log).toEqual(["POST /1/start"]);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
  });
});

describe("one poller per assessment", () => {
  it("opening, leaving and opening again adds no call", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    log = [];
    for (let i = 0; i < 4; i += 1) {
      await go({ name: "overview" });
      await show(1);
    }
    expect(log).toEqual([]);
    await pass(3_000);
    expect(log).toEqual(["GET /1"]);
  });

  it("two at once: each is driven with its own cost, and both together ask no more often than one", async () => {
    await open();
    await submit("first.csv", "1");
    await go({ name: "upload" });
    await submit("second.csv", "2");
    await go({ name: "upload" });
    expect([...view.querySelectorAll(".running-panel .running-name bdi")].map((e) => e.textContent)).toEqual(["second.csv", "first.csv"]);
    await pass(9_000);
    log = [];
    bodies = [];
    await pass(30_000);
    expect(calls("POST /1/start")).toBe(5);
    expect(calls("POST /2/start")).toBe(5);
    expect(new Set(bodies.map((b) => (b as { current_monthly_cost: string }).current_monthly_cost))).toEqual(new Set(["1", "2"]));
    server.set(id(1), "COMPLETED");
    server.set(id(2), "FAILED");
    await pass(6_000);
    expect(news()).toMatch(/Assessment complete.*first\.csv/);
    expect(news()).toMatch(/Assessment did not complete.*second\.csv/);
    expect(runningIn()).toEqual([]);
  });

  it("the one being looked at keeps its normal pace", async () => {
    await open();
    await submit("first.csv");
    await go({ name: "upload" });
    await submit("second.csv");
    log = [];
    await pass(12_000);
    expect(calls("POST /2/start")).toBe(4);
    expect(calls("POST /1/start")).toBe(2);
  });

  it("the pace follows the number of them at once", async () => {
    await open();
    for (const n of [1, 2, 3, 4]) {
      server.set(id(n), "QUEUED");
      await submit(`f${n}.csv`);
      await go({ name: "upload" });
    }
    await pass(13_000); // all asked at 12 s: four of them, so not again before 24 s
    expect(calls("GET /1")).toBe(1);
    for (const n of [2, 3, 4]) {
      server.set(id(n), "FAILED");
      await show(n);
      await pass(2_000);
    }
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    // Alone when the last one ended, at 17 s: asked then, and again 3 s later.
    log = [];
    await pass(1_500);
    expect(calls("GET /1")).toBe(1);
  });

  it("hidden tab: slows down, and catches up when it is shown again", async () => {
    await open();
    await submit();
    visibility("hidden");
    log = [];
    await pass(29_000);
    expect(log).toEqual([]);
    await pass(1_000);
    expect(log).toEqual(["POST /1/start"]);
    await pass(10_000);
    visibility("visible");
    await pass();
    expect(log).toEqual(["POST /1/start", "POST /1/start"]);
  });
});

describe("how it ends", () => {
  it.each(["REJECTED", "INVALID", "FAILED", "EXPIRED"])("%s elsewhere: did not complete, in fixed words", async (status) => {
    await open();
    await submit("<img src=x>.csv");
    await go({ name: "overview" });
    server.set(id(1), status);
    await pass(3_000);
    expect(news()).toContain("Assessment did not complete");
    expect(get(".app-notices bdi").textContent).toBe("<img src=x>.csv");
    expect(view.querySelector(".app-notices img")).toBeNull();
    expect(news()).not.toMatch(/12500|SECRET|REJECTED|INVALID|FAILED|EXPIRED/);
    act(() => get("button[aria-label=Dismiss]").click());
    expect(news()).toBe("");
    expect(panel()).toBe("");
  });

  it.each(["COMPLETED", "FAILED"])("%s on its own page: no notice", async (status) => {
    await open();
    await submit();
    server.set(id(1), status);
    await pass(3_000);
    expect(news()).toBe("");
    expect(main()).toContain(status === "COMPLETED" ? "Assessment complete." : "could not be completed");
    expect(runningIn()).toEqual([]);
  });

  it("503: waits for Retry-After, gives up after five, says so, and opening it tries again", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    server.set(id(1), 503);
    log = [];
    await pass(3_000);
    await pass(6_900);
    expect(calls("POST /1/start")).toBe(1);
    await pass(100);
    expect(calls("POST /1/start")).toBe(2);
    await pass(21_000);
    expect(calls("POST /1/start")).toBe(5);
    expect(news()).toContain("could not be checked");
    expect(news()).not.toMatch(/SECRET|503/);
    expect(runningIn()).toEqual([]);
    expect(panel()).toContain("could not be checked");
    await pass(HOUR);
    expect(calls("POST /1/start")).toBe(5);
    server.set(id(1), "QUEUED");
    await show(1);
    expect(main()).toContain("Assessing the inventory");
    expect(news()).toBe("");
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
  });

  it("503 with several running: waits as long as the service asked, not longer", async () => {
    await open();
    await submit("first.csv");
    await go({ name: "upload" });
    server.set(id(2), "QUEUED");
    await submit("second.csv");
    await go({ name: "upload" });
    server.set(id(1), 503);
    await pass(6_000);
    log = [];
    await pass(6_900);
    expect(calls("POST /1/start")).toBe(0);
    await pass(100);
    expect(calls("POST /1/start")).toBe(1);
  });

  it("a short network failure does not end it", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    vi.mocked(window.fetch).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await pass(3_000);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    log = [];
    await pass(5_000);
    expect(log).toEqual(["POST /1/start"]);
  });

  it("the time bound: stops asking, says so, and can be opened again", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    await go({ name: "overview" });
    await pass(21 * 60_000);
    expect(news()).toContain("taking longer than expected");
    expect(panel()).toContain("longer than expected");
    expect(runningIn()).toEqual([]);
    log = [];
    await pass(HOUR);
    expect(log).toEqual([]);
    await show(1);
    expect(calls("POST /1/start") + calls("GET /1")).toBe(1);
    expect(main()).toContain("Assessing the inventory");
  });

  it.each([404, 410])("%i elsewhere: it is gone, without a word", async (status) => {
    await open();
    await submit();
    await go({ name: "overview" });
    server.set(id(1), status);
    await pass(3_000);
    expect(panel()).toBe("");
    expect(news()).toBe("");
    expect(runningIn()).toEqual([]);
  });

  it("404 on its own page: the page says so, and nothing stays behind", async () => {
    await open();
    await submit();
    server.set(id(1), 404);
    await pass(3_000);
    expect(main()).toContain("This assessment was not found.");
    expect(runningIn()).toEqual([]);
    await go({ name: "upload" });
    expect(panel()).toBe("");
  });

  it("deleted: nothing is left of it", async () => {
    server.set(id(1), "FAILED");
    await open();
    await submit();
    press("Delete assessment");
    press("Yes, delete");
    await pass();
    expect(window.location.pathname).toBe("/on-prem/history");
    await go({ name: "overview" });
    expect(panel()).toBe("");
    log = [];
    await pass(HOUR);
    expect(log).toEqual([]);
  });

  it("at most two notices at a time; the next follows when one is dismissed", async () => {
    await open();
    for (const n of [1, 2, 3]) {
      await submit(`f${n}.csv`);
      await go({ name: "upload" });
      server.set(id(n), "FAILED");
      await pass(9_000);
    }
    const shown = () => [...view.querySelectorAll(".app-notices bdi")].map((e) => e.textContent);
    expect(shown()).toEqual(["f1.csv", "f2.csv"]);
    act(() => get("button[aria-label=Dismiss]").click());
    expect(shown()).toEqual(["f2.csv", "f3.csv"]);
  });
});

/** Offline until the poller gives up: five tries, 5 s apart. */
async function outage(): Promise<void> {
  offline = true;
  await pass(30_000);
  offline = false;
  log = [];
}
const online = () => act(() => void window.dispatchEvent(new Event("online")));

describe("a computer that slept, and a network that was away", () => {
  it("a long sleep during the scan does not use up the time bound", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    vi.setSystemTime(Date.now() + 25 * 60_000);
    server.set(id(1), "QUEUED");
    await pass(3_000);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(news()).toBe("");
    await pass(19 * 60_000);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    server.set(id(1), "COMPLETED");
    await pass(10_000);
    expect(news()).toContain("Assessment complete");
  });

  it.each<[string, () => void]>([
    ["online", online],
    ["the tab is shown again", () => visibility("visible")],
  ])("goes on when %s, with the cost it has, and takes the old news back", async (_, event) => {
    await open();
    await submit();
    await go({ name: "overview" });
    await outage();
    expect(news()).toContain("could not be checked");
    expect(runningIn()).toEqual([]);
    event();
    await pass();
    expect(log).toEqual(["POST /1/start"]);
    expect(bodies.at(-1)).toEqual({ current_monthly_cost: "12500.50", region: "eu-west-1" });
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(news()).toBe("");
  });

  it("goes on after the time bound too, when the tab is shown again", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    await go({ name: "overview" });
    await pass(21 * 60_000);
    expect(news()).toContain("longer than expected");
    visibility("visible");
    await pass();
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(news()).toContain("longer than expected"); // still true, and nobody had time to read it
    server.set(id(1), "COMPLETED");
    await pass(10_000);
    expect(news()).toContain("Assessment complete");
    expect(news()).not.toContain("longer than expected");
  });

  it("comes to rest: two failing ones taken up at different times do not wake each other", async () => {
    await open();
    for (const n of [1, 2]) {
      server.set(id(n), "QUEUED");
      await submit(`f${n}.csv`);
      await go({ name: "upload" });
    }
    // Resumed 12 s apart, so that neither is due when the other is.
    server.set(id(1), 500);
    await pass(30_000);
    online();
    await pass(6_000);
    server.set(id(2), 500);
    await pass(6_000);
    online();
    await pass(60_000);
    log = [];
    await pass(2 * HOUR);
    expect(log).toEqual([]);
  });

  it("goes on when the network came back during the last try, which still failed", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    server.set(id(1), "QUEUED");
    offline = true;
    await pass(3_000);
    while (log.filter((line) => line === "offline").length < 4) await pass(1_000);
    online();
    await pass(5_000);
    expect(news()).toBe("");
    offline = false;
    await pass(10_000);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(news()).toBe("");
  });

  it("makes no storm: one after the other, and a failing one at most every 30 s, told once", async () => {
    await open();
    for (const n of [1, 2, 3]) {
      server.set(id(n), "QUEUED");
      await submit(`f${n}.csv`);
      await go({ name: "upload" });
    }
    await pass(30_000);
    await outage();
    await outage();
    for (const n of [1, 2, 3]) server.set(id(n), 500);
    for (let i = 0; i < 5; i += 1) {
      online();
      visibility("visible");
    }
    await pass();
    expect(log).toHaveLength(1);
    await pass(6_000);
    expect(log).toHaveLength(3);
    act(() => get("button[aria-label=Dismiss]").click());
    const told = news();
    for (let i = 0; i < 5; i += 1) {
      online();
      await pass(1_000);
    }
    expect(log).toHaveLength(3);
    await pass(40_000);
    expect(log).toHaveLength(6);
    expect(news()).toBe(told);
  });

  it("a fresh list that says it is queued brings it back", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    await outage();
    server.set(id(1), "QUEUED");
    rows = [row(1, "QUEUED", 60_000, "estate.csv")];
    await go({ name: "history" });
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(news()).toBe("");
    await pass(10_000);
    expect(log.length).toBeGreaterThan(1);
  });

  it("does not ask about one that waits for its cost, even if its page could not be loaded", async () => {
    rows = [row(8, "PENDING", 60_000)];
    server.set(id(8), 500);
    await open();
    await show(8);
    await go({ name: "overview" });
    log = [];
    online();
    await pass(60_000);
    expect(log).toEqual([]);
  });

  it("does not take up again what is gone or was never started", async () => {
    rows = [row(8, "PENDING", 60_000)];
    server.set(id(1), 404);
    await open();
    await submit();
    log = [];
    online();
    await pass(HOUR / 2);
    expect(log).toEqual([]);
  });
});

describe("an upload that failed", () => {
  it("is not offered as one to start, and the history says what happened", async () => {
    holdUpload = true;
    await open();
    await submit();
    uploads[0]?.(403);
    await pass();
    expect(main()).toContain("could not be uploaded");
    rows = [row(1, "PENDING", 0, "estate.csv")];
    await go({ name: "history" });
    expect(get(".history-status").textContent).toBe("Upload may not have finished. Upload the file again.");
    await show(1);
    await go({ name: "upload" });
    expect(panel()).toBe("");
    // With its page open while a list arrives, neither.
    await go({ name: "history" });
    await show(1);
    await go({ name: "overview" });
    expect(panel()).toBe("");
  });

  it("is believed when the service says that it runs after all", async () => {
    holdUpload = true;
    await open();
    await submit();
    uploads[0]?.(403);
    await pass();
    server.set(id(1), "QUEUED");
    rows = [row(1, "QUEUED", 0, "estate.csv")];
    await go({ name: "history" });
    expect(get(".history-status").textContent).toBe("In progress");
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
  });
});

it("one that the service puts back asks for its cost again", async () => {
  rows = [row(7, "QUEUED", 60_000)];
  server.set(id(7), "PENDING");
  await open();
  await pass(3_000);
  expect(runningIn()).toEqual([]);
  expect(news()).toMatch(/needs its monthly cost and AWS Region again.*old-7\.csv/);
  expect(panel()).toContain("Not started");
  // Started in another tab: the old news is wrong as soon as the service says so.
  server.set(id(7), "QUEUED");
  rows = [row(7, "QUEUED", 60_000)];
  await go({ name: "history" });
  await pass(3_000);
  expect(runningIn()).toEqual(["On-Prem to AWS"]);
  expect(news()).toBe("");
});

it("the news that one needs its cost goes when it expires", async () => {
  rows = [row(7, "QUEUED", 60_000)];
  server.set(id(7), "PENDING");
  await open();
  await pass(3_000);
  expect(news()).toMatch(/needs its monthly cost and AWS Region again/);
  await pass(HOUR); // expired: nothing is left to open
  expect(panel()).toBe("");
  expect(news()).toBe("");
});

it("drops one that was not started at the age at which the backend does", () => {
  const dev = readFileSync(resolve(import.meta.dirname, "../../infra/envs/dev/main.tf"), "utf8");
  const minutes = [...dev.matchAll(/^\s*pending_max_age_minutes\s*=\s*(\d+)\s*$/gm)].map((m) => Number(m[1]));
  expect(minutes).toEqual([PENDING_MAX_AGE_MS / 60_000]);
});

describe("the focus on something that goes away", () => {
  it("Open in the panel: to the main region", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    await go({ name: "upload" });
    get(".running-panel a").focus();
    server.set(id(1), "COMPLETED");
    await pass(3_000);
    expect(panel()).toBe("");
    expect(document.activeElement).toBe(get("main"));
  });

  it("Open in the panel, which moves to the other list: stays with it", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    await go({ name: "upload" });
    get(".running-panel a").focus();
    server.set(id(1), 500);
    await pass(3_000);
    expect(panel()).toContain("could not be checked");
    expect(document.activeElement).toBe(get(".running-panel a"));
  });

  it("a notice that is taken back: to the main region", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    await outage();
    get(".app-notices a").focus();
    online();
    await pass();
    expect(news()).toBe("");
    expect(document.activeElement).toBe(get("main"));
  });

  it("elsewhere: is left alone", async () => {
    server.set(id(1), "QUEUED");
    await open();
    await submit();
    await go({ name: "upload" });
    get(".running-panel a").focus();
    get("#cost").focus();
    server.set(id(1), "COMPLETED");
    await pass(3_000);
    expect(document.activeElement).toBe(get("#cost"));
  });
});

describe("the end of the session", () => {
  it("401 in the background: back to sign-in, and nothing more is asked", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    server.set(id(1), 401);
    await pass(3_000);
    expect(getSession()).toBeNull();
    expect(view.querySelector(".app-shell")).toBeNull();
    log = [];
    await pass(HOUR);
    expect(log).toEqual([]);
  });

  it.each(["sign-out first", "directly"])("another user (%s): sees nothing, and late answers change nothing", async (how) => {
    await open();
    await submit();
    await go({ name: "upload" });
    held = [];
    const late = held;
    await pass(3_000);
    expect(late).toHaveLength(1);
    server.set(id(1), "COMPLETED");
    if (how === "sign-out first") act(() => clearSession());
    held = null;
    act(() => signIn("d.e.f"));
    await pass();
    expect(panel()).toBe("");
    late.forEach((release) => release());
    await pass();
    expect(news()).toBe("");
    expect(runningIn()).toEqual([]);
    log = [];
    await pass(HOUR);
    expect(log).toEqual([]);
  });

  it("what was under way for the last user does not go on for the next one", async () => {
    server.set(id(7), "QUEUED");
    held = [];
    await open(); // the list is on its way
    const late = held;
    held = null;
    await submit(); // an assessment waits for its next poll
    expect(late).toHaveLength(1);
    await go({ name: "upload" });
    act(() => clearSession());
    act(() => signIn("d.e.f"));
    await pass();
    log = [];
    rows = [row(7, "QUEUED", 60_000)]; // what the late list says
    late.forEach((release) => release());
    await pass(HOUR);
    expect(log).toEqual([]);
    expect(panel()).toBe("");
  });

  it("a file still being checked when the session ends is never sent, least of all for the next user", async () => {
    await open();
    const event = new Event("drop", { bubbles: true, cancelable: true });
    const files = [new File(["a,b\n"], "secret.csv", { type: "text/csv" })];
    Object.defineProperty(event, "dataTransfer", { value: { files, types: ["Files"] } });
    act(() => void get(".dropzone").dispatchEvent(event));
    const cost = get<HTMLInputElement>("#cost");
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, "5");
    act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
    log = [];
    press("Upload and assess");
    act(() => signIn("d.e.f"));
    await pass(10_000);
    expect(log).toEqual(["GET "]);
    expect(news()).toBe("");
  });

  it("another user directly after the first finds an empty form", async () => {
    await open();
    const cost = get<HTMLInputElement>("#cost");
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, "777");
    act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
    act(() => signIn("d.e.f"));
    await pass();
    expect(get<HTMLInputElement>("#cost").value).toBe("");
  });

  it("a late 401 of the last user does not end the new session", async () => {
    await open();
    await submit();
    await go({ name: "overview" });
    held = [];
    const late = held;
    await pass(3_000);
    expect(late).toHaveLength(1);
    server.set(id(1), 401);
    act(() => clearSession());
    held = null;
    act(() => signIn("d.e.f"));
    late.forEach((release) => release());
    await pass();
    expect(getSession()?.idToken).toBe("d.e.f");
  });

  it("an upload that ends after signing out starts nothing", async () => {
    holdUpload = true;
    await open();
    await submit();
    await go({ name: "overview" });
    act(() => clearSession());
    uploads[0]?.(204);
    await pass(10_000);
    act(() => signIn());
    await pass(10_000);
    expect(calls("POST /1/start")).toBe(0);
    expect(news()).toBe("");
    expect(runningIn()).toEqual([]);
  });

  it("writes nothing to web storage", async () => {
    const write = vi.spyOn(Storage.prototype, "setItem");
    await open();
    await submit();
    await pass(10_000);
    expect(write).not.toHaveBeenCalled();
  });
});

describe("after a refresh or a new sign-in", () => {
  it("asks for the list once and goes on reading what is queued, without starting anything", async () => {
    rows = [row(7, "QUEUED", 60_000)];
    server.set(id(7), "QUEUED");
    await open("/");
    expect(log).toEqual(["GET "]);
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(panel()).toContain("old-7.csv");
    await pass(3_000);
    expect(log).toEqual(["GET ", "GET /7"]);
    server.set(id(7), "COMPLETED");
    await pass(3_000);
    expect(news()).toMatch(/Assessment complete.*old-7\.csv/);
    expect(bodies).toEqual([]);
  });

  it("shows a recent one that was never started as such, asks nothing about it, and drops it after an hour", async () => {
    rows = [row(8, "PENDING", 10 * 60_000)];
    server.set(id(8), "PENDING");
    await open();
    expect(panel()).toContain("Not started");
    expect(panel()).toContain("old-8.csv");
    expect(runningIn()).toEqual([]);
    await pass(49 * 60_000);
    expect(log).toEqual(["GET "]);
    expect(panel()).toContain("old-8.csv");
    await pass(60_000);
    expect(panel()).toBe("");
  });

  it("a not started one can be opened and started, and is then tracked", async () => {
    rows = [row(8, "PENDING", 60_000)];
    server.set(id(8), "PENDING");
    await open();
    act(() => get(".running-panel a").click());
    await pass();
    expect(log).toEqual(["GET ", "GET /8"]);
    await go({ name: "upload" });
    expect(panel()).toContain("Not started");
    await show(8);
    const cost = get<HTMLInputElement>("#resume-cost");
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, "99");
    act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
    choose(get<HTMLSelectElement>("#resume-region"), "us-east-1");
    press("Start");
    await pass();
    expect(bodies).toEqual([{ current_monthly_cost: "99", region: "us-east-1" }]);
    await go({ name: "overview" });
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(panel()).toContain("old-8.csv");
  });

  it("leaves old and finished ones alone, and takes up at most ten", async () => {
    rows = [
      row(1, "PENDING", 61 * 60_000),
      row(2, "QUEUED", 3 * HOUR),
      row(3, "COMPLETED", 60_000),
      row(4, "FAILED", 60_000),
    ];
    await open();
    expect(panel()).toBe("");
    act(() => clearSession());
    rows = Array.from({ length: 14 }, (_, n) => row(20 + n, "QUEUED", 60_000));
    for (let n = 0; n < 14; n += 1) server.set(id(20 + n), "QUEUED");
    act(() => signIn());
    await pass();
    expect(view.querySelectorAll(".running-panel li")).toHaveLength(10);
    // The first row is the newest, and ten of them ask no more often than one does.
    expect(get(".running-panel li").textContent).toContain("old-20.csv");
    log = [];
    await pass(60_000);
    expect(log.length).toBeLessThanOrEqual(21);
    expect(log.length).toBeGreaterThanOrEqual(10);
  });

  it.each([403, 500])("the list fails with %i: nothing is said and everything works", async (status) => {
    listStatus = status;
    await open();
    expect(view.querySelector("main [role=alert]")).toBeNull();
    expect(news()).toBe("");
    await submit();
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(calls("GET ")).toBe(1);
  });

  it("landing on History needs no second request", async () => {
    rows = [row(7, "QUEUED", 60_000)];
    server.set(id(7), "QUEUED");
    await open("/on-prem/history");
    expect(log).toEqual(["GET "]);
    expect(get("tbody").textContent).toContain("old-7.csv");
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
  });

  it("a later list takes up what was started or has ended elsewhere", async () => {
    rows = [row(7, "PENDING", 60_000), row(8, "PENDING", 60_000)];
    await open("/on-prem/history");
    rows = [row(7, "QUEUED", 60_000), row(8, "FAILED", 60_000)];
    server.set(id(7), "QUEUED");
    press("Refresh");
    await pass();
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    await go({ name: "upload" });
    expect(panel()).toContain("old-7.csv");
    expect(panel()).not.toContain("old-8.csv");
    expect(news()).toBe("");
  });

  it("the list knows nothing better than the tracker", async () => {
    await open();
    await submit();
    rows = [row(1, "PENDING", 0, "estate.csv")];
    await go({ name: "history" });
    const status = () => get(".history-status").textContent;
    expect(status()).toBe("Waiting for the malware scan");
    server.set(id(1), "QUEUED");
    await pass(3_000);
    expect(status()).toBe("In progress");
    server.set(id(1), "COMPLETED");
    await pass(3_000);
    expect(status()).toBe("Complete");
    expect(calls("GET ")).toBe(2); // the session's and the page's own
  });
});

describe("where it is shown", () => {
  it("with the group closed and in the narrowed sidebar", async () => {
    await open();
    await submit();
    act(() => get("button[aria-label='On-Prem to AWS menu']").click());
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    act(() => get("button[aria-controls=app-sidebar]").click());
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
    expect(get("nav[aria-label=Main] a").title).toBe("On-Prem to AWS (running)");
  });

  it("on the closed menu button of small screens, in its name too", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width"),
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    await open();
    const menu = get("button[aria-controls=app-sidebar]");
    expect(menu.getAttribute("aria-label")).toBe("Navigation menu");
    await submit();
    expect(menu.getAttribute("aria-label")).toBe("Navigation menu, assessment running");
    expect(menu.querySelector(".menu-running")).not.toBeNull();
    act(() => menu.click());
    expect(runningIn()).toEqual(["On-Prem to AWS"]);
  });
});
