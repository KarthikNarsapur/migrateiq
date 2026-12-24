/** The list of recent assessments: GET /assessments, its validation and its page. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { parseHistory, UnexpectedResponseError } from "../src/api/assessments";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { navigate } from "../src/router";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const config = testConfig();
const HISTORY = "/on-prem/history";
const AWS_HISTORY = "/aws-to-aws/history";
const LIST = `${config.apiBaseUrl}/assessments`;
const id = (n: number) => `0b9f1c1e-4a6e-4f37-9a43-${String(n).padStart(12, "0")}`;
const HOSTILE = `<img src=x onerror=alert(1)>\u202Exslx.${"a".repeat(200)}.csv`;

function item(n: number, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    assessment_id: id(n),
    file_name: `estate-${n}.csv`,
    created_at: "2026-12-22T09:15:00Z",
    status: "COMPLETED",
    servers_total: 1042,
    kind: "servers",
    connected: false,
    ...over,
  };
}
const body = (assessments: unknown, over: Record<string, unknown> = {}) => ({
  window_days: 7,
  truncated: false,
  assessments,
  ...over,
});

describe("parseHistory", () => {
  it("accepts the contract, with and without rows", () => {
    expect(parseHistory(body([]))).toEqual({ rows: [], truncated: false, skipped: 0 });
    expect(parseHistory(body([item(1)], { truncated: true }))).toEqual({
      rows: [
        {
          assessmentId: id(1),
          fileName: "estate-1.csv",
          createdAt: "2026-12-22T09:15:00Z",
          status: "COMPLETED",
          serversTotal: 1042,
          kind: "servers",
          connected: false,
        },
      ],
      truncated: true,
      skipped: 0,
    });
  });

  it.each([
    ["null", null],
    ["an array", []],
    ["no list", body(undefined)],
    ["a list that is an object", body({})],
    ["another window", body([], { window_days: 30 })],
    ["no window", body([], { window_days: undefined })],
    ["truncated as text", body([], { truncated: "false" })],
    ["only malformed rows", body([item(1, { status: "NEW" }), null])],
  ])("fails as a whole on %s", (_label, value) => {
    expect(() => parseHistory(value)).toThrow(UnexpectedResponseError);
  });

  it.each<[string, unknown]>([
    ["null", null],
    ["a non-UUID id", item(2, { assessment_id: "../x" })],
    ["an upper-case id", item(2, { assessment_id: id(2).toUpperCase() })],
    ["a repeated id", item(1)],
    ["an unknown status", item(2, { status: "UPLOAD_PENDING" })],
    ["a status from the prototype", item(2, { status: "constructor" })],
    ["no file name", item(2, { file_name: "" })],
    ["a file name that is not text", item(2, { file_name: 7 })],
    ["a file name over 255 characters", item(2, { file_name: "a".repeat(256) })],
    ["a date without time", item(2, { created_at: "2026-12-22" })],
    ["a date with an offset", item(2, { created_at: "2026-12-22T09:15:00+05:30" })],
    ["30 February", item(2, { created_at: "2026-02-30T09:15:00Z" })],
    ["month 13", item(2, { created_at: "2026-13-01T09:15:00Z" })],
    ["a negative count", item(2, { servers_total: -1 })],
    ["a fractional count", item(2, { servers_total: 1.5 })],
    ["a count as text", item(2, { servers_total: "42" })],
    ["no count field", item(2, { servers_total: undefined })],
    ["of a kind that is null", item(2, { kind: null })],
    ["of an unknown kind", item(2, { kind: "aws" })],
    ["with something else about a connection", item(2, { connected: null })],
    ["connected as text", item(2, { kind: "aws_account", connected: "true" })],
    ["connected but null", item(2, { kind: "aws_account", connected: null })],
    ["a server list from a connection", item(2, { connected: true })],
    ["being read without a connection", item(2, { kind: "aws_account", status: "READING", servers_total: null })],
    ["a count on a failed assessment", item(2, { status: "FAILED" })],
  ])("leaves out and counts a row that is %s", (_label, bad) => {
    const history = parseHistory(body([item(1), bad, item(3)]));
    expect(history.rows.map((row) => row.assessmentId)).toEqual([id(1), id(3)]);
    expect(history.skipped).toBe(1);
  });

  it("takes a row without a kind for a server list: the backend may be older than the site", () => {
    const history = parseHistory(body([item(1, { kind: undefined }), item(2, { kind: "aws_account" })]));
    expect(history.rows.map((row) => row.kind)).toEqual(["servers", "aws_account"]);
    expect(history.skipped).toBe(0);
  });

  it("counts a file name in characters, not UTF-16 units", () => {
    expect(parseHistory(body([item(1, { file_name: "😀".repeat(255) })])).skipped).toBe(0);
  });

  it("shows at most 200 rows, and says when there were more", () => {
    const many = Array.from({ length: 201 }, (_, n) => item(n));
    expect(parseHistory(body(many.slice(1)))).toMatchObject({ truncated: false, skipped: 0 });
    const history = parseHistory(body(many));
    expect(history.rows).toHaveLength(200);
    expect(history.truncated).toBe(true);
  });
});

let root: Root | null = null;
let container: HTMLElement | null = null;
interface Call {
  readonly signal: AbortSignal | null | undefined;
  readonly answer: (response: Response) => void;
  readonly fail: (error: unknown) => void;
}
/** The list calls, answered by hand and deaf to abort, so that a late answer really arrives. */
let calls: Call[] = [];
let others: Array<[string, string]> = [];
let one: () => Response | Promise<Response> = () => jsonResponse(200, { status: "PENDING" });
let finishUpload: () => void = () => undefined;

