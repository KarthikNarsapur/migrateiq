/** AWS to AWS: the contract of docs/aws-assessment-api.md, the start page, the upload and the results. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { parseState, UnexpectedResponseError } from "../src/api/assessments";
import { parseAwsAccount } from "../src/api/awsAccount";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { AwsResultsView } from "../src/components/AwsResultsView";
import READ_ACTIONS from "../src/connect/readActions.json";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const config = testConfig();
const API = `${config.apiBaseUrl}/assessments`;
const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const NO_REPORT = "This assessment has no report. Upload the file again to get one.";
const HOSTILE = "<img src=x onerror=alert(1)>";
const SCRIPT = readFileSync(resolve(import.meta.dirname, "../../collector/migrateiq_collect.py"), "utf8");

type Json = Record<string, unknown>;

const NO_COST = { month: null, currency: null, total: null, net_total: null, credits: null, by_service: [], by_region: [] };
const COST = {
  status: "available",
  month: "2026-11",
  currency: "USD",
  total: "1234.50",
  net_total: "1200.00",
  credits: "-14.74",
  by_service: [{ name: "Amazon Elastic Compute Cloud - Compute", amount: "930.10" }],
  by_region: [{ name: "ap-south-1", amount: "1208.00" }, { name: "NoRegion", amount: "26.50" }],
};
const server = (n: number, over: Json = {}): Json => ({
  id: `i-${String(n).padStart(17, "0")}`,
  name: `web-${n}`,
  region: "ap-south-1",
  type: "t2.medium",
  state: "running",
  platform: "Linux/UNIX",
  cpu_average: 3.1,
  cpu_p95: 12,
  ...over,
});
const counts = (servers: unknown) => ({ servers, disks: 2, databases: 0, buckets: 3, commitments: 4 });
function aws(over: Json = {}): Json {
  return {
    label: "Production",
    collected_at: "2026-12-22T10:00:00Z",
    complete: true,
    unread: [],
    counts: counts(1),
    cost: COST,
    servers: [server(1)],
    servers_shown: 1,
    ...over,
  };
}
const completed = (value: unknown): Json => ({ status: "COMPLETED", assessment_id: ID, kind: "aws_account", aws: value });

let root: Root | null = null;
let container: HTMLElement | null = null;

function mount(element: React.ReactElement): HTMLElement {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(element));
  return container;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

describe("the completed body", () => {
  it("is accepted as the contract gives it", () => {
    expect(parseState(completed(aws()))).toMatchObject({
      status: "COMPLETED",
      result: { kind: "aws_account", label: "Production", cost: { total: "1234.50", credits: "-14.74" } },
    });
  });

  it("is accepted without what is not known", () => {
    const cost = { ...COST, total: null, net_total: null, credits: null };
    const quiet = server(1, { name: null, cpu_average: null, cpu_p95: null });
    expect(parseAwsAccount(aws({ cost, servers: [quiet] }))).toMatchObject({
      cost: { total: null, netTotal: null, credits: null },
      servers: [{ name: null, cpuAverage: null, cpuP95: null }],
    });
    for (const status of ["not_enabled", "denied", "no_data", "error"]) {
      expect(parseAwsAccount(aws({ cost: { status, ...NO_COST } }))?.cost).toEqual({ status });
    }
  });

  const without = (key: string): Json => Object.fromEntries(Object.entries(aws()).filter(([name]) => name !== key));
  const many = Array.from({ length: 501 }, (_, n) => server(n));
  it.each<[string, unknown]>([
    ["nothing", undefined],
    ["a list", []],
    ...Object.keys(aws()).map((key): [string, unknown] => [`no ${key}`, without(key)]),
    ["an empty label", aws({ label: "" })],
    ["a wrong time", aws({ collected_at: "2026-02-30T10:00:00Z" })],
    ["complete with unread parts", aws({ unread: [{ region: "eu-north-1", parts: ["disks"] }] })],
    ["incomplete without unread parts", aws({ complete: false })],
    ["an unknown part", aws({ complete: false, unread: [{ region: "eu-north-1", parts: ["secrets"] }] })],
    ["a Region without parts", aws({ complete: false, unread: [{ region: "eu-north-1", parts: [] }] })],
    ["a missing count", aws({ counts: { ...counts(1), buckets: undefined } })],
    ["a count as text", aws({ counts: counts("1") })],
    ["some of the newer counts", aws({ counts: { ...counts(1), snapshots: 1 } })],
    ["more servers than it counts", aws({ counts: counts(0) })],
    ["another number of servers than it says", aws({ servers_shown: 2 })],
    ["over 500 servers", aws({ servers: many, servers_shown: 501, counts: counts(501) })],
    ["CPU over 100", aws({ servers: [server(1, { cpu_p95: 101 })] })],
    ["CPU as text", aws({ servers: [server(1, { cpu_average: "3" })] })],
    ["a server without the CPU field", aws({ servers: [server(1, { cpu_average: undefined })] })],
    ["an unknown cost status", aws({ cost: { ...COST, status: "fine" } })],
    ["money as a number", aws({ cost: { ...COST, total: 1234.5 } })],
    ["money with one decimal", aws({ cost: { ...COST, total: "1234.5" } })],
    ["no credits field", aws({ cost: { ...COST, credits: undefined } })],
    ["another currency", aws({ cost: { ...COST, currency: "EUR" } })],
    ["month 13", aws({ cost: { ...COST, month: "2026-13" } })],
    ["a row without an amount", aws({ cost: { ...COST, by_service: [{ name: "EC2" }] } })],
    ["over 51 rows", aws({ cost: { ...COST, by_region: Array.from({ length: 52 }, () => ({ name: "x", amount: "1.00" })) } })],
    ["a zero instead of an unknown total", aws({ cost: { status: "denied", ...NO_COST, total: "0.00" } })],
    ["rows for a cost that is not available", aws({ cost: { status: "error", ...NO_COST, by_service: COST.by_service } })],
  ])("is refused with %s", (_label, value) => {
    expect(() => parseState(completed(value))).toThrow(UnexpectedResponseError);
  });

  it("is refused for an unknown kind, and never taken for a server list", () => {
    expect(() => parseState({ ...completed(aws()), kind: "azure" })).toThrow(UnexpectedResponseError);
    expect(() => parseState({ status: "COMPLETED", tco: {}, servers: [], aws: aws() })).toThrow(UnexpectedResponseError);
  });
});

function results(over: Json = {}, reports?: unknown): HTMLElement {
  const account = parseAwsAccount(aws(over), reports);
  if (account === null) throw new Error("not the contract");
  return mount(<AwsResultsView config={config} assessmentId={ID} account={account} />);
}
const tiles = (view: HTMLElement) =>
  [...view.querySelectorAll(".tile")].map((tile) => [...tile.children].slice(0, 2).map((el) => el.textContent));
const tableOf = (view: HTMLElement, title: string) => {
  const panel = [...view.querySelectorAll(".panel")].find((p) => p.querySelector("h3")?.textContent === title);
  return [...(panel?.querySelectorAll("tbody tr") ?? [])].map((row) => [...row.children].map((cell) => cell.textContent));
};

describe("the results", () => {
  it("show the newer counts and parts of a file that has them", () => {
    const more = { load_balancers: 5, nat_gateways: 6, addresses: 7, snapshots: 12_345, file_systems: 8 };
    const view = results({
      counts: { ...counts(1), ...more },
      complete: false,
      unread: [{ region: "ap-south-1", parts: ["file_systems", "traffic"] }],
    });
    expect(tableOf(view, "What is in the account").slice(5)).toEqual([
      ["Load balancers", "5"],
      ["NAT gateways", "6"],
      ["Elastic IP addresses", "7"],
      ["Snapshots", "12,345"],
      ["File systems (EFS)", "8"],
    ]);
    expect(view.textContent).toContain("ap-south-1: file systems (EFS), traffic of load balancers and NAT gateways");
  });

  it("show the total before credits, the credits apart, the month, the counts and both splits", () => {
    const view = results();
    expect(tiles(view)).toEqual([
      ["Total cost, November 2026", "USD 1,234.50"],
      ["Credits, November 2026", "USD -14.74"],
      ["Total after your discounts, November 2026", "USD 1,200.00"],
    ]);
    expect(view.textContent).toContain("Before credits, refunds and taxes");
    expect(tableOf(view, "What is in the account").map((row) => row[1])).toEqual(["1", "2", "0", "3", "4"]);
    expect(tableOf(view, "Cost by service, November 2026")).toEqual([["Amazon Elastic Compute Cloud - Compute", "USD 930.10"]]);
    expect(tableOf(view, "Cost by Region, November 2026")).toEqual([["ap-south-1", "USD 1,208.00"], ["No Region", "USD 26.50"]]);
    expect(tableOf(view, "Servers")).toEqual([
      ["web-1", "ap-south-1", "t2.medium", "3.1", "12.0", "running", "Linux/UNIX", "i-00000000000000001"],
    ]);
    expect(view.textContent).not.toContain("incomplete");
    expect(view.textContent?.split("MigrateIQ only recommends")).toHaveLength(2);
    expect(view.textContent).not.toMatch(/PDF|CSV|you (can|could|will) save/i);
    expect([...view.querySelectorAll("button")].map((button) => button.textContent)).toEqual(["Savings", "Your account"]);
  });

  it("never show a zero for what is not known", () => {
    const view = results({ cost: { ...COST, total: null, net_total: null, credits: null, by_service: [], by_region: [] } });
    expect(tiles(view)).toEqual([
      ["Total cost, November 2026", "Not known"],
      ["Credits, November 2026", "None listed"],
    ]);
    expect(view.textContent).not.toMatch(/USD/);
  });

  it.each([
    ["not_enabled", "Cost Explorer was never opened"],
    ["denied", "may not see costs"],
    ["no_data", "had no costs for the last full month"],
    ["error", "could not read the costs"],
  ])("say why there is no cost (%s), show no amount and keep the inventory", (status, why) => {
    const view = results({ cost: { status, ...NO_COST } });
    expect(view.querySelector(".notice")?.textContent).toContain("Your real cost is not available.");
    expect(view.querySelector(".notice")?.textContent).toContain(why);
    expect(view.textContent).not.toMatch(/USD|0\.00/);
    expect(tableOf(view, "Servers")).toHaveLength(1);
  });

  it.each([[undefined], [false], [null], ["true"], [1]])("offer no download when reports is %j", (reports) => {
    const view = results({}, reports);
    expect(view.textContent).toContain(NO_REPORT);
    expect(view.textContent).not.toContain("Download");
  });

  it("offer both downloads when there are reports", () => {
    const view = results({}, true);
    expect([...view.querySelectorAll(".results-head button")].map((b) => b.textContent)).toEqual([
      "Download PDF report",
      "Download CSV report",
    ]);
    expect(view.textContent).not.toContain(NO_REPORT);
  });

  it("fold the rows of exactly zero into one line that opens", () => {
    const row = (name: string, amount: string) => ({ name, amount });
    const zeros = [row("AWS Glue", "0.00"), row(HOSTILE, "0.00")];
    const view = results({
      cost: { ...COST, by_service: [row("Amazon RDS", "5.00"), row("Tax", "-0.01"), ...zeros], by_region: [row("NoRegion", "0.00")] },
    });
    const details = [...view.querySelectorAll<HTMLDetailsElement>("details")];
    expect(tableOf(view, "Cost by service, November 2026")).toEqual([["Amazon RDS", "USD 5.00"], ["Tax", "USD -0.01"]]);
    expect(details.map((one) => one.querySelector("summary")?.textContent)).toEqual(["2 others with USD 0.00", "1 with USD 0.00"]);
    expect(details[0]?.open).toBe(false);
    expect([...(details[0]?.querySelectorAll("li") ?? [])].map((li) => li.textContent)).toEqual(["AWS Glue", HOSTILE]);
    expect(view.querySelector("img")).toBeNull();
  });

  it("warn about what could not be read, Regions with the same parts together", () => {
    const view = results({
      complete: false,
      unread: [
        { region: "eu-north-1", parts: ["servers", "databases"] },
        { region: "ap-south-1", parts: ["commitments"] },
        { region: "us-east-1", parts: ["servers", "databases"] },
      ],
    });
    expect(view.querySelector(".notice")?.textContent).toContain("These results are incomplete.");
    expect([...view.querySelectorAll(".unread li")].map((li) => li.textContent)).toEqual([
      "eu-north-1, us-east-1: servers, databases",
      "ap-south-1: Savings Plans and Reserved Instances",
    ]);
  });

  it("say that there are no servers only when all could be read", () => {
    const none = { servers: [], servers_shown: 0, counts: counts(0) };
    expect(results(none).textContent).toContain("This account has no servers.");
    act(() => root?.unmount());
    container?.remove();
    const view = results({ ...none, complete: false, unread: [{ region: "eu-north-1", parts: ["servers"] }] });
    expect(view.textContent).toContain("No servers in the Regions that could be read.");
    expect(view.textContent).not.toContain("This account has no servers.");
  });

  it("page through the servers and say when there are more than are shown", () => {
    const servers = Array.from({ length: 500 }, (_, n) => server(n));
    const view = results({ servers, servers_shown: 500, counts: counts(1200) });
    expect(tableOf(view, "Servers")).toHaveLength(100);
    expect(view.textContent).toContain("Showing the first 500 of 1,200 servers.");
    act(() => [...view.querySelectorAll("button")].find((b) => b.textContent === "Next")?.click());
    expect(tableOf(view, "Servers")[0]?.[0]).toBe("web-100");
  });

  it("show every value as text", () => {
    const view = results({
      label: HOSTILE,
      cost: { ...COST, by_service: [{ name: HOSTILE, amount: "1.00" }], by_region: [{ name: "__proto__", amount: "1.00" }] },
      servers: [server(1, { name: HOSTILE, platform: HOSTILE, type: HOSTILE, state: HOSTILE, region: HOSTILE })],
    });
    expect(view.querySelector("img")).toBeNull();
    expect(view.textContent?.split(HOSTILE)).toHaveLength(8);
    expect(view.textContent).toContain("__proto__");
  });
});

describe("the page", () => {
  let answers: Json[];
  let sent: Array<[string, string, unknown]>;
  let list: unknown[];
  let listAnswer: (() => Promise<Response>) | null;
  const settle = () => act(() => new Promise((done) => setTimeout(done, 30)));

  beforeEach(() => {
    answers = [];
    sent = [];
    list = [];
    listAnswer = null;
    vi.spyOn(window, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url === API && listAnswer !== null) return listAnswer();
      if (url === API) return Promise.resolve(jsonResponse(200, { window_days: 7, truncated: false, assessments: list }));
      if (url.startsWith(config.uploadOrigin)) {
        sent.push(["UPLOAD", "", ((init?.body as FormData).get("file") as Blob).type]);
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      const body: unknown = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      sent.push([init?.method ?? "", url.slice(API.length), body]);
      if (url.endsWith("/upload-url")) {
        const fields = { key: "incoming/x", "Content-Type": "application/json", policy: fakePolicy() };
        const upload = { url: `${config.uploadOrigin}/`, fields };
        return Promise.resolve(jsonResponse(200, { assessment_id: ID, upload, expires_in: 300 }));
      }
      return Promise.resolve(jsonResponse(200, answers.length > 1 ? answers.shift() : answers[0]));
    });
  });

  async function open(path = "/aws-to-aws"): Promise<HTMLElement> {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
    window.history.replaceState(null, "", path);
    const view = mount(<App config={config} signInError={null} />);
    await settle();
    return view;
  }
  function pick(view: HTMLElement, file: File): void {
    const input = view.querySelector("input[type=file]") as HTMLInputElement;
    Object.defineProperty(input, "files", { value: [file], configurable: true });
    act(() => void input.dispatchEvent(new Event("change", { bubbles: true })));
  }
  const press = async (view: HTMLElement, name: string) => {
    act(() => [...view.querySelectorAll<HTMLElement>("main button")].find((b) => b.textContent === name)?.click());
    await settle();
  };
  const current = (view: HTMLElement) =>
    [...view.querySelectorAll("nav[aria-label=Main] [aria-current]")].map((el) => [el.textContent, el.getAttribute("aria-current")]);
  const said = (view: HTMLElement) => view.querySelector(".status-line [role=status]")?.textContent;
  const JSON_FILE = new File(['{"format":1}'], "migrateiq-aws-inventory.json", { type: "application/json" });
  const listed = (status: string): Json => ({
    assessment_id: ID,
    file_name: JSON_FILE.name,
    created_at: new Date().toISOString().replace(/\.\d+Z/, "Z"),
    status,
    servers_total: null,
    connected: false,
    kind: "aws_account",
  });

  it("gives five steps, the script with its checksum, and asks for no cost and no Region", async () => {
    const view = await open();
    expect(view.querySelector("h1")?.textContent).toBe("AWS to AWS");
    expect([...view.querySelectorAll(".aws-steps h3")].map((h) => h.textContent)).toEqual([
      "Step 1: Download the script",
      "Step 2: Open AWS CloudShell",
      "Step 3: Upload the script there and run it",
      "Step 4: Download the result",
      "Step 5: Upload it here",
    ]);
    const link = view.querySelector("a[download]");
    expect(link?.getAttribute("download")).toBe("migrateiq_collect.py");
    expect(link?.getAttribute("href")).toMatch(/^\/assets\/migrateiq_collect\.py\?v=[0-9a-f]{16}$/);
    expect([...view.querySelectorAll(".command code")].some((code) => /^[0-9a-f]{64}$/.test(code.textContent ?? ""))).toBe(true);
    expect(view.querySelector("main select, main input:not([type=file])")).toBeNull();
    expect(current(view)).toEqual([["New assessment", "page"]]);
  });

  it("says of the script what the script does", async () => {
    const copy = (await open()).querySelector("main")?.textContent ?? "";
    const command = "python3 migrateiq_collect.py --label Production";
    expect(copy).toContain(command);
    expect(SCRIPT).toContain(command);
    expect(copy).toContain(/^OUTPUT = "([^"]+)"$/m.exec(SCRIPT)?.[1] ?? "missing");
    const limit = (name: string) => Number((new RegExp(`^${name} = ([0-9_]+)$`, "m").exec(SCRIPT)?.[1] ?? "").replaceAll("_", ""));
    expect(limit("MAX_COST_REQUESTS") * 0.01 + limit("MAX_METRICS") * 0.00001).toBeCloseTo(1);
    for (const text of [
      "It only reads.",
      "It sends nothing",
      "about 1.00 USD at most per run",
      "You can open it and read it before you upload it",
      "some are slow",
      "What it does not read",
      "You can still run the script now",
      "The uploaded file is not kept: it is usually gone within 2 days after the assessment has ended, and otherwise within about 9 days after the upload.",
      "IP addresses and tags other than Name are not written to the file",
    ]) {
      expect(copy).toContain(text);
    }
    expect(copy).not.toMatch(/you (can|could|will) save|coming soon|immediately/i);
  });

  it("names the permission of every call the script can make", () => {
    const block = /ALLOWED_CALLS = frozenset\(([\s\S]*?)\n\)/.exec(SCRIPT)?.[1] ?? "";
    const actions = [...block.matchAll(/\("(\w+)", "(\w+)"\)/g)].map(([, service, call]) => `${service}:${call}`);
    const otherNames: Record<string, string> = {
      "s3:ListBuckets": "s3:ListAllMyBuckets",
      "elb:DescribeLoadBalancers": "elasticloadbalancing:DescribeLoadBalancers",
      "elbv2:DescribeLoadBalancers": "elasticloadbalancing:DescribeLoadBalancers",
      "efs:DescribeFileSystems": "elasticfilesystem:DescribeFileSystems",
    };
    // Needs no permission.
    const needed = actions.filter((a) => a !== "sts:GetCallerIdentity").map((a) => otherNames[a] ?? a);
    expect([...new Set(needed)].sort()).toEqual(READ_ACTIONS);
  });

  it("copies the command, and says so when it cannot", async () => {
    const view = await open();
    const command = [...view.querySelectorAll(".command")].find((c) => c.textContent?.includes("--label"));
    const status = () => command?.querySelector("[role=status]")?.textContent;
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      await press(view, "Copy the command");
      expect(writeText).toHaveBeenCalledWith("python3 migrateiq_collect.py --label Production");
      expect(status()).toBe("Copied");
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
    await press(view, "Copy the command");
    expect(status()).toContain("Not copied");
  });

  it("refuses another file with its own words and sends nothing", async () => {
    const view = await open();
    await press(view, "Upload and assess");
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Choose a file to upload.");
    pick(view, new File(["name,os"], "servers.csv", { type: "text/csv" }));
    expect(view.querySelector("[role=alert]")).toBeNull();
    await press(view, "Upload and assess");
    expect(view.querySelector("[role=alert]")?.textContent).toContain("migrateiq-aws-inventory.json");
    expect(document.activeElement).toBe(view.querySelector("input[type=file]"));
    expect(sent).toEqual([]);
  });

  it("uploads the file, starts with an empty body and shows the results under AWS to AWS", async () => {
    answers = [{ status: "COMPLETED", assessment_id: ID }, completed(aws())];
    const view = await open();
    pick(view, JSON_FILE);
    await press(view, "Upload and assess");
    expect(sent).toEqual([
      ["POST", "/upload-url", { file_name: JSON_FILE.name, size: JSON_FILE.size, content_type: "application/json" }],
      ["UPLOAD", "", "application/json"],
      ["POST", `/${ID}/start`, {}],
      ["GET", `/${ID}`, undefined],
    ]);
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
    expect(tiles(view)[0]).toEqual(["Total cost, November 2026", "USD 1,234.50"]);
    expect(view.textContent).not.toMatch(/Download (PDF|CSV)/);
    expect(current(view)).toEqual([["AWS to AWS", "true"]]);
    await press(view, "New assessment");
    expect(window.location.pathname).toBe("/aws-to-aws");
    expect(view.querySelector(".chosen-file")).toBeNull();
  });

  it("downloads a report with the same call as a server list, and says when that fails", async () => {
    answers = [{ ...completed(aws()), reports: true }];
    const view = await open(`/assessments/${ID}`);
    answers = [{}];
    await press(view, "Download PDF report");
    await press(view, "Download CSV report");
    expect(sent.slice(-2)).toEqual([["GET", `/${ID}/report/pdf`, undefined], ["GET", `/${ID}/report/csv`, undefined]]);
    expect(view.querySelector("main [role=alert]")?.textContent).toContain("unexpected answer");
  });

  it.each<[string, Json, string]>([
    ["queued", { status: "QUEUED" }, "aws_account"],
    ["not started", { status: "PENDING" }, "aws_account"],
    ["not readable", { status: "INVALID", errors: [] }, "aws_account"],
    ["failed", { status: "FAILED" }, "aws_account"],
    ["complete, of a server list", { status: "COMPLETED", summary: {}, tco: { customer_presentable: true, pricing_source: "aws-price-list" }, servers: [] }, "servers"],
  ])("says nothing about a missing report when it is %s", async (_label, answer, kind) => {
    list = [{ ...listed(String(answer.status)), kind }];
    answers = [answer];
    const view = await open(`/assessments/${ID}`);
    expect(said(view)).toBeTruthy();
    expect(view.textContent).not.toContain(NO_REPORT);
    expect(view.textContent?.includes("Download PDF report")).toBe(kind === "servers");
  });

  it("knows an AWS result by itself when the list fails: menu, way back and deletion", async () => {
    listAnswer = () => Promise.resolve(jsonResponse(500, {}));
    answers = [completed(aws())];
    const view = await open(`/assessments/${ID}`);
    expect(current(view)).toEqual([["AWS to AWS", "true"]]);
    expect(view.querySelector(".back-link")?.getAttribute("href")).toBe("/aws-to-aws/history");
    listAnswer = null;
    answers = [{ assessment_id: ID, deleted: true }];
    await press(view, "Delete assessment");
    await press(view, "Yes, delete");
    expect(window.location.pathname).toBe("/aws-to-aws/history");
    expect(current(view)).toEqual([["History", "page"]]);
  });

  const field = (view: HTMLElement, label: string) =>
    [...view.querySelectorAll("main label")].find((l) => l.textContent === label)?.querySelector("input") as HTMLInputElement;
  const tick = (view: HTMLElement, label: string) => act(() => field(view, label).click());
  function days(view: HTMLElement, value: string): void {
    const input = view.querySelector("#move-days, #resume-move-days") as HTMLInputElement;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    act(() => void input.dispatchEvent(new Event("input", { bubbles: true })));
  }
  const target = (view: HTMLElement) => view.querySelector("main select") as HTMLSelectElement;

  it("offers a move once a file is chosen, and sends exactly what was chosen", async () => {
    answers = [{ status: "QUEUED" }];
    const view = await open();
    expect(view.querySelector(".move-fields")).toBeNull();
    pick(view, JSON_FILE);
    expect(view.querySelector(".move-fields")?.textContent).toContain("We delete your file after reading it");
    tick(view, "Compare a move as well");
    choose(target(view), "ap-southeast-1");
    tick(view, "Another account");
    days(view, "0");
    tick(view, "Only some Regions");
    tick(view, "Asia Pacific (Mumbai), ap-south-1");
    tick(view, "Europe (Ireland), eu-west-1");
    tick(view, "Europe (Ireland), eu-west-1");
    await press(view, "Upload and assess");
    expect(sent[2]).toEqual([
      "POST",
      `/${ID}/start`,
      { move: { target_region: "ap-southeast-1", account: "other", both_sides_days: 0, source_regions: ["ap-south-1"] } },
    ]);
  });

  it("moves all Regions for 30 days in the same account unless told otherwise", async () => {
    answers = [{ status: "QUEUED" }];
    const view = await open();
    pick(view, JSON_FILE);
    tick(view, "Compare a move as well");
    choose(target(view), "eu-west-1");
    await press(view, "Upload and assess");
    expect(sent[2]?.[2]).toEqual({ move: { target_region: "eu-west-1", account: "same", both_sides_days: 30 } });
  });

  it("refuses a move that is not complete, goes to its field and sends nothing", async () => {
    const view = await open();
    pick(view, JSON_FILE);
    tick(view, "Compare a move as well");
    const refused = async (id: string, words: string) => {
      await press(view, "Upload and assess");
      expect(view.querySelector("[role=alert]")?.textContent).toContain(words);
      expect(document.activeElement?.id).toBe(id);
    };
    await refused("move-target", "Choose the AWS Region to move to.");
    choose(target(view), "ap-south-1");
    for (const wrong of ["", "366", "-1", "1.5", "1e2", "ten"]) {
      days(view, wrong);
      await refused("move-days", "from 0 to 365");
    }
    days(view, "365");
    tick(view, "Only some Regions");
    await refused("move-sources", "at least one Region");
    tick(view, "Asia Pacific (Mumbai), ap-south-1");
    await refused("move-sources", "cannot move to itself");
    expect(sent).toEqual([]);
    tick(view, "Compare a move as well");
    answers = [{ status: "QUEUED" }];
    await press(view, "Upload and assess");
    expect(sent[2]?.[2]).toEqual({});
  });

  it("offers the move again for one that was left waiting", async () => {
    list = [listed("PENDING")];
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    tick(view, "Compare a move as well");
    await press(view, "Start");
    expect(document.activeElement?.id).toBe("resume-move-target");
    choose(target(view), "eu-west-1");
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)?.[2]).toEqual({ move: { target_region: "eu-west-1", account: "same", both_sides_days: 30 } });
  });

  it("shows its own stages while it runs, and is listed on its own page only", async () => {
    answers = [{ status: "QUEUED" }];
    const view = await open();
    pick(view, JSON_FILE);
    await press(view, "Upload and assess");
    expect([...view.querySelectorAll(".stages li > span:last-child")].map((el) => el.textContent)).toEqual([
      "Malware scan (done)",
      "Reading the inventory",
      "Results",
    ]);
    await press(view, "New assessment");
    expect(view.querySelector(".running-panel")?.textContent).toContain(JSON_FILE.name);
    act(() => view.querySelector<HTMLElement>('nav a[href="/"]')?.click());
    expect(view.querySelector(".running-panel")).toBeNull();
  });

  it("starts one that was left waiting with one button, without questions", async () => {
    list = [listed("PENDING")];
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    expect(view.querySelector("main select, main input:not([type=checkbox])")).toBeNull();
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)).toEqual(["POST", `/${ID}/start`, {}]);
    expect(said(view)).toBe("Assessing the inventory…");
  });

  it("does not guess what an unfinished one is while the list is not there, and asks again on retry", async () => {
    let fail: (response: Response) => void = () => undefined;
    listAnswer = () => new Promise((done) => (fail = done));
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    const form = () => view.querySelector("main form, main input, main select");
    expect(form()).toBeNull();
    expect(said(view)).toBe("Loading…");
    fail(jsonResponse(500, { error: { correlation_id: "abcd-1234-efgh" } }));
    await settle();
    expect(form()).toBeNull();
    expect(view.querySelector("main [role=alert]")?.textContent).toContain("abcd-1234-efgh");
    listAnswer = null;
    list = [listed("PENDING")];
    await press(view, "Try again");
    expect(view.querySelector("main [role=alert]")).toBeNull();
    expect(view.querySelector("main select, main input:not([type=checkbox])")).toBeNull();
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)).toEqual(["POST", `/${ID}/start`, {}]);
  });

  it("asks a server list for its cost and Region once the retried list says what it is", async () => {
    listAnswer = () => Promise.resolve(jsonResponse(500, {}));
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    expect(view.querySelector("#resume-cost")).toBeNull();
    listAnswer = null;
    list = [{ ...listed("PENDING"), kind: undefined, file_name: "estate.xlsx" }];
    await press(view, "Try again");
    expect(view.querySelector("#resume-cost")).not.toBeNull();
  });

  const messagesOf = (file: string): string[] => {
    const source = readFileSync(resolve(import.meta.dirname, "../../backend/src/migrateiq/core", file), "utf8");
    return [...(/^_?MESSAGES[^=\n]* = \{([\s\S]*?)^\}/m.exec(source)?.[1] ?? "").matchAll(/^ {4}"(\w+)":/gm)].map((m) => m[1] ?? "");
  };
  it("never shows a code of an AWS file raw when it is not known what the assessment is", async () => {
    const codes = [...messagesOf("inventory_checks.py"), ...messagesOf("aws_inventory.py"), "result_too_large"];
    expect(codes.length).toBeGreaterThan(15);
    listAnswer = () => Promise.resolve(jsonResponse(500, {}));
    for (const code of codes) {
      answers = [{ status: "INVALID", errors: [`file:${code}`] }];
      const view = await open(`/assessments/${ID}`);
      const card = view.querySelector(".status-card")?.textContent ?? "";
      expect(card).not.toContain(code);
      expect(card).toMatch(/file|account/i);
      // One that a server list can have too must not send its owner to the script.
      if (messagesOf("inventory.py").includes(code) || code === "result_too_large") expect(card).not.toMatch(/script|account/i);
      else expect(card).toMatch(/script|more entries/);
      act(() => root?.unmount());
      container?.remove();
    }
  });

  it("starts one again by itself when the service puts it back from the queue", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
      list = [listed("QUEUED")];
      answers = [{ status: "PENDING" }];
      setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
      const view = mount(<App config={config} signInError={null} />);
      for (let i = 0; i < 5; i += 1) await pass(3_000);
      expect(sent[0]).toEqual(["GET", `/${ID}`, undefined]);
      expect(sent[1]).toEqual(["POST", `/${ID}/start`, {}]);
      expect(view.textContent).not.toContain("needs its monthly cost");
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["file:malformed_json", "damaged or incomplete"],
    ["file:not_an_inventory", "not the file that the script writes"],
    ["file:unsupported_version", "another version of the script"],
    ["file:inconsistent", "not as the script writes it"],
    [HOSTILE, "not as the script writes it"],
  ])("explains %s in words", async (code, words) => {
    list = [listed("INVALID")];
    answers = [{ status: "INVALID", errors: [code] }];
    const view = await open(`/assessments/${ID}`);
    expect(view.querySelector(".status-card")?.textContent).toContain(words);
    expect(view.textContent).not.toContain(code);
  });
});
