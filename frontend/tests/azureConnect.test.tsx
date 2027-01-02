/** Connecting Azure: the contract of /connections for it, the page, and the way to a finished assessment. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { UnexpectedResponseError } from "../src/api/assessments";
import { addAzureConnection, addConnection, listConnections, testConnection, type AwsConnection, type AzureConnection } from "../src/api/connections";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { connectCommands, removeCommands } from "../src/connect/azure";
import { AZURE_READER, choose, jsonResponse, READER_ROLE_ARN, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const OFF = { ...testConfig(), accountReaderRoleArn: READER_ROLE_ARN };
const ON = { ...OFF, azureReader: AZURE_READER };
const PATH = "/azure-to-aws/connect";
const id = (n: number) => `0b9f1c1e-4a6e-4f37-9a43-${String(n).padStart(12, "0")}`;
const externalId = (n: number) => `7d1f0c52-93ab-4c1e-8f00-${String(n).padStart(12, "0")}`;
const A = id(7);
const PAGE = `/assessments/${A}`;
const DIRECTORY = "aaaaaaaa-0000-4000-8000-00000000d1d1";
const APPLICATION = "bbbbbbbb-0000-4000-8000-00000000a2a2";
const HOSTILE = "<img src=x onerror=alert(1)>$(id)`id`';id;'";

type Json = Record<string, unknown>;
const azure = (n: number, over: Json = {}): Json => ({
  connection_id: id(n),
  kind: "azure",
  external_id: externalId(n),
  label: `Azure ${n}`,
  status: "UNTESTED",
  created_at: "2026-12-28T09:15:00Z",
  tested_at: null,
  problem: null,
  directory_last4: null,
  application_last4: null,
  subscriptions: null,
  ...over,
});
const IDS = { directory_last4: "d1d1", application_last4: "a2a2" };
const CONNECTED = { ...IDS, status: "CONNECTED", tested_at: "2026-12-28T10:00:00Z", subscriptions: 3 };
const aws = (n: number): Json => ({
  connection_id: id(n),
  external_id: externalId(n),
  label: `Account ${n}`,
  account_last4: "6666",
  status: "UNTESTED",
  created_at: "2026-12-22T09:15:00Z",
  tested_at: null,
  problem: null,
});
const error = (status: number, code: string) =>
  jsonResponse(status, { error: { code, message: "server text", correlation_id: "abcd-1234" } });

function signIn(): void {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 8 * 3600, email: null });
}

let root: Root | null = null;
let view: HTMLElement;
afterEach(() => {
  act(() => root?.unmount());
  if (root !== null) view.remove();
  root = null;
  clearSession();
  vi.useRealTimers();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("the calls", () => {
  const answer = (status: number, body: unknown) => {
    signIn();
    return vi.spyOn(window, "fetch").mockImplementation(() => Promise.resolve(jsonResponse(status, body)));
  };
  const list = () => listConnections<AzureConnection>(ON, "azure", new AbortController().signal);
  const listAws = () => listConnections<AwsConnection>(ON, undefined, new AbortController().signal);

  it("add: the kind and the name, and only an Azure connection back", async () => {
    const fetchMock = answer(201, azure(1));
    expect(await addAzureConnection(ON, "Azure 1")).toEqual({
      connectionId: id(1),
      kind: "azure",
      externalId: externalId(1),
      label: "Azure 1",
      status: "UNTESTED",
      createdAt: "2026-12-28T09:15:00Z",
      testedAt: null,
      problem: null,
      ids: null,
      subscriptions: null,
    });
    expect(fetchMock.mock.calls[0]?.[1]?.body).toBe('{"kind":"azure","label":"Azure 1"}');
    await expect(addConnection(ON, "444455556666", "x")).rejects.toBeInstanceOf(UnexpectedResponseError);
    answer(201, aws(1));
    await expect(addAzureConnection(ON, "x")).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it("read those of one kind from a list of both, and count the others", async () => {
    answer(200, { connections: [azure(2, CONNECTED), aws(1)] });
    expect(await list()).toEqual({
      connections: [expect.objectContaining({ kind: "azure", ids: { directoryLast4: "d1d1", applicationLast4: "a2a2" }, subscriptions: 3 })],
      others: 1,
    });
    const listed = await listAws();
    expect(listed).toEqual({ connections: [expect.objectContaining({ accountLast4: "6666" })], others: 1 });
    expect(listed.connections[0]).not.toHaveProperty("kind");
  });

  it("a bad row of another kind breaks no page, and still counts; one of its own does", async () => {
    const unknown = [{ kind: "gcp" }, { kind: null }, { kind: 7 }];
    answer(200, { connections: [azure(2), { ...aws(1), status: "NEW" }, {}, null, ...unknown] });
    expect(await list()).toEqual({ connections: [expect.objectContaining({ connectionId: id(2) })], others: 6 });
    await expect(listAws()).rejects.toBeInstanceOf(UnexpectedResponseError);
    answer(200, { connections: [azure(2, { status: "NEW" }), aws(1), ...unknown] });
    expect(await listAws()).toEqual({ connections: [expect.objectContaining({ connectionId: id(1) })], others: 4 });
    await expect(list()).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it.each<[string, Json]>([
    ["an external ID that is not random", { external_id: "7d1f0c52-93ab-1c1e-8f00-000000000001" }],
    ["an external ID with more after it", { external_id: `${externalId(1)}';id;'` }],
    ["a whole directory ID", { ...IDS, directory_last4: DIRECTORY }],
    ["letters that are not hexadecimal", { ...IDS, application_last4: "zzzz" }],
    ["one ID without the other", { directory_last4: "d1d1" }],
    ["no word about the IDs", { directory_last4: undefined, application_last4: undefined }],
    ["no word about subscriptions", { subscriptions: undefined }],
    ["subscriptions as a text", { subscriptions: "3" }],
    ["part of a subscription", { subscriptions: 1.5 }],
    ["fewer than none", { subscriptions: -1 }],
    ["a problem of AWS", { problem: "role_refused" }],
    ["a problem from the prototype", { problem: "constructor" }],
    ["an unknown state", { status: "OK" }],
  ])("refuse %s", async (_label, over) => {
    answer(200, { connections: [azure(1, over)] });
    await expect(list()).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it.each(["azure_refused", "no_subscriptions"])("refuse the problem %s for AWS", async (problem) => {
    answer(200, { connections: [{ ...aws(1), problem }] });
    await expect(listAws()).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it("test: with two IDs or with none, and never with anything else", async () => {
    const fetchMock = answer(202, azure(1, { ...IDS, status: "TESTING" }));
    await testConnection(ON, id(1), { directoryId: DIRECTORY, applicationId: APPLICATION });
    await testConnection(ON, id(1));
    expect(fetchMock.mock.calls.map(([, init]) => init?.body)).toEqual([
      `{"directory_id":"${DIRECTORY}","application_id":"${APPLICATION}"}`,
      "{}",
    ]);
    for (const bad of ["", "common", "../x", `${DIRECTORY}/x`, DIRECTORY.toUpperCase()]) {
      await expect(testConnection(ON, id(1), { directoryId: bad, applicationId: APPLICATION })).rejects.toThrow("invalid ids");
      await expect(testConnection(ON, id(1), { directoryId: DIRECTORY, applicationId: bad })).rejects.toThrow("invalid ids");
    }
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

describe("the page", () => {
  let stored: Json[];
  let rows: Json[];
  /** What the service says of the assessment, and whether it has a Region. */
  let state: Json;
  let hasRegion: boolean;
  let refuse: Response | null;
  let log: string[];

  beforeEach(() => {
    stored = [];
    rows = [];
    state = { status: "READING" };
    hasRegion = false;
    refuse = null;
    log = [];
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"], now: Date.parse("2026-12-28T10:00:00Z") });
    vi.spyOn(window, "fetch").mockImplementation((input, init) => {
      const path = String(input).slice(ON.apiBaseUrl.length);
      const method = init?.method ?? "";
      if (path === "/assessments") {
        return Promise.resolve(jsonResponse(200, { window_days: 7, truncated: false, assessments: rows }));
      }
      log.push([method, path, init?.body].filter(Boolean).join(" "));
      if (method !== "GET" && refuse !== null) {
        const response = refuse;
        refuse = null;
        return Promise.resolve(response);
      }
      const body = (typeof init?.body === "string" ? JSON.parse(init.body) : {}) as Json;
      const [, what, one, action] = path.split("/");
      if (what === "connections") {
        if (method === "GET") return Promise.resolve(jsonResponse(200, { connections: stored }));
        if (method === "DELETE") {
          stored = stored.filter(({ connection_id }) => connection_id !== one);
          return Promise.resolve(jsonResponse(200, { connection_id: one, deleted: true }));
        }
        if (action === "test") {
          const given = body.directory_id === undefined ? {} : IDS;
          stored = stored.map((c) => (c.connection_id === one ? { ...c, ...given, status: "TESTING", problem: null } : c));
          return Promise.resolve(jsonResponse(202, stored.find((c) => c.connection_id === one)));
        }
        if (action === "assessments") return Promise.resolve(jsonResponse(202, { assessment_id: A, status: "READING" }));
        stored = [azure(9, { label: body.label }), ...stored];
        return Promise.resolve(jsonResponse(201, stored[0]));
      }
      if (action === "start") {
        hasRegion ||= body.target_region !== undefined;
        if (!hasRegion) return Promise.resolve(error(400, "target_region_missing"));
      }
      return Promise.resolve(jsonResponse(200, state));
    });
  });

  const immediate = setImmediate;
  async function pass(ms = 0): Promise<void> {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      for (let i = 0; i < 8; i += 1) await new Promise((done) => immediate(done));
      await vi.advanceTimersByTimeAsync(0);
    });
  }
  async function open(path = PATH, config: typeof ON | typeof OFF = ON): Promise<void> {
    if (root !== null) {
      act(() => root?.unmount());
      view.remove();
    }
    signIn();
    window.history.replaceState(null, "", path);
    view = document.createElement("div");
    document.body.append(view);
    root = createRoot(view);
    act(() => root?.render(<App config={config} signInError={null} />));
    await pass();
  }
  const button = (name: string) => {
    const found = [...view.querySelectorAll<HTMLButtonElement>("main button")].find((b) => b.textContent === name);
    if (found === undefined) throw new Error(`no button ${name}`);
    return found;
  };
  const press = async (name: string) => {
    act(() => button(name).click());
    await pass();
  };
  const type = (field: string, value: string) => {
    const input = view.querySelector(`#${field}`);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    act(() => void input?.dispatchEvent(new Event("input", { bubbles: true })));
  };
  const main = () => view.querySelector("main")?.textContent ?? "";
  const alerts = () => [...view.querySelectorAll("main [role=alert]")].map((one) => one.textContent);
  const blocks = () => [...view.querySelectorAll("main .command pre")].map((one) => one.textContent);
  const finish = (over: Json) => {
    stored = stored.map((one) => (one.status === "TESTING" ? { ...one, tested_at: "2026-12-28T10:00:05Z", ...over } : one));
  };
  const link = () => view.querySelector(`main a[href="${PATH}"]`);

  it("does not exist while it is off: no link, no page, no request", async () => {
    await open("/azure-to-aws", OFF);
    expect(link()).toBeNull();
    expect(main()).not.toContain("Connect Azure");
    await open(PATH, OFF);
    expect(view.querySelector("h1")?.textContent).toBe("On-Prem to AWS");
    expect(log).toEqual([]);
  });

  it("is offered beside the upload, and belongs to Azure to AWS in the menu", async () => {
    await open("/azure-to-aws");
    expect(button("Upload and assess")).toBeDefined();
    act(() => (link() as HTMLElement).click());
    await pass();
    expect(view.querySelector("h1")?.textContent).toBe("Connect Azure");
    expect(view.querySelector("nav[aria-label=Main] [aria-current]")?.textContent).toBe("Azure to AWS");
    expect(view.querySelector("#account-id")).toBeNull();
  });

  it("each list shows its own kind, and both say what is left of the limit", async () => {
    stored = [azure(3), aws(2), aws(1)];
    await open();
    expect([...view.querySelectorAll(".connection h3")].map((one) => one.textContent)).toEqual(["Azure 3"]);
    expect(main()).toContain("1 connection. With those for AWS, you use 3 of 10.");
    await open("/aws-to-aws/connect");
    expect([...view.querySelectorAll(".connection h3")].map((one) => one.textContent)).toEqual(["Account 2", "Account 1"]);
    expect(main()).toContain("2 connections. With those for Azure, you use 3 of 10.");
  });

  it("goes from the name to a running assessment", async () => {
    await open();
    await press("Add connection");
    expect(alerts()).toEqual(["Enter a name of 1 to 64 characters."]);
    type("account-label", ` ${HOSTILE} `);
    await press("Add connection");
    expect(log.at(-1)).toBe(`POST /connections ${JSON.stringify({ kind: "azure", label: HOSTILE })}`);
    expect(document.activeElement?.textContent).toBe(`Set up ${HOSTILE}`);
    expect(view.querySelector("main img")).toBeNull();
    // The name never gets into the commands.
    expect(blocks()).toEqual([connectCommands(AZURE_READER, externalId(9)), removeCommands(AZURE_READER, externalId(9))]);
    expect(main()).toContain("up to 10 minutes");
    expect(() => button(`Test connection ${HOSTILE}`)).toThrow();

    await press("Test connection");
    expect(alerts()).toEqual([expect.stringContaining("Enter the directory ID")]);
    expect(document.activeElement?.id).toBe("directory-id");
    type("directory-id", ` ${DIRECTORY.toUpperCase()} `);
    type("application-id", "common");
    await press("Test connection");
    expect(alerts()).toEqual([expect.stringContaining("Enter the application ID")]);
    expect(document.activeElement?.id).toBe("application-id");
    type("application-id", APPLICATION);
    await press("Test connection");
    expect(log.at(-1)).toBe(`POST /connections/${id(9)}/test {"directory_id":"${DIRECTORY}","application_id":"${APPLICATION}"}`);
    expect(document.activeElement?.id).toBe(`connection-${id(9)}`);
    expect(main()).toContain("Directory ending d1d1, application ending a2a2.");
    finish({ status: "CONNECTED", subscriptions: 3 });
    await pass(3_000);
    expect(main()).toContain("MigrateIQ can see 3 subscriptions. Compare this number");
    expect(view.querySelector("#directory-id")).toBeNull();

    await press(`Read my subscriptions ${HOSTILE}`);
    expect(document.activeElement?.textContent).toBe("Cancel");
    log = [];
    await press("Yes, read it");
    expect(alerts()).toEqual(["Choose the AWS Region to move to."]);
    expect(document.activeElement?.id).toBe("read-region");
    expect(log).toEqual([]);
    choose(view.querySelector("#read-region") as HTMLSelectElement, "eu-west-1");
    await press("Yes, read it");
    expect(log).toEqual([`POST /connections/${id(9)}/assessments {}`, `POST /assessments/${A}/start {"target_region":"eu-west-1"}`]);
    expect(window.location.pathname).toBe(PAGE);
    expect(main()).toContain("Reading your Azure subscriptions. This can take up to 15 minutes.");
    expect(main()).not.toContain("AWS account");
    state = { status: "QUEUED" };
    await pass(10_000);
    expect(main()).toContain("Assessing the inventory");
    expect(view.querySelector(".back-link")?.textContent).toBe("Back to Azure to AWS history");
  });

  it("copies the exact commands", async () => {
    stored = [azure(1)];
    await open();
    await press("Setup steps for Azure 1");
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      await press("Copy the commands");
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
    expect(writeText.mock.calls).toEqual([[connectCommands(AZURE_READER, externalId(1))]]);
  });

  it.each([
    ["azure_refused", "REFUSED", /did not let MigrateIQ in.*up to 10 minutes.*check both IDs.*was deleted, add a new connection/],
    ["no_subscriptions", "REFUSED", /sees no subscription.*up to 10 minutes.*choose your subscriptions/],
    ["account_too_large", "REFUSED", /more than 100 subscriptions.*some of them.*test again/],
    ["try_again", "UNTESTED", /Azure did not answer clearly.*in a minute.*check both IDs/],
  ])("explains %s, and tests again with the stored IDs", async (problem, status, words) => {
    stored = [azure(1, { ...IDS, status, problem, tested_at: "2026-12-28T10:00:00Z" })];
    await open();
    expect(main()).toMatch(words);
    expect(main()).not.toContain(problem);
    expect(main()).not.toContain("Read my subscriptions");
    await press("Test connection Azure 1");
    expect(log.at(-1)).toBe(`POST /connections/${id(1)}/test {}`);
  });

  it.each([
    [400, "azure_not_available", /cannot be connected at the moment.*script/],
    [400, "label", /Use only ordinary letters/],
    [409, "too_many_connections", /already have 10 connections, AWS and Azure together/],
  ])("says why a connection was not added: %i %s", async (status, code, words) => {
    await open();
    type("account-label", "Production");
    refuse = error(status, code);
    await press("Add connection");
    expect(alerts()).toEqual([expect.stringMatching(words)]);
    expect(main()).toContain("abcd-1234");
    expect(main()).not.toMatch(/server text|account ID/);
  });

  it.each([
    [400, "ids_missing", /Enter the directory ID and the application ID/],
    [400, "invalid_ids", /IDs were not accepted/],
    [409, "ids_fixed", /cannot be changed.*deleted and made again, add a new connection/],
    [409, "test_in_progress", /changed at the same moment/],
    [429, "limit_reached", /limit of 10 tests an hour/],
    [404, "not_found", /connection was not found/],
  ])("says why a test did not start: %i %s", async (status, code, words) => {
    stored = [azure(1, IDS)];
    await open();
    refuse = error(status, code);
    await press("Test connection Azure 1");
    expect(alerts()).toEqual([expect.stringMatching(words)]);
    expect(main()).not.toContain("server text");
  });

  it.each([
    [409, "reading_in_progress", /being read already.*Azure to AWS history/],
    [429, "limit_reached", /limit of 5 readings a day/],
    [500, "internal", /could not confirm.*Azure to AWS history/],
  ])("says why a reading did not start: %i %s", async (status, code, words) => {
    stored = [azure(1, CONNECTED)];
    await open();
    await press("Read my subscriptions Azure 1");
    choose(view.querySelector("#read-region") as HTMLSelectElement, "eu-west-1");
    refuse = error(status, code);
    await press("Yes, read it");
    expect(alerts()).toEqual([expect.stringMatching(words)]);
    expect(main()).not.toMatch(/AWS charges|AWS to AWS/);
  });

  it("disconnects, then gives the commands for removal", async () => {
    stored = [azure(1, CONNECTED)];
    await open();
    await press("Disconnect Azure 1");
    await press("Yes, disconnect");
    expect(log.at(-1)).toBe(`DELETE /connections/${id(1)}`);
    expect(document.activeElement?.textContent).toContain("still in your Azure");
    expect(blocks()).toEqual([removeCommands(AZURE_READER, externalId(1))]);
  });

  const row = (status: string): Json => ({
    assessment_id: A,
    file_name: "Azure 1",
    created_at: "2026-12-28T09:59:00Z",
    status,
    servers_total: null,
    kind: "azure_estate",
    connected: true,
  });

  it("after a reload without a Region: asks for it, also when the history is opened, and goes on", async () => {
    rows = [row("READING")];
    await open("/azure-to-aws/history");
    await pass(3_000);
    expect(log).toEqual([`POST /assessments/${A}/start {}`]);
    expect(view.textContent).toContain("Assessment needs an AWS Region to move to");
    // Refresh does not ask the service again: only the user can go on.
    await press("Refresh");
    await pass(10_000);
    expect(log).toHaveLength(1);
    act(() => view.querySelector<HTMLElement>(".history-table a")?.click());
    await pass();
    expect(main()).toContain("Choose the AWS Region to move to, then this assessment goes on.");
    expect(main()).not.toMatch(/upload|your file/i);
    choose(view.querySelector("#resume-region") as HTMLSelectElement, "eu-west-1");
    await press("Start");
    expect(log.at(-1)).toBe(`POST /assessments/${A}/start {"target_region":"eu-west-1"}`);
    expect(main()).toContain("Reading your Azure subscriptions.");
  });

  it("after a reload with a Region: goes on by itself", async () => {
    hasRegion = true;
    rows = [row("READING")];
    await open("/azure-to-aws/history");
    expect(view.querySelector(".history-table tbody")?.textContent).toMatch(/Azure 1.*Reading your subscriptions/);
    await pass(3_000);
    state = { status: "QUEUED" };
    await pass(20_000);
    expect(view.querySelector(".history-table tbody")?.textContent).toContain("In progress");
  });

  it.each([
    ["azure_refused", /did not let MigrateIQ in.*test the connection.*add a new connection/],
    ["no_subscriptions", /saw no subscription.*Run the setup commands again/],
    ["try_again", /did not finish.*in an hour/],
    ["account_too_large", /too large.*Connect fewer/],
    ["account_not_read", /could not be read.*script in Azure/],
    ["connection_gone", /connection was removed.*Connect Azure again/],
    [HOSTILE, /could not be completed\. Read the subscriptions again to retry/],
  ])("explains the failed reading %s", async (code, words) => {
    rows = [row("FAILED")];
    state = { status: "FAILED", code };
    await open(PAGE);
    const card = view.querySelector(".status-card");
    expect(card?.textContent).toMatch(words);
    expect(card?.textContent).not.toMatch(/AWS account|AWS may charge/);
    expect(card?.querySelector("a")?.getAttribute("href")).toBe(PATH);
    await open(PAGE, OFF);
    expect(view.querySelector(".status-card a")?.getAttribute("href")).toBe("/azure-to-aws");
  });
});