beforeEach(() => {
  calls = [];
  others = [];
  one = () => jsonResponse(200, { status: "PENDING" });
  vi.spyOn(window, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    if (url === LIST) {
      expect(init?.method).toBe("GET");
      expect(init?.body).toBeUndefined();
      return new Promise((answer, fail) => calls.push({ signal: init?.signal, answer, fail }));
    }
    if (url === `${LIST}/upload-url`) {
      const fields = { key: "incoming/x", "Content-Type": "text/csv", policy: fakePolicy() };
      const upload = { url: `${config.uploadOrigin}/`, fields };
      return Promise.resolve(jsonResponse(200, { assessment_id: id(1), upload, expires_in: 300 }));
    }
    if (url.startsWith(config.uploadOrigin)) {
      return new Promise((done) => (finishUpload = () => done(new Response(null, { status: 204 }))));
    }
    others.push([init?.method ?? "", url]);
    if (url.endsWith("/start")) return Promise.resolve(jsonResponse(202, { status: "QUEUED" }));
    return Promise.resolve(one());
  });
});

afterEach(() => {
  vi.useRealTimers();
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

const signIn = () => setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
function render(path = HISTORY): HTMLElement {
  signIn();
  window.history.replaceState(null, "", path);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<App config={config} signInError={null} />));
  return container;
}
function get<T extends HTMLElement>(view: HTMLElement, selector: string): T {
  const found = view.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
}
const wait = () => act(() => new Promise((done) => setTimeout(done, 30)));
async function answer(index: number, value: unknown, status = 200): Promise<void> {
  calls[index]?.answer(jsonResponse(status, value));
  await wait();
}
const button = (view: HTMLElement, label: string) => {
  const found = [...view.querySelectorAll<HTMLButtonElement>("main button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`no button ${label}`);
  return found;
};
const press = (view: HTMLElement, label: string) => act(() => button(view, label).click());
const main = (view: HTMLElement) => get(view, "main").textContent ?? "";
const files = (view: HTMLElement) => [...view.querySelectorAll("tbody th")].map((th) => th.textContent);
const summary = (view: HTMLElement) => get(view, ".history-summary [role=status]").textContent;

describe("the history page", () => {
  it("does not poll", async () => {
    // Before the page is there, or a timer that it sets would be a real one.
    vi.useFakeTimers();
    const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    const view = render();
    await pass(10);
    calls[0]?.answer(jsonResponse(200, body([item(1)])));
    await pass(10);
    expect(files(view)).toEqual(["estate-1.csv"]);
    // Less than the session lasts: without one no call would be made either.
    await pass(1_200_000);
    expect(view.querySelector(".app-shell")).not.toBeNull();
    expect(calls).toHaveLength(1);
  });

  it("loads once when opened, and says so", async () => {
    const view = render();
    expect(get(view, "h1").textContent).toBe("On-Prem to AWS history");
    expect(main(view)).toContain("last 7 days");
    expect(summary(view)).toBe("Loading your assessments…");
    expect(main(view)).not.toContain("No assessments");
    await answer(0, body([item(1), item(2)]));
    expect(summary(view)).toBe("Showing 2 assessments, newest first.");
    expect(files(view)).toEqual(["estate-1.csv", "estate-2.csv"]);
    expect(calls).toHaveLength(1);
  });

  const AWS = { kind: "aws_account", file_name: "migrateiq-aws-inventory.json" };
  it.each([
    [HISTORY, "On-Prem to AWS history", ["estate-1.csv", "estate-3.csv"]],
    [AWS_HISTORY, "AWS to AWS history", [AWS.file_name]],
  ])("%s lists only its own kind", async (path, title, expected) => {
    const view = render(path);
    // A row without a kind comes from a service that only knew server lists.
    await answer(0, body([item(1), item(2, AWS), item(3, { kind: undefined })]));
    expect(get(view, "h1").textContent).toBe(title);
    expect(files(view)).toEqual(expected);
    expect(summary(view)).toMatch(new RegExp(`^Showing ${expected.length} assessments?`));
  });

  it.each([
    [HISTORY, [item(2, AWS)], "On-Prem to AWS", "server list", "/on-prem/new"],
    [AWS_HISTORY, [item(1)], "AWS to AWS", "started one for an AWS account", "/aws-to-aws"],
  ])("%s with assessments of the other kind only: is empty in its own words", async (path, list, option, upload, start) => {
    const view = render(path);
    await answer(0, body(list));
    expect(view.querySelector("table")).toBeNull();
    expect(main(view)).toContain(`No ${option} assessments in the last 7 days`);
    expect(main(view)).toContain(upload);
    press(view, "Start a new assessment");
    expect(window.location.pathname).toBe(start);
  });

  it.each([
    ["cut", body([item(1)], { truncated: true })],
    ["not all readable", body([item(1), null])],
  ])("does not claim that there are none when the list is %s and has only the other kind", async (_label, value) => {
    const view = render(AWS_HISTORY);
    await answer(0, value);
    expect(summary(view)).toContain("No AWS to AWS assessments among the ones we received.");
    expect(main(view)).toContain("There may be some that are missing from this list.");
    expect(main(view)).not.toMatch(/in the last 7 days\.?Your|assessments in the last 7 days|once you have uploaded/);
    button(view, "Start a new assessment");
  });

  it("the other history is loaded anew, and shows nothing of the first", async () => {
    const view = render();
    await answer(0, body([item(1), item(2, AWS)]));
    act(() => navigate({ name: "aws-history" }));
    expect(calls).toHaveLength(2);
    expect(view.querySelector("table")).toBeNull();
    await answer(1, body([item(1), item(2, AWS)]));
    expect(files(view)).toEqual([AWS.file_name]);
  });

  it("is a table with headers, the local time and no costs", async () => {
    const view = render();
    await answer(0, body([item(1)]));
    expect([...view.querySelectorAll("thead th[scope=col]")].map((th) => th.textContent)).toEqual([
      "File",
      "Created",
      "Status",
      "Servers",
    ]);
    expect(view.querySelectorAll("tbody th[scope=row]")).toHaveLength(1);
    // Labels for the stacked layout must not be read out on top of the headers.
    for (const label of view.querySelectorAll(".cell-label")) expect(label.getAttribute("aria-hidden")).toBe("true");
    const time = get<HTMLTimeElement>(view, "time");
    const local = new Date("2026-12-22T09:15:00Z");
    expect(time.dateTime).toBe("2026-12-22T09:15:00Z");
    expect(time.textContent).toContain(`${local.getDate()} Dec 2026`);
    expect(time.textContent).toContain(`${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}`);
    expect(get(view, "td.num").textContent).toContain("1,042");
    expect(main(view)).not.toMatch(/[$₹%]|USD|cost/i);
  });

  it.each([
    ["PENDING", "Not started. Open it to start.", "Enter the current monthly cost and choose the AWS Region to start this assessment"],
    ["QUEUED", "In progress", "Assessing the inventory"],
    ["COMPLETED", "Complete", "no longer available"],
    ["REJECTED", "File not accepted", "The file could not be accepted."],
    ["INVALID", "File could not be read", "Problems found (1)"],
    ["FAILED", "Could not be completed", "Upload the file again to retry."],
    ["EXPIRED", "Expired before it finished", "Upload the file again to retry."],
  ])("%s: words, an icon and a link to a page with something to do", async (status, words, opened) => {
    one = () =>
      status === "COMPLETED"
        ? jsonResponse(410, { error: { correlation_id: "abcd-1234-efgh" } })
        : jsonResponse(200, { status, errors: ["3:name:formula_like"] });
    const view = render();
    await answer(0, body([item(1, { status, servers_total: null })]));
    const cell = get(view, ".history-status");
    expect(cell.textContent).toBe(words);
    expect(cell.querySelector("svg[aria-hidden=true]")).not.toBeNull();
    expect(get(view, "td.num").textContent).toContain("Not available");
    const link = get<HTMLAnchorElement>(view, "tbody a");
    expect(link.getAttribute("href")).toBe(`/assessments/${id(1)}`);
    act(() => link.click());
    await wait();
    expect(window.location.pathname).toBe(`/assessments/${id(1)}`);
    expect(others).toEqual([["GET", `${LIST}/${id(1)}`]]);
    expect(main(view)).toContain(opened);
    expect(main(view)).toContain("New assessment");
    if (status === "PENDING") {
      expect(main(view)).toContain("Not started yet.");
      expect(calls).toHaveLength(1); // the list has said what it is
      expect(main(view)).not.toContain("Waiting for the malware scan");
    }
  });

  it("leaves a modified click on a file to the browser", async () => {
    const view = render();
    await answer(0, body([item(1)]));
    const click = new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true });
    // jsdom cannot open a tab: only look at whether the page took the click over.
    let taken = true;
    window.addEventListener("click", (event) => { taken = event.defaultPrevented; event.preventDefault(); }, { once: true });
    act(() => void get(view, "tbody a").dispatchEvent(click));
    expect(taken).toBe(false);
    expect(window.location.pathname).toBe(HISTORY);
  });

  it("shows a hostile file name as text, isolated from the text around it", async () => {
    const view = render();
    await answer(0, body([item(1, { file_name: HOSTILE })]));
    expect(get(view, "tbody th bdi").textContent).toBe(HOSTILE);
    expect(view.querySelector("main img, main script")).toBeNull();
  });

  it("tells two uploads of the same file apart by their date", async () => {
    const view = render();
    const file_name = "estate.csv";
    await answer(0, body([item(1, { file_name }), item(2, { file_name, created_at: "2026-12-20T09:15:00Z" })]));
    const dates = [...view.querySelectorAll("tbody a")].map(
      (link) => document.getElementById(link.getAttribute("aria-describedby") ?? "")?.textContent,
    );
    expect(dates[0]).toContain("22 Dec 2026");
    expect(dates[1]).toContain("20 Dec 2026");
  });

  it("empty: offers a new assessment", async () => {
    const view = render();
    await answer(0, body([]));
    expect(view.querySelector("table")).toBeNull();
    expect(main(view)).toContain("No On-Prem to AWS assessments in the last 7 days");
    press(view, "Start a new assessment");
    expect(window.location.pathname).toBe("/on-prem/new");
  });

  it("truncated: says that newer ones may be missing, and never claims there are none", async () => {
    const view = render();
    await answer(0, body([item(1)], { truncated: true }));
    expect(main(view)).toContain("may be missing, newer ones included");
    expect(summary(view)).toBe("Showing 1 assessment. This list may be incomplete.");
    press(view, "Refresh");
    await answer(1, body([], { truncated: true }));
    expect(main(view)).toContain("This list may be incomplete");
    expect(main(view)).not.toMatch(/No .*assessments in the last 7 days|No assessments/);
    button(view, "Start a new assessment");
  });

  it("says when a malformed row was left out", async () => {
    const view = render();
    await answer(0, body([item(1), item(2, { status: "SECRET" })]));
    expect(files(view)).toEqual(["estate-1.csv"]);
    expect(main(view)).toContain("because the details received were not valid");
    expect(summary(view)).toBe("Showing 1 assessment. 1 assessment could not be shown.");
    expect(main(view)).not.toContain("SECRET");
  });

  it.each([400, 403, 404, 429, 500, 503])("error %i: fixed words, the reference and a retry", async (status) => {
    const view = render();
    await answer(0, { error: { code: "x", message: "SECRET", correlation_id: "abcd-1234-efgh" } }, status);
    const alert = get(view, "main [role=alert]").textContent ?? "";
    expect(alert).toContain("Reference: abcd-1234-efgh");
    expect(alert).not.toMatch(/SECRET|This assessment|the file/i);
    expect(main(view)).not.toContain("No assessments");
    press(view, "Try again");
    expect(document.activeElement).toBe(button(view, "Refresh"));
    expect(view.querySelector("main [role=alert]")).toBeNull();
    await answer(1, body([item(1)]));
    expect(files(view)).toEqual(["estate-1.csv"]);
  });

  it("reports a network failure and an unexpected answer", async () => {
    const view = render();
    calls[0]?.fail(new TypeError("Failed to fetch"));
    await wait();
    expect(get(view, "main [role=alert]").textContent).toContain("Something went wrong");
    press(view, "Refresh");
    await answer(1, { assessments: [] });
    expect(get(view, "main [role=alert]").textContent).toContain("unexpected answer");
    expect(main(view)).not.toContain("No assessments");
  });

  it("keeps the list when a refresh fails, and says that it is the old one", async () => {
    const view = render();
    await answer(0, body([item(1)]));
    press(view, "Refresh");
    expect(files(view)).toEqual(["estate-1.csv"]);
    await answer(1, {}, 500);
    expect(files(view)).toEqual(["estate-1.csv"]);
    expect(main(view)).toContain("from before this refresh");
  });
});

