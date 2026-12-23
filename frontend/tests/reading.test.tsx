/** Testing a connection and reading the connected account: the page, the assessment's page and the history. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { navigate, type Route } from "../src/router";
import { choose, jsonResponse, READER_ROLE_ARN, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const OFF = testConfig();
const ON = { ...OFF, accountReaderRoleArn: READER_ROLE_ARN };
const PATH = "/aws-to-aws/connect";
const HISTORY = "/aws-to-aws/history";
const MINUTE = 60_000;
const id = (n: number) => `0b9f1c1e-4a6e-4f37-9a43-${String(n).padStart(12, "0")}`;
const A = id(7);
const PAGE = `/assessments/${A}`;
const HOSTILE = "<img src=x onerror=alert(1)>";
const LIMIT = { error: { code: "limit_reached", message: "server text", correlation_id: "abcd-1234" } };

let root: Root | null = null;
let view: HTMLElement;
let stored: Array<Record<string, unknown>>;
let rows: unknown[];
let listStatus: number;
/** What the service says of the assessment. */
let state: Record<string, unknown>;
/** Answers for the next POST, instead of the normal one. "none": the network is away. */
let refuse: Response | "none" | null;
/** Everything but the list of assessments: "METHOD path", and the bodies. */
let log: string[];
let bodies: unknown[];

const connection = (n: number, over: Record<string, unknown> = {}): Record<string, unknown> => ({
  connection_id: id(n),
  external_id: "7d1f0c52-93ab-4c1e-8f00-000000000001",
  label: `Account ${n}`,
  account_last4: "6666",
  status: "UNTESTED",
  created_at: "2026-12-20T09:15:00Z",
  tested_at: null,
  problem: null,
  ...over,
});
const CONNECTED = { status: "CONNECTED", tested_at: "2026-12-22T09:15:00Z" };
const row = (status: string, ageMs = MINUTE, name = "Account 1", connected = true) => ({
  assessment_id: A,
  file_name: name,
  created_at: new Date(Date.now() - ageMs).toISOString().replace(/\.\d+Z/, "Z"),
  status,
  servers_total: null,
  kind: "aws_account",
  connected,
});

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
  stored = [];
  rows = [];
  listStatus = 200;
  state = { status: "READING" };
  refuse = null;
  log = [];
  bodies = [];
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"], now: Date.parse("2026-12-23T10:00:00Z") });
  vi.spyOn(window, "fetch").mockImplementation((input, init) => {
    const path = String(input).slice(OFF.apiBaseUrl.length);
    const method = init?.method ?? "";
    if (path === "/assessments") {
      return Promise.resolve(jsonResponse(listStatus, { window_days: 7, truncated: false, assessments: rows }));
    }
    log.push(`${method} ${path}`);
    if (method === "POST") {
      bodies.push(JSON.parse(String(init?.body)));
      const answer = refuse;
      refuse = null;
      if (answer === "none") return Promise.reject(new TypeError("Failed to fetch"));
      if (answer !== null) return Promise.resolve(answer);
    }
    if (path === "/connections") return Promise.resolve(jsonResponse(200, { connections: stored }));
    const [, , connectionId, action] = path.split("/");
    if (action === "test") {
      stored = stored.map((one) => (one.connection_id === connectionId ? { ...one, status: "TESTING", problem: null } : one));
      return Promise.resolve(jsonResponse(202, stored.find((one) => one.connection_id === connectionId)));
    }
    if (action === "assessments") return Promise.resolve(jsonResponse(202, { assessment_id: A, status: "READING" }));
    return Promise.resolve(jsonResponse(state.status === "FAILED" ? 200 : 202, state));
  });
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  view.remove();
  clearSession();
  vi.useRealTimers();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

