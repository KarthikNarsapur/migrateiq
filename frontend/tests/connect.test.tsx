/** Connecting an AWS account: the role that the customer makes, the contract of /connections and the page. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { UnexpectedResponseError } from "../src/api/assessments";
import { addConnection, deleteConnection, listConnections, readAccount, testConnection, type AwsConnection } from "../src/api/connections";
import { clearSession, setSession } from "../src/auth/tokenStore";
import READ_ACTIONS from "../src/connect/readActions.json";
import { DEPLOY_COMMAND, permissionsPolicy, roleTemplate, trustPolicy } from "../src/connect/role";
import { BAD_ROLE_ARNS, jsonResponse, READER_ROLE_ARN, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const OFF = testConfig();
const ON = { ...OFF, accountReaderRoleArn: READER_ROLE_ARN };
const PATH = "/aws-to-aws/connect";
const API = `${ON.apiBaseUrl}/connections`;
const ACCOUNT = "444455556666";
const id = (n: number) => `0b9f1c1e-4a6e-4f37-9a43-${String(n).padStart(12, "0")}`;
const externalId = (n: number) => `7d1f0c52-93ab-4c1e-8f00-${String(n).padStart(12, "0")}`;
const HOSTILE = "<img src=x onerror=alert(1)>";

const connection = (n: number, over: Record<string, unknown> = {}): Record<string, unknown> => ({
  connection_id: id(n),
  external_id: externalId(n),
  label: `Account ${n}`,
  account_last4: "6666",
  status: "UNTESTED",
  created_at: "2026-12-22T09:15:00Z",
  tested_at: null,
  problem: null,
  ...over,
});

const TRUST = {
  Version: "2012-10-17",
  Statement: [
    {
      Effect: "Allow",
      Principal: { AWS: READER_ROLE_ARN },
      Action: "sts:AssumeRole",
      Condition: { StringEquals: { "sts:ExternalId": externalId(1) } },
    },
  ],
};
const PERMISSIONS = {
  Version: "2012-10-17",
  Statement: [
    { Effect: "Allow", Action: READ_ACTIONS, Resource: "*" },
    { Effect: "Deny", NotAction: READ_ACTIONS, Resource: "*" },
  ],
};

describe("the role", () => {
  it("allows 13 read calls, sorted and without a wildcard", () => {
    expect(READ_ACTIONS).toHaveLength(18);
    expect(READ_ACTIONS).toEqual([...new Set(READ_ACTIONS)].sort());
    for (const action of READ_ACTIONS) expect(action).toMatch(/^[a-z0-9]+:(Describe|Get|List)[A-Za-z]+$/);
  });

  it("trusts one role with one external ID, and denies every other call", () => {
    expect(JSON.parse(trustPolicy(READER_ROLE_ARN, externalId(1)))).toEqual(TRUST);
    expect(JSON.parse(permissionsPolicy())).toEqual(PERMISSIONS);
  });

  it("is all that the template makes", () => {
    const text = roleTemplate(READER_ROLE_ARN, externalId(1));
    const template = JSON.parse(text) as { Description: string };
    expect(template).toEqual({
      AWSTemplateFormatVersion: "2010-09-09",
      Description: expect.stringMatching(/MigrateIQ.*only.*downloaded it yourself from your own MigrateIQ account/i),
      Resources: {
        MigrateIQReadOnlyRole: {
          Type: "AWS::IAM::Role",
          Properties: {
            RoleName: "MigrateIQReadOnly",
            Description: expect.stringContaining("MigrateIQ"),
            MaxSessionDuration: 3600,
            AssumeRolePolicyDocument: TRUST,
            Policies: [{ PolicyName: "MigrateIQReadOnly", PolicyDocument: PERMISSIONS }],
          },
        },
      },
    });
    // The limits of CloudFormation, and plain ASCII, which IAM descriptions take.
    expect(template.Description.length).toBeLessThanOrEqual(1024);
    expect(text).toMatch(/^[\n\x20-\x7e]+$/);
  });

  it.each(BAD_ROLE_ARNS)("is not made for the role ARN %j", (arn) => {
    expect(() => trustPolicy(arn, externalId(1))).toThrow();
    expect(() => roleTemplate(arn, externalId(1))).toThrow();
  });

  it.each([
    "",
    "*",
    "x",
    `${externalId(1)}\n`,
    ` ${externalId(1)}`,
    externalId(1).toUpperCase(),
    `${externalId(1)}","*`,
    "7d1f0c52-93ab-1c1e-8f00-000000000001", // version 1: not random
    "7d1f0c52-93ab-4c1e-0f00-000000000001",
  ])("is not made for the external ID %j", (bad) => {
    expect(() => trustPolicy(READER_ROLE_ARN, bad)).toThrow();
    expect(() => roleTemplate(READER_ROLE_ARN, bad)).toThrow();
  });
});

function signIn(): void {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
}

let root: Root | null = null;
let container: HTMLElement | null = null;
afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  clearSession();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("the calls", () => {
  const answer = (status: number, body: unknown) => {
    signIn();
    return vi.spyOn(window, "fetch").mockImplementation(() => Promise.resolve(jsonResponse(status, body)));
  };
  const list = () => listConnections<AwsConnection>(ON, undefined, new AbortController().signal);

  it("send the ID token and exactly the contract's body", async () => {
    const fetchMock = answer(201, connection(1));
    const added = await addConnection(ON, ACCOUNT, "Account 1");
    expect(added).toEqual({
      connectionId: id(1),
      externalId: externalId(1),
      label: "Account 1",
      accountLast4: "6666",
      status: "UNTESTED",
      createdAt: "2026-12-22T09:15:00Z",
      testedAt: null,
      problem: null,
    });
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect([url, init?.method, init?.body]).toEqual([API, "POST", `{"account_id":"${ACCOUNT}","label":"Account 1"}`]);
    expect((init?.headers as Record<string, string>).Authorization).toBe("a.b.c");
  });

  it("read the list in its order", async () => {
    answer(200, { connections: [connection(2, { status: "CONNECTED", tested_at: "2026-12-23T09:15:00Z" }), connection(1)] });
    expect((await list()).connections.map((one) => [one.connectionId, one.status])).toEqual([[id(2), "CONNECTED"], [id(1), "UNTESTED"]]);
  });

  it.each<[string, Record<string, unknown>]>([
    ["an ID that is not a UUID", { connection_id: "../x" }],
    ["an external ID that is not random", { external_id: "7d1f0c52-93ab-1c1e-8f00-000000000001" }],
    ["an external ID with more after it", { external_id: `${externalId(1)}"` }],
    ["no external ID", { external_id: undefined }],
    ["no label", { label: "" }],
    ["a whole account ID", { account_last4: ACCOUNT }],
    ["digits as a number", { account_last4: 6666 }],
    ["an unknown state", { status: "OK" }],
    ["a state from the prototype", { status: "constructor" }],
    ["a date that does not exist", { created_at: "2026-02-30T09:15:00Z" }],
    ["no test date", { tested_at: undefined }],
    ["a test date without time", { tested_at: "2026-12-23" }],
    ["no word about a problem", { problem: undefined }],
    ["an unknown problem", { problem: "no_role" }],
    ["a problem from the prototype", { problem: "constructor" }],
    ["a problem in a list", { problem: ["role_refused"] }],
  ])("refuse %s", async (_label, over) => {
    answer(200, { connections: [connection(1, over)] });
    await expect(list()).rejects.toBeInstanceOf(UnexpectedResponseError);
    vi.restoreAllMocks();
    answer(201, connection(1, over));
    await expect(addConnection(ON, ACCOUNT, "x")).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it.each([[null], [[]], [{}], [{ connections: {} }], [{ connections: [null] }], [{ connections: Array.from({ length: 101 }, (_, n) => connection(n)) }]])(
    "refuse a list that is %j",
    async (body) => {
      answer(200, body);
      await expect(list()).rejects.toBeInstanceOf(UnexpectedResponseError);
    },
  );

  it("show a list that went over the limit, so that one can be disconnected", async () => {
    answer(200, { connections: Array.from({ length: 100 }, (_, n) => connection(n)) });
    expect((await list()).connections).toHaveLength(100);
  });

  it("refuse the answer for another account", async () => {
    answer(201, connection(1, { account_last4: "0000" }));
    await expect(addConnection(ON, ACCOUNT, "x")).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it("test one connection: an empty body, and only its own answer", async () => {
    const fetchMock = answer(202, connection(1, { status: "TESTING" }));
    await expect(testConnection(ON, id(1))).resolves.toMatchObject({ connectionId: id(1), status: "TESTING", problem: null });
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect([url, init?.method, init?.body]).toEqual([`${API}/${id(1)}/test`, "POST", "{}"]);
    await expect(testConnection(ON, id(2))).rejects.toBeInstanceOf(UnexpectedResponseError);
    await expect(testConnection(ON, "../x")).rejects.toThrow("invalid connection id");
  });

  it("read one account: an empty body, and the ID of the assessment", async () => {
    const fetchMock = answer(202, { assessment_id: id(7), status: "READING" });
    await expect(readAccount(ON, id(1))).resolves.toBe(id(7));
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect([url, init?.method, init?.body]).toEqual([`${API}/${id(1)}/assessments`, "POST", "{}"]);
    await expect(readAccount(ON, "../x")).rejects.toThrow("invalid connection id");
    for (const bad of [null, {}, { assessment_id: "../x", status: "READING" }, { assessment_id: id(7), status: "QUEUED" }]) {
      answer(202, bad);
      await expect(readAccount(ON, id(1))).rejects.toBeInstanceOf(UnexpectedResponseError);
    }
  });

  it("delete one connection, and only believe the exact answer", async () => {
    const fetchMock = answer(200, { connection_id: id(1), deleted: true });
    await deleteConnection(ON, id(1));
    expect([fetchMock.mock.calls[0]?.[0], fetchMock.mock.calls[0]?.[1]?.method]).toEqual([`${API}/${id(1)}`, "DELETE"]);
    await expect(deleteConnection(ON, id(2))).rejects.toBeInstanceOf(UnexpectedResponseError);
    fetchMock.mockClear();
    await expect(deleteConnection(ON, "../x")).rejects.toThrow("invalid connection id");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("the page", () => {
  let stored: Array<Record<string, unknown>>;
  /** Method, path below /connections, body. */
  let sent: Array<[string, string, unknown]>;
  let refuse: Response | null;

  beforeEach(() => {
    stored = [];
    sent = [];
    refuse = null;
    vi.spyOn(window, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (!url.startsWith(API)) {
        return Promise.resolve(jsonResponse(200, { window_days: 7, truncated: false, assessments: [] }));
      }
      const method = init?.method ?? "";
      const path = url.slice(API.length);
      sent.push([method, path, typeof init?.body === "string" ? JSON.parse(init.body) : undefined]);
      if (refuse !== null) {
        const response = refuse;
        refuse = null;
        return Promise.resolve(response);
      }
      if (method === "GET") return Promise.resolve(jsonResponse(200, { connections: stored }));
      if (method === "DELETE") {
        stored = stored.filter((one) => one.connection_id !== path.slice(1));
        return Promise.resolve(jsonResponse(200, { connection_id: path.slice(1), deleted: true }));
      }
      const added = connection(9, { label: (JSON.parse(String(init?.body)) as { label: string }).label });
      stored = [added, ...stored];
      return Promise.resolve(jsonResponse(201, added));
    });
  });

  const settle = () => act(() => new Promise((done) => setTimeout(done, 20)));
  async function open(path = PATH, config: typeof OFF = ON): Promise<HTMLElement> {
    signIn();
    window.history.replaceState(null, "", path);
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    act(() => root?.render(<App config={config} signInError={null} />));
    await settle();
    return container;
  }
  const button = (view: HTMLElement, name: string) => {
    const found = [...view.querySelectorAll<HTMLButtonElement>("main button")].find((b) => b.textContent === name);
    if (found === undefined) throw new Error(`no button ${name}`);
    return found;
  };
  const press = async (view: HTMLElement, name: string) => {
    act(() => button(view, name).click());
    await settle();
  };
  const type = (view: HTMLElement, field: string, value: string) => {
    const input = view.querySelector(`#${field}`);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    act(() => void input?.dispatchEvent(new Event("input", { bubbles: true })));
  };
  const alerts = (view: HTMLElement) => [...view.querySelectorAll("main [role=alert]")].map((one) => one.textContent);
  const actions = (view: HTMLElement) =>
    [...view.querySelectorAll("main button")].map((b) => b.textContent ?? "").filter((name) => /^(test|read)/i.test(name));
  const link = (view: HTMLElement) => view.querySelector(`main a[href="${PATH}"]`);
  const downloaded = (view: HTMLElement) =>
    decodeURIComponent(view.querySelector("main a[download]")?.getAttribute("href")?.replace(/^data:application\/json,/, "") ?? "");

  it("does not exist while the feature is off", async () => {
    const view = await open("/aws-to-aws", OFF);
    expect(link(view)).toBeNull();
    act(() => root?.unmount());
    container?.remove();
    const other = await open(PATH, OFF);
    expect(other.querySelector("h1")?.textContent).toBe("On-Prem to AWS");
    expect(other.textContent).not.toContain("Connect an AWS account");
    expect(sent).toEqual([]);
  });

  it("is linked from the AWS to AWS page, and belongs to it in the menu", async () => {
    const view = await open("/aws-to-aws");
    expect(sent).toEqual([]);
    act(() => (link(view) as HTMLElement).click());
    await settle();
    expect(window.location.pathname).toBe(PATH);
    expect(view.querySelector("h1")?.textContent).toBe("Connect an AWS account");
    expect(view.querySelector("nav[aria-label=Main] [aria-current]")?.textContent).toBe("AWS to AWS");
    expect(sent).toEqual([["GET", "", undefined]]);
    expect(view.textContent).toContain("You have no connections yet.");
  });

  it("asks for a correct account ID and name before it sends anything", async () => {
    const view = await open();
    await press(view, "Add account");
    expect(alerts(view)).toEqual(["Enter the 12 digits of the AWS account ID."]);
    expect(document.activeElement?.id).toBe("account-id");
    for (const bad of ["44445555666", "4444555566667", "44445555666a", "٤٤٤٤٥٥٥٥٦٦٦٦"]) {
      type(view, "account-id", bad);
      await press(view, "Add account");
      expect(alerts(view), bad).toHaveLength(1);
    }
    type(view, "account-id", ACCOUNT);
    for (const bad of ["", "   ", "x".repeat(65)]) {
      type(view, "account-label", bad);
      await press(view, "Add account");
      expect(alerts(view), bad).toEqual(["Enter a name of 1 to 64 characters."]);
      expect(document.activeElement?.id).toBe("account-label");
    }
    expect(sent.map(([method]) => method)).toEqual(["GET"]);
  });

  it("adds an account and goes on to its steps, with the values of this connection", async () => {
    const view = await open();
    type(view, "account-id", "4444-5555-6666"); // as the AWS console shows it
    type(view, "account-label", " Production ");
    await press(view, "Add account");
    expect(sent.at(-1)).toEqual(["POST", "", { account_id: ACCOUNT, label: "Production" }]);
    expect(document.activeElement?.textContent).toBe("Create the role for Production");
    expect((view.querySelector("#account-id") as HTMLInputElement).value).toBe("");

    expect(downloaded(view)).toBe(roleTemplate(READER_ROLE_ARN, externalId(9)));
    const texts = [...view.querySelectorAll("main .command code")].map((code) => code.textContent);
    expect(texts).toContain(DEPLOY_COMMAND);
    expect(texts).toContain(trustPolicy(READER_ROLE_ARN, externalId(9)));
    expect(texts).toContain(permissionsPolicy());
    expect(DEPLOY_COMMAND).toContain(`--template-file ${view.querySelector("main a[download]")?.getAttribute("download")} `);
    expect(DEPLOY_COMMAND).toMatch(/^aws cloudformation deploy .*--capabilities CAPABILITY_NAMED_IAM$/);
    const page = view.querySelector("main")?.textContent ?? "";
    for (const said of [
      "IAM user and role access to Billing information",
      "One connection for each AWS account",
      "Only use a template that you downloaded yourself from your own MigrateIQ account",
    ]) {
      expect(page).toContain(said);
    }
    expect(page).not.toContain(ACCOUNT);
  });

  it("copies the exact policy text", async () => {
    stored = [connection(1)];
    const view = await open();
    await press(view, "Setup steps for Account 1");
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      await press(view, "Copy the trust policy");
      await press(view, "Copy the permissions policy");
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
    expect(writeText.mock.calls).toEqual([[trustPolicy(READER_ROLE_ARN, externalId(1))], [permissionsPolicy()]]);
  });

  it("lists the connections as text, with their state and date", async () => {
    stored = [
      connection(3, { label: HOSTILE, status: "REFUSED", problem: "role_refused", tested_at: "2026-12-21T09:15:00Z" }),
      connection(2, { status: "CONNECTED", tested_at: "2026-12-23T09:15:00Z" }),
      connection(1),
    ];
    const view = await open();
    const rows = [...view.querySelectorAll(".connection")].map((row) => row.textContent ?? "");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toContain(HOSTILE);
    expect(view.querySelector("main img")).toBeNull();
    for (const row of rows) expect(row).toContain("Account ending 6666");
    expect(rows.map((row) => /Access refused|Connected|Not tested yet/.exec(row)?.[0])).toEqual([
      "Access refused",
      "Connected",
      "Not tested yet",
    ]);
    expect(rows[0]).toContain("22 Dec 2026");
    expect(rows[1]).toContain("Last test: 23 Dec 2026");
    // Every one can be tested, and only a connected one can be read.
    expect(actions(view)).toEqual([`Test connection ${HOSTILE}`, "Read my account Account 2", "Test connection Account 2", "Test connection Account 1"]);
  });

  it("disconnects only after a confirmation, then says how to delete the role", async () => {
    stored = [connection(2), connection(1)];
    const view = await open();
    await press(view, "Setup steps for Account 1");
    await press(view, "Disconnect Account 1");
    expect(document.activeElement?.textContent).toBe("Cancel");
    await press(view, "Cancel");
    expect(document.activeElement).toBe(button(view, "Disconnect Account 1"));
    expect(sent.map(([method]) => method)).toEqual(["GET"]);

    await press(view, "Disconnect Account 1");
    await press(view, "Yes, disconnect");
    expect(sent.at(-1)).toEqual(["DELETE", `/${id(1)}`, undefined]);
    expect(view.querySelectorAll(".connection")).toHaveLength(1);
    expect(view.textContent).not.toContain("Create the role for");
    const next = document.activeElement?.textContent ?? "";
    expect(next).toContain("The role is still in your AWS account");
    expect(next).toContain("CloudFormation");
    expect(next).toContain("IAM");
  });

  it("says why an account was not added, and loads the list again", async () => {
    const view = await open();
    type(view, "account-id", ACCOUNT);
    type(view, "account-label", "Production");
    stored = [connection(1)];
    refuse = jsonResponse(409, { error: { code: "x", message: "server text", correlation_id: "abcd-1234" } });
    await press(view, "Add account");
    expect(alerts(view)).toEqual([expect.stringMatching(/already in your list.*10 connections.*abcd-1234/)]);
    expect(view.textContent).not.toContain("server text");
    expect(view.querySelectorAll(".connection")).toHaveLength(1);
    expect((view.querySelector("#account-id") as HTMLInputElement).value).toBe(ACCOUNT);
  });

  it("keeps the connection when it could not be deleted", async () => {
    stored = [connection(1)];
    const view = await open();
    await press(view, "Disconnect Account 1");
    refuse = jsonResponse(500, {});
    await press(view, "Yes, disconnect");
    expect(alerts(view)).toHaveLength(1);
    expect(view.querySelectorAll(".connection")).toHaveLength(1);
    expect(view.textContent).not.toContain("The role is still in your AWS account");
  });

  it("never shows a failed list as an empty one, and tries again", async () => {
    refuse = jsonResponse(200, { connections: [connection(1, { status: "NEW" })] });
    const view = await open();
    expect(alerts(view)).toEqual([expect.stringContaining("unexpected answer")]);
    expect(view.textContent).not.toContain("You have no connections yet.");
    expect(button(view, "Add account").disabled).toBe(true);
    await press(view, "Try again");
    expect(alerts(view)).toEqual([]);
    expect(view.textContent).toContain("You have no connections yet.");
  });
});