describe("stale answers", () => {
  it("a list that was on its way during a deletion does not bring the deleted one back", async () => {
    one = () => jsonResponse(200, { status: "FAILED" });
    const view = render(`/assessments/${id(1)}`);
    await wait();
    one = () => jsonResponse(200, { assessment_id: id(1), deleted: true });
    press(view, "Delete assessment");
    press(view, "Yes, delete");
    await wait();
    act(() => navigate({ name: "history" }));
    // It still says that the deleted one runs.
    await answer(0, body([item(1, { status: "QUEUED", servers_total: null }), item(2)]));
    expect(files(view)).toEqual(["estate-2.csv"]);
    expect(view.querySelector(".app-nav-running")).toBeNull();
  });

  it("only the last refresh counts, whatever the order of the answers", async () => {
    const view = render();
    press(view, "Refresh");
    press(view, "Refresh");
    // The first one belongs to the session, not to the page: it goes on, but the page ignores it.
    expect(calls.map((call) => call.signal?.aborted)).toEqual([false, true, false]);
    await answer(2, body([item(3)]));
    await answer(0, body([item(1)]));
    await answer(1, {}, 500);
    expect(files(view)).toEqual(["estate-3.csv"]);
    expect(view.querySelector("main [role=alert]")).toBeNull();
  });

  it("an earlier answer does not end the loading of a later one", async () => {
    const view = render();
    press(view, "Refresh");
    await answer(0, body([item(1)]));
    expect(summary(view)).toBe("Loading your assessments…");
    expect(view.querySelector("table")).toBeNull();
  });

  it("after leaving: ignored, and opening the page again asks again", async () => {
    const view = render();
    await answer(0, body([item(1)]));
    press(view, "Refresh");
    act(() => navigate({ name: "overview" }));
    expect(calls[1]?.signal?.aborted).toBe(true);
    await answer(1, body([item(1)]));
    expect(get(view, "h1").textContent).toBe("On-Prem to AWS");
    act(() => navigate({ name: "history" }));
    expect(calls).toHaveLength(3);
    expect(view.querySelector("table")).toBeNull();
    await answer(2, body([item(2)]));
    expect(files(view)).toEqual(["estate-2.csv"]);
  });

  it("after signing out: ignored, and nothing is left for the next session", async () => {
    const view = render();
    await answer(0, body([item(1)]));
    press(view, "Refresh");
    act(() => clearSession());
    expect(calls[1]?.signal?.aborted).toBe(true);
    await answer(1, body([item(2)]));
    expect(view.textContent).not.toContain("estate-");
    act(() => signIn());
    expect(calls).toHaveLength(3);
    expect(view.textContent).not.toContain("estate-");
  });

  it("a refused token ends the session", async () => {
    const view = render();
    await answer(0, {}, 401);
    expect(view.querySelector(".app-shell")).toBeNull();
  });

  it("writes nothing to web storage", async () => {
    const write = vi.spyOn(Storage.prototype, "setItem");
    render();
    await answer(0, body([item(1)]));
    expect(write).not.toHaveBeenCalled();
  });
});