async function open(path = PATH, config: typeof OFF = ON): Promise<void> {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 8 * 3600, email: null });
  window.history.replaceState(null, "", path);
  view = document.createElement("div");
  document.body.append(view);
  root = createRoot(view);
  act(() => root?.render(<App config={config} signInError={null} />));
  await pass();
}
/** Forget everything in memory, as a reload does. */
async function reload(path: string, config: typeof OFF = ON): Promise<void> {
  act(() => root?.unmount());
  view.remove();
  log = [];
  bodies = [];
  await open(path, config);
}
const go = async (route: Route) => {
  act(() => navigate(route));
  await pass();
};
const button = (name: string): HTMLButtonElement => {
  const found = [...view.querySelectorAll<HTMLButtonElement>("main button")].find((b) => b.textContent === name);
  if (found === undefined) throw new Error(`no button ${name}`);
  return found;
};
const press = async (name: string) => {
  act(() => button(name).click());
  await pass();
};
const main = () => view.querySelector("main")?.textContent ?? "";
const alerts = () => [...view.querySelectorAll("main [role=alert]")].map((one) => one.textContent);
/** The live region of a connection. */
const said = (n = 0) => view.querySelectorAll(".connection [role=status]")[n]?.textContent ?? "";
const calls = (call: string) => log.filter((one) => one === call).length;
const finish = (over: Record<string, unknown>) => {
  stored = stored.map((one) => (one.status === "TESTING" ? { ...one, tested_at: "2026-12-23T10:00:05Z", ...over } : one));
};
function visibility(value: "visible" | "hidden"): void {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(value);
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
}

describe("testing a connection", () => {
  const LIST = "GET /connections";
  const start = async () => {
    stored = [connection(1)];
    await open();
    log = [];
    await press("Test connection Account 1");
  };

  it("asks every 3 s until there is a result, says it, and leaves the focus where it was", async () => {
    stored = [connection(1)];
    await open();
    expect(said()).toContain("Not tested yet");
    log = [];
    button("Test connection Account 1").focus();
    await press("Test connection Account 1");
    expect(log).toEqual([`POST /connections/${id(1)}/test`]);
    expect(bodies).toEqual([{}]);
    expect(said()).toBe("Account 1: Testing the connection…");
    // Pressing it again meanwhile costs none of the 10 tests an hour.
    expect(button("Test connection Account 1").getAttribute("aria-disabled")).toBe("true");
    await press("Test connection Account 1");
    await pass(3_000);
    expect(log.slice(1)).toEqual([LIST]);
    finish({ status: "CONNECTED" });
    await pass(3_000);
    expect(said()).toContain("Connected. Last test: 23 Dec 2026.");
    expect(said()).toContain("IAM user and role access to Billing information");
    expect(document.activeElement).toBe(button("Test connection Account 1"));
    expect(button("Read my account Account 1").disabled).toBe(false);
    await pass(10 * MINUTE);
    expect(calls(LIST)).toBe(2);
  });

  it.each([
    ["role_refused", "REFUSED", "Access refused", /name MigrateIQReadOnly, made with the template of this connection.*wait a minute/],
    ["external_id_not_required", "REFUSED", "Access refused", /does not ask for the external ID.*Delete the role and create it again/],
    ["try_again", "UNTESTED", "Could not be tested", /AWS did not answer clearly.*Test again in a minute/],
  ])("explains %s", async (problem, status, text, words) => {
    await start();
    finish({ status, problem });
    await pass(3_000);
    expect(said()).toContain(text);
    expect(said()).toMatch(words);
    expect(main()).not.toContain(problem);
    expect(main()).not.toContain("Read my account");
    expect(button("Test connection Account 1").getAttribute("aria-disabled")).toBe("false");
  });

  it("stops after a minute without a result, and can then be tested again", async () => {
    await start();
    await pass(10 * MINUTE);
    expect(calls(LIST)).toBe(20);
    expect(said()).toContain("No test result yet");
    await press("Test connection Account 1");
    expect(calls(`POST /connections/${id(1)}/test`)).toBe(2);
    expect(said()).toContain("Testing the connection…");
    finish({ status: "CONNECTED" });
    await pass(3_000);
    expect(said()).toContain("Connected.");
  });

  it("asks nothing in a hidden tab, and goes on when it is shown", async () => {
    await start();
    visibility("hidden");
    await pass(5 * MINUTE);
    expect(calls(LIST)).toBe(0);
    finish({ status: "CONNECTED" });
    visibility("visible");
    await pass(3_000);
    expect(said()).toContain("Connected.");
  });

  it("stops when the page is left, and goes on when it is opened during a test", async () => {
    await start();
    await go({ name: "aws-to-aws" });
    await pass(MINUTE);
    expect(calls(LIST)).toBe(0);
    await go({ name: "aws-connect" });
    finish({ status: "CONNECTED" });
    await pass(3_000);
    expect(said()).toContain("Connected.");
  });

  it("goes on after a failed question, and never brings back what was disconnected", async () => {
    stored = [connection(2, { status: "TESTING" }), connection(1)];
    await open();
    vi.mocked(window.fetch).mockResolvedValueOnce(jsonResponse(503, {}));
    await pass(3_000);
    expect(alerts()).toEqual([]);
    // An older answer still has a third one, and another state of the first.
    stored = [connection(3), connection(2, { ...CONNECTED }), connection(1, { status: "REFUSED" })];
    await pass(3_000);
    expect(view.querySelectorAll(".connection")).toHaveLength(2);
    expect(said(0)).toContain("Connected.");
    expect(said(1)).toContain("Not tested yet");
  });

  it.each<[string, () => Response, RegExp]>([
    ["the limit", () => jsonResponse(429, LIMIT), /limit of 10 tests an hour/],
    ["API Gateway's own 429", () => jsonResponse(429, { error: "request_rejected", correlation_id: "abcd-1234" }), /Too many requests\. Wait a moment/],
    ["an unknown connection", () => jsonResponse(404, {}), /connection was not found/],
    ["a failure", () => jsonResponse(500, {}), /Something went wrong/],
  ])("says when a test did not start: %s", async (_label, answer, words) => {
    stored = [connection(1)];
    await open();
    refuse = answer();
    await press("Test connection Account 1");
    expect(alerts()).toEqual([expect.stringMatching(words)]);
    expect(main()).not.toContain("server text");
    expect(said()).toContain("Not tested yet");
  });
});