describe("an assessment opened from the history while its file is still uploading", () => {
  it("says so, asks nothing about it, and starts with the typed cost once the upload finishes", async () => {
    const view = render("/on-prem/new");
    const drop = new Event("drop", { bubbles: true, cancelable: true });
    const dropped = [new File(["a,b\n"], "estate.csv", { type: "text/csv" })];
    Object.defineProperty(drop, "dataTransfer", { value: { files: dropped, types: ["Files"] } });
    act(() => void get(view, ".dropzone").dispatchEvent(drop));
    const cost = get<HTMLInputElement>(view, "#cost");
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, "12500");
    act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
    choose(get<HTMLSelectElement>(view, "#region"), "eu-west-1");
    press(view, "Upload and assess");
    await wait();
    act(() => navigate({ name: "history" }));
    await answer(0, body([item(1, { status: "PENDING", servers_total: null })]));
    expect(get(view, ".history-status").textContent).toBe("Uploading the file");
    act(() => get(view, "tbody a").click());
    await wait();
    expect(main(view)).toContain("Uploading the file");
    expect(view.querySelector("#resume-cost")).toBeNull();
    expect(others).toEqual([]);
    finishUpload();
    await wait();
    expect(others).toEqual([["POST", `${LIST}/${id(1)}/start`]]);
    expect(main(view)).toContain("Assessing the inventory");
    expect(get(view, ".app-notices").textContent).toBe("");
  });
});