describe("reading an account", () => {
  const ask = async (over: Record<string, unknown> = {}) => {
    stored = [connection(1, { ...CONNECTED, ...over })];
    await open();
    log = [];
    await press(`Read my account ${String(stored[0]?.label)}`);
  };

  it("asks first: only reads, the charge, the time and where to find it", async () => {
    await ask({ label: HOSTILE });
    const question = view.querySelector("[role=alertdialog]");
    for (const words of [HOSTILE, "It only reads.", "about 1 USD at most", "up to 15 minutes", "in History"]) {
      expect(question?.textContent).toContain(words);
    }
    expect(view.querySelector("main img")).toBeNull();
    expect(document.activeElement?.textContent).toBe("Cancel");
    await press("Cancel");
    expect(document.activeElement).toBe(button(`Read my account ${HOSTILE}`));
    expect(log).toEqual([]);
  });

  it("reads, waits, then starts by itself and is assessed", async () => {
    await ask();
    await press("Yes, read it");
    expect(window.location.pathname).toBe(PAGE);
    expect(log).toEqual([`POST /connections/${id(1)}/assessments`, `POST /assessments/${A}/start`]);
    expect(bodies).toEqual([{}, {}]);
    expect(main()).toContain("Reading your AWS account. This can take up to 15 minutes.");
    expect(main()).toContain("You can close this page. Come back within a day to finish it");
    expect(main()).not.toMatch(/upload|malware/i);
    expect(view.querySelector(".stages")).toBeNull();
    expect([...view.querySelectorAll("main button")].map((b) => b.textContent)).toEqual(["New assessment"]);
    log = [];
    await pass(9_000);
    expect(log).toEqual([]);
    await pass(51_000);
    expect(log).toEqual(Array(6).fill(`POST /assessments/${A}/start`));

    state = { status: "PENDING" };
    await pass(10_000);
    expect(main()).toContain("Waiting for the malware scan to finish");
    expect(main()).toContain("sign in again within a day");
    expect(view.querySelectorAll(".stages li")).toHaveLength(3);
    state = { status: "QUEUED" };
    await pass(3_000);
    expect(main()).toContain("Assessing the inventory");
    log = [];
    await pass(3_000);
    expect(log).toEqual([`GET /assessments/${A}`]);
  });

  it("sends a move at once, while the account is still being read, so the page can be closed", async () => {
    await ask();
    act(() => view.querySelector<HTMLInputElement>("input[name=read-move-wanted]")?.click());
    expect(view.querySelector("[role=alertdialog]")?.textContent).toContain("You can close the page meanwhile");
    expect(view.querySelector("[role=alertdialog]")?.textContent).not.toMatch(/tab open|file/);
    await press("Yes, read it");
    expect(log).toEqual([]);
    expect(document.activeElement?.id).toBe("read-move-target");
    choose(view.querySelector("#read-move-target") as HTMLSelectElement, "eu-west-1");
    await press("Yes, read it");
    const move = { move: { target_region: "eu-west-1", account: "same", both_sides_days: 30 } };
    expect(bodies).toEqual([{}, move]);
    expect(main()).toContain("You can close this page");
  });

  it("sends the move again when the first start call got no answer", async () => {
    await ask();
    act(() => view.querySelector<HTMLInputElement>("input[name=read-move-wanted]")?.click());
    choose(view.querySelector("#read-move-target") as HTMLSelectElement, "eu-west-1");
    const started = jsonResponse(202, { assessment_id: A, status: "READING" });
    vi.mocked(window.fetch).mockResolvedValueOnce(started).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await press("Yes, read it");
    expect(bodies).toEqual([]);
    await pass(5_000);
    expect(bodies).toEqual([{ move: { target_region: "eu-west-1", account: "same", both_sides_days: 30 } }]);
  });

  it("goes on when the page was left before the answer, without coming back to it", async () => {
    await ask();
    let answer: (response: Response) => void = () => undefined;
    vi.mocked(window.fetch).mockReturnValueOnce(new Promise((done) => (answer = done)));
    await press("Yes, read it");
    expect(button("Starting…").disabled).toBe(true);
    await go({ name: "aws-to-aws" });
    answer(jsonResponse(202, { assessment_id: A, status: "READING" }));
    await pass();
    expect(window.location.pathname).toBe("/aws-to-aws");
    expect(view.querySelector(".running-panel")?.textContent).toMatch(/Account 1.*Reading your AWS account/);
    expect(log).toEqual([`POST /assessments/${A}/start`]);
  });

  it.each<[string, () => Response | "none", RegExp]>([
    ["not connected any more", () => jsonResponse(409, {}), /being read already, or .*not in the state Connected/],
    ["the limit", () => jsonResponse(429, LIMIT), /limit of 5 readings a day/],
    ["API Gateway's own 429", () => jsonResponse(429, { error: "request_rejected" }), /Too many requests\. Wait a moment/],
    ["an unknown connection", () => jsonResponse(404, {}), /connection was not found/],
    // It may have started all the same, and a second one costs again.
    ["no answer", () => "none", /could not confirm.*history before you try again/],
    ["a failure", () => jsonResponse(500, {}), /could not confirm/],
    ["an unexpected answer", () => jsonResponse(202, {}), /could not confirm/],
  ])("says when a reading did not start: %s", async (_label, answer, words) => {
    await ask();
    stored = [connection(1)];
    refuse = answer();
    await press("Yes, read it");
    expect(alerts()).toEqual([expect.stringMatching(words)]);
    expect(main()).not.toContain("server text");
    expect(window.location.pathname).toBe(PATH);
    expect(view.querySelector("[role=alertdialog]")).toBeNull();
    // The list was loaded again.
    expect(said()).toContain("Not tested yet");
  });
});