describe("starting one that was not started", () => {
  async function openPending(): Promise<HTMLElement> {
    const view = render(`/assessments/${id(1)}`);
    await answer(0, body([item(1, { status: "PENDING", servers_total: null })]));
    const cost = get<HTMLInputElement>(view, "#resume-cost");
    cost.focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost, "12500");
    act(() => void cost.dispatchEvent(new Event("input", { bubbles: true })));
    choose(get<HTMLSelectElement>(view, "#resume-region"), "eu-west-1");
    return view;
  }

  it("needs both the cost and the region, and says which is missing", async () => {
    const view = render(`/assessments/${id(1)}`);
    await answer(0, body([item(1, { status: "PENDING", servers_total: null })]));
    const before = others.length;
    press(view, "Start");
    await wait();
    expect(get(view, "#resume-cost-problem").textContent).toContain("plain number");
    expect(get(view, "#resume-region-problem").textContent).toContain("Choose the AWS Region");
    expect(others).toHaveLength(before);
    choose(get<HTMLSelectElement>(view, "#resume-region"), "eu-west-1");
    expect(view.querySelector("#resume-region-problem")).toBeNull();
    press(view, "Start");
    await wait();
    expect(others).toHaveLength(before);
  });

  it("takes the focus from the cost form to the status", async () => {
    const view = await openPending();
    press(view, "Start");
    await wait();
    expect(view.querySelector("#resume-cost")).toBeNull();
    expect(document.activeElement).toBe(get(view, ".status-card"));
  });

  it("does so too when the window went to the background with the focus in the form", async () => {
    const view = await openPending();
    const field = get(view, "#resume-cost");
    // Another window comes to the front: the field gets a blur but stays the active element.
    act(() => void field.dispatchEvent(new FocusEvent("focusout", { bubbles: true })));
    expect(document.activeElement).toBe(field);
    act(() => get<HTMLFormElement>(view, ".resume-form").requestSubmit());
    await wait();
    expect(document.activeElement).toBe(get(view, ".status-card"));
  });

  it("leaves the focus alone when it is not in the cost form", async () => {
    const view = await openPending();
    button(view, "New assessment").focus();
    act(() => get<HTMLFormElement>(view, ".resume-form").requestSubmit());
    await wait();
    expect(view.querySelector("#resume-cost")).toBeNull();
    expect(document.activeElement).toBe(button(view, "New assessment"));
  });
});