describe("a reading, later", () => {
  it.each([ON, OFF])("opened from the history: follows and starts by itself, also when the feature is off", async (config) => {
    rows = [row("READING")];
    await open(HISTORY, config);
    expect(view.querySelector(".history-table tbody")?.textContent).toMatch(/Account 1.*Reading your account/);
    act(() => view.querySelector<HTMLElement>(".history-table a")?.click());
    await pass();
    expect(main()).toContain("Reading your AWS account.");
    state = { status: "PENDING" };
    await pass(10_000);
    state = { status: "QUEUED" };
    await pass(3_000);
    expect(main()).toContain("Assessing the inventory");
    expect(bodies.every((body) => JSON.stringify(body) === "{}")).toBe(true);
    await go({ name: "aws-history" });
    expect(view.querySelector(".history-table tbody")?.textContent).toContain("In progress");
  });

  it.each(["Account 1", "estate.json"])("%s, read while nobody was here, up to a day ago: starts by itself, on its page and anywhere else", async (label) => {
    state = { status: "PENDING" };
    rows = [row("PENDING", 20 * 60 * MINUTE, label)];
    await open(PAGE);
    expect(log).toContain(`POST /assessments/${A}/start`);
    expect(view.querySelector("form")).toBeNull();
    expect(main()).toContain("Waiting for the malware scan");
    await reload("/");
    await pass(3_000);
    expect(log).toEqual([`POST /assessments/${A}/start`]);
    expect(bodies).toEqual([{}]);
  });

  it("works from its address alone when the list fails", async () => {
    listStatus = 500;
    await open(PAGE);
    expect(log).toEqual([`GET /assessments/${A}`]);
    expect(main()).toContain("Reading your AWS account.");
    expect(view.querySelector(".back-link")?.textContent).toBe("Back to AWS to AWS history");
    state = { status: "PENDING" };
    await pass(10_000);
    expect(log.at(-1)).toBe(`POST /assessments/${A}/start`);
    expect(alerts()).toEqual([]);
  });

  it.each(["migrateiq-aws-inventory.json", "inventory"])("the uploaded file %s that was left waiting still waits for a click", async (name) => {
    state = { status: "PENDING" };
    rows = [row("PENDING", MINUTE, name, false)];
    await open(PAGE);
    await pass(MINUTE);
    expect(log).toEqual([`GET /assessments/${A}`]);
    expect(button("Start")).toBeDefined();
    expect(main()).toContain("If its file did not finish uploading");
  });

  it.each([
    ["role_refused", /could not use the role.*test the connection/, PATH],
    ["external_id_not_required", /does not ask for the external ID.*Delete the role/, PATH],
    ["try_again", /did not finish.*read the account again.*may charge you again/, PATH],
    ["account_too_large", /too large.*Run our script/, "/aws-to-aws"],
    ["account_not_read", /could not be read.*Read it again, or run our script/, PATH],
    ["connection_gone", /connection was removed.*Connect the account again/, PATH],
    ["constructor", /could not be completed\. Read the account again to retry/, PATH],
    [HOSTILE, /could not be completed\. Read the account again to retry/, PATH],
  ])("explains the failure %s and where to go on", async (code, words, to) => {
    rows = [row("FAILED")];
    state = { status: "FAILED", message: "server text", code };
    await open(PAGE);
    const card = view.querySelector(".status-card");
    expect(card?.querySelector("[role=status]")?.textContent).toMatch(words);
    expect(card?.textContent).not.toMatch(/server text|upload the file again/i);
    expect(card?.textContent).not.toContain(code);
    expect(card?.querySelector("a")?.getAttribute("href")).toBe(to);
    expect(button("Delete assessment")).toBeDefined();
    // While the feature is off, that page does not exist.
    await reload(PAGE, OFF);
    expect(view.querySelector(".status-card a")?.getAttribute("href")).toBe("/aws-to-aws");
  });

  it("warns of a second charge when a reading expired", async () => {
    rows = [row("EXPIRED")];
    state = { status: "EXPIRED" };
    await open(PAGE);
    expect(view.querySelector(".status-card")?.textContent).toMatch(/Read the account again.*may charge you again/);
  });

  it("does not send somebody back to a script they never ran", async () => {
    rows = [row("INVALID")];
    state = { status: "INVALID", errors: ["file:unknown_field"], errors_truncated: false };
    await open(PAGE);
    expect(main()).toContain("What we read from this account could not be processed");
    expect(main()).not.toMatch(/script again|upload the new file/i);
  });

  it("an uploaded file that failed is told to be uploaded again, as before", async () => {
    rows = [row("FAILED", MINUTE, "migrateiq-aws-inventory.json", false)];
    state = { status: "FAILED", message: "server text" };
    await open(PAGE);
    expect(view.querySelector(".status-card")?.textContent).toBe("The assessment could not be completed. Upload the file again to retry.");
  });
});
