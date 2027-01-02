/** Azure to AWS: the contract of docs/azure-assessment-api.md, the start page, the upload, the results and their words. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { parseState, UnexpectedResponseError } from "../src/api/assessments";
import { parseAzureEstate } from "../src/api/azureEstate";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { AzureResultsView } from "../src/components/AzureResultsView";
import * as words from "../src/components/azureWords";
import { MADE_SMALLER, SIZE_TODAY } from "../src/components/estateWords";
import { REGION_GROUPS } from "../src/regions";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const config = testConfig();
const API = `${config.apiBaseUrl}/assessments`;
const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const HOSTILE = "<img src=x onerror=alert(1)>";
const NEW_CODE = "a_code_from_the_future";
const read = (path: string) => readFileSync(resolve(import.meta.dirname, "../..", path), "utf8");
const SCRIPT = read("collector/migrateiq_collect_azure.py");
const GUIDE = read("docs/azure-collector.md");
const CORE = "backend/src/migrateiq/core";

type Json = Record<string, unknown>;

const item = (over: Json = {}): Json => ({
  kind: "servers",
  id: "s1/web/web-1",
  region: "centralindia",
  resources: ["s1/web/web-1"],
  resources_count: 1,
  target: "m7i.large",
  count: 1,
  multi_az: false,
  currency: "INR",
  today: "8000.00",
  today_usd: "95.00",
  aws_on_demand: "70.00",
  aws_savings_plan: "52.00",
  reasons: [],
  notes: ["short_history"],
  confidence: "low",
  ...over,
});
const COMPARISON = {
  items: 1,
  today_usd: "95.00",
  low_confidence_usd: "20.00",
  aws_on_demand: "70.00",
  aws_savings_plan: "52.00",
  saving_on_demand: "25.00",
  saving_savings_plan: "43.00",
  no_saving: null,
};
const TOTAL = {
  currency: "INR",
  total: "9120.00",
  compared: "8000.00",
  not_compared: "1000.00",
  not_analysed: "120.00",
  compared_share: "0.88",
};
const move = (over: Json = {}): Json => ({
  prices_as_of: "2026-12-22",
  totals: [TOTAL],
  comparison: COMPARISON,
  aws_on_demand: "82.00",
  aws_savings_plan: "64.00",
  without_aws_price: 0,
  items: [item()],
  items_count: 1,
  not_compared: [{ kind: "disks", reason: "zone_copies", items: 1 }],
  not_analysed: [{ currency: "INR", category: "Bandwidth", amount: "120.00" }],
  data: { disks_gb: "128.00", databases_gb: "0.00", blobs_gb: "12.00", total_gb: "140.00", unknown_sizes: 0 },
  not_priced: ["requests"],
  ...over,
});
const subscription = (over: Json = {}): Json => ({
  key: "s1",
  name: "Main",
  unread: [],
  warnings: [],
  cost_status: "available",
  ...over,
});
const azure = (over: Json = {}): Json => ({
  label: "Production",
  collected_at: "2026-12-22T10:00:00Z",
  target_region: "ap-south-1",
  complete: true,
  month: "2026-11",
  subscriptions: [subscription()],
  counts: { servers: 1, scale_sets: 0, disks: 1, databases: 0, storage_accounts: 1 },
  cost: [{ currency: "INR", total: "9120.00", by_service: [{ name: "Virtual Machines", amount: "8000.00" }] }],
  move: move(),
  move_unavailable: null,
  ...over,
});
const completed = (value: unknown, reports = false): Json => ({
  status: "COMPLETED",
  assessment_id: ID,
  kind: "azure_estate",
  reports,
  azure: value,
});

/** The file has no cost, so the Azure side is list prices. `over` is for the move. */
const estimated = (over: Json = {}, estate: Json = {}): Json => ({
  month: null,
  cost: [],
  subscriptions: [subscription({ cost_status: "denied" })],
  move: move({
    azure_prices_as_of: "2026-12-28",
    totals: [{ ...TOTAL, currency: "USD", total: "108.00", compared: "95.00", not_compared: "13.00", not_analysed: "0.00", compared_share: "0.87" }],
    items: [
      item({ currency: "USD", today: "95.00" }),
      item({ id: "s1/web/web-2", currency: null, today: null, today_usd: null, reasons: ["no_azure_price"], notes: [] }),
    ],
    items_count: 2,
    not_analysed: [],
    ...over,
  }),
  ...estate,
});

let root: Root | null = null;
let container: HTMLElement | null = null;
function mount(element: React.ReactNode): HTMLElement {
  unmount();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(element));
  return container;
}
function unmount(): void {
  act(() => root?.unmount());
  container?.remove();
  root = null;
}
afterEach(() => {
  unmount();
  clearSession();
  window.history.replaceState(null, "", "/");
});

function results(over: Json = {}, reports?: unknown): HTMLElement {
  const estate = parseAzureEstate(azure(over), reports);
  if (estate === null) throw new Error("not the contract");
  return mount(<AzureResultsView config={config} assessmentId={ID} estate={estate} />);
}
const section = (view: HTMLElement, heading: string) => view.querySelector(`[aria-labelledby=${heading}]`)?.textContent ?? "";
const rows = (view: HTMLElement, label: string) =>
  [...view.querySelectorAll(`table[aria-label="${label}"] tbody tr`)].map((row) =>
    [...row.children].map((cell) => (cell.querySelector(".cell-value") ?? cell).textContent),
  );
const ITEMS = "Azure resources and what replaces them";
const tiles = (view: HTMLElement) =>
  [...view.querySelectorAll("[aria-labelledby=comparison-heading] .tile")].map((tile) => [...tile.children].map((el) => el.textContent));

describe("the completed body", () => {
  it("is accepted as the contract gives it", () => {
    const example = /```json\n([\s\S]*?)\n```/.exec(read("docs/azure-assessment-api.md"))?.[1] ?? "";
    const state = parseState({ ...(JSON.parse(example) as Json), assessment_id: ID });
    expect(state).toMatchObject({
      status: "COMPLETED",
      result: { kind: "azure_estate", reports: true, targetRegion: "ap-south-1", move: { comparison: { savingOnDemand: "25.00" } } },
    });
  });

  it("is accepted without what is not known", () => {
    const none = { month: null, cost: [], subscriptions: [subscription({ cost_status: "no_data" })] };
    expect(parseAzureEstate(azure({ ...none, move: null, move_unavailable: "no_resources" }))).toMatchObject({ month: null, move: null });
    const bare = item({ target: null, currency: null, today: null, today_usd: null, aws_on_demand: null, aws_savings_plan: null });
    expect(parseAzureEstate(azure({ move: move({ items: [bare] }) }))).not.toBeNull();
  });

  it("has the date of the Azure list prices only when the file has no cost", () => {
    expect(parseAzureEstate(azure())?.move?.azurePricesAsOf).toBeNull();
    expect(parseAzureEstate(azure({ move: move({ azure_prices_as_of: null }) }))?.move?.azurePricesAsOf).toBeNull();
    expect(parseAzureEstate(azure(estimated()))?.move?.azurePricesAsOf).toBe("2026-12-28");
    expect(parseAzureEstate(azure(estimated({ totals: [] })))).not.toBeNull();
  });

  const without = (from: Json, key: string): Json => Object.fromEntries(Object.entries(from).filter(([name]) => name !== key));
  it.each<[string, unknown]>([
    ["nothing", undefined],
    ["a list", []],
    ...Object.keys(azure()).map((key): [string, unknown] => [`no ${key}`, without(azure(), key)]),
    ...Object.keys(move()).map((key): [string, unknown] => [`no move.${key}`, azure({ move: without(move(), key) })]),
    ...Object.keys(item()).map((key): [string, unknown] => [`an item without ${key}`, azure({ move: move({ items: [without(item(), key)] }) })]),
    ...Object.keys(COMPARISON).map((key): [string, unknown] => [
      `no comparison.${key}`,
      azure({ move: move({ comparison: without(COMPARISON, key) }) }),
    ]),
    ["complete with unread parts", azure({ subscriptions: [subscription({ unread: ["disks"] })] })],
    ["incomplete without unread parts", azure({ complete: false })],
    ["a cost without its month", azure({ month: null })],
    ["a month without a cost", azure({ cost: [] })],
    ["money as a number", azure({ cost: [{ currency: "INR", total: 9120, by_service: [] }] })],
    ["a currency that is none", azure({ cost: [{ currency: "rupees", total: "9120.00", by_service: [] }] })],
    ["a move and a reason for none", azure({ move_unavailable: "no_resources" })],
    ["neither a move nor a reason", azure({ move: null })],
    ["a saving and a reason for none", azure({ move: move({ comparison: { ...COMPARISON, no_saving: "no_usd" } }) })],
    ["no saving and no reason", azure({ move: move({ comparison: { ...COMPARISON, saving_on_demand: null } }) })],
    ["a saving without its low confidence", azure({ move: move({ comparison: { ...COMPARISON, low_confidence_usd: null } }) })],
    ["a share above one", azure({ move: move({ totals: [{ ...TOTAL, compared_share: "1.01" }] }) })],
    ["a share as a number", azure({ move: move({ totals: [{ ...TOTAL, compared_share: 0.89 }] }) })],
    ["over 500 items", azure({ move: move({ items: Array.from({ length: 501 }, () => item()), items_count: 501 }) })],
    ["more items than it counts", azure({ move: move({ items_count: 0 }) })],
    ["an amount without a currency", azure({ move: move({ items: [item({ currency: null })] }) })],
    ["Azure list prices of no date", azure(estimated({ azure_prices_as_of: "soon" }))],
    ["an estimate beside a cost", azure({ ...estimated(), month: "2026-11", cost: azure().cost })],
    ["an estimate with a month", azure({ ...estimated(), month: "2026-11" })],
    ["an estimate with a cost and no month", azure({ ...estimated(), cost: azure().cost })],
    ["an estimate with a cost that is not analysed", azure(estimated({ not_analysed: move().not_analysed }))],
    ["an estimate with a total that is not analysed", azure(estimated({ totals: [{ ...TOTAL, currency: "USD" }] }))],
    ["an estimate with a total in INR", azure(estimated({ totals: [{ ...TOTAL, not_analysed: "0.00" }] }))],
    ["an estimate with an item in INR", azure(estimated({ items: [item()], items_count: 1 }))],
    ["list prices without their date", azure(estimated({ azure_prices_as_of: null }))],
  ])("is refused with %s", (_label, value) => {
    expect(() => parseState(completed(value))).toThrow(UnexpectedResponseError);
  });

  it("is never taken for another kind", () => {
    expect(() => parseState({ ...completed(azure()), kind: "aws_account" })).toThrow(UnexpectedResponseError);
    expect(() => parseState({ ...completed(azure()), kind: "azure" })).toThrow(UnexpectedResponseError);
  });
});

describe("the results", () => {
  it("come in the order of the design, with the preview label first", () => {
    const view = results();
    expect(view.querySelector(".preview-badge")?.textContent).toBe("Preview");
    expect(view.textContent).toContain("The figures have not yet been checked against a real Azure bill.");
    expect([...view.querySelectorAll("h2")].map((h) => h.textContent)).toEqual([
      "Results",
      "What you pay today",
      "Comparison with AWS",
      "What is not in the comparison",
      "Every item",
      "What was read",
      "What else a move needs",
    ]);
    expect(view.textContent).toContain("To Asia Pacific (Mumbai)");
    expect(view.textContent).toContain("AWS prices of 22 December 2026");
    expect(section(view, "subscriptions-heading")).toContain("Azure does not say what the person who ran the script may not see.");
  });

  it("say what is not in the cost of today", () => {
    expect(section(results(), "today-heading")).toContain("Without tax, support plans and credits");
  });

  it("have the compared share and the low confidence beside each saving", () => {
    const limits = ["Compares 88% of the cost of all items in INR", "For USD 20.00 of the USD 95.00 compared, the AWS price has low confidence"];
    expect(tiles(results())).toEqual([
      ["Possible saving, on demand", "USD 25.00 a month", ...limits],
      ["Possible saving, with a Savings Plan", "USD 43.00 a month", ...limits],
    ]);
  });

  it.each([
    ["1.00", "8000.00", "Compares 100% "],
    ["0.00", "1.00", "Compares less than 1% "],
    ["0.00", "0.00", "Compares 0% "],
    [null, "0.00", "there was no cost of an item to compare"],
  ])("say a share of %s, with %s compared", (share, compared, text) => {
    const view = results({ move: move({ totals: [{ ...TOTAL, compared, compared_share: share }] }) });
    expect(section(view, "comparison-heading")).toContain(text);
  });

  it("say that AWS costs more when a saving is below zero", () => {
    const comparison = { ...COMPARISON, saving_on_demand: "-12.50", saving_savings_plan: "0.00", low_confidence_usd: "0.00" };
    const view = results({ move: move({ comparison }) });
    expect(tiles(view).map((tile) => tile.slice(0, 2))).toEqual([
      ["AWS costs more, on demand", "USD 12.50 a month"],
      ["No difference, with a Savings Plan", "USD 0.00 a month"],
    ]);
    expect(section(view, "comparison-heading")).not.toMatch(/Possible saving|-12/);
    expect(section(view, "comparison-heading")).toContain("No compared item has an AWS price with low confidence");
  });

  it("say beside the saving how many servers were made smaller, and what the bill does not show", () => {
    const said = (made_smaller?: number, comparison: object = COMPARISON): string =>
      section(results({ move: move({ made_smaller, comparison }) }), "comparison-heading");
    expect(said(1)).toContain(`1 server gets${MADE_SMALLER}`);
    expect(said(1200)).toContain(`1,200 servers get${MADE_SMALLER}`);
    expect(said(0)).not.toContain(MADE_SMALLER);
    expect(said(undefined)).not.toContain(MADE_SMALLER); // stored before the field existed
    expect(said(0)).toContain(SIZE_TODAY);
    const none = { ...COMPARISON, saving_on_demand: null, saving_savings_plan: null, no_saving: "share_too_small" };
    expect(said(1, none)).toContain(MADE_SMALLER);
    expect(said(1, none)).not.toContain(SIZE_TODAY);
  });

  it("never show a zero for a saving that is not known", () => {
    const comparison = { ...COMPARISON, aws_savings_plan: null, saving_savings_plan: null };
    const view = results({ move: move({ comparison }) });
    expect(tiles(view)[1]?.slice(0, 2)).toEqual(["With a Savings Plan", "Not known"]);
    expect(view.textContent).not.toContain("0.00 a month");
  });

  it.each(["nothing_compared", "no_usd", "share_too_small", "too_few_azure_prices", NEW_CODE])("state no saving and say why: %s", (code) => {
    const none = { saving_on_demand: null, saving_savings_plan: null, no_saving: code };
    const view = results({ move: move({ comparison: { ...COMPARISON, ...none } }) });
    expect(section(view, "comparison-heading")).toContain(`We state no saving. ${words.NO_SAVING[code] ?? "There is another reason"}`);
    expect(tiles(view)).toEqual([]);
    expect(section(view, "comparison-heading")).not.toMatch(/USD [0-9]/);
    expect(view.textContent).not.toContain(NEW_CODE);
  });

  const FORBIDDEN = /last month|today's cost|cost today|your cost|you pay today|the cost of|no cost of|cost to split|\bbill\b/i;

  it("say that the Azure side is an estimate, before any figure", () => {
    const view = results(estimated());
    expect(section(view, "today-heading")).toContain("Your cost on Azure is not known.");
    const comparison = section(view, "comparison-heading");
    const notice =
      "This is an estimate. The file has no cost, so the Azure side is Microsoft's public list prices of 28 December 2026, for a full month of 730 hours. It is not what you pay. Discounts, reservations, savings plans, disk operations, storage requests, backups and network traffic are not in it. For a real comparison, run the script with a role that can read costs.";
    expect(comparison).toContain(notice);
    expect((view.textContent ?? "").search(/USD [0-9]/)).toBeGreaterThan((view.textContent ?? "").indexOf(notice));
    expect(tiles(view)[0]?.[2]).toBe("Compares 87% of the sum of the Azure list prices that we found");
    expect(comparison).toContain("This counts only the 1 item that has an Azure list price and an AWS price that fits it.");
    expect(comparison).toContain("On Azure a month, at list pricesUSD 95.00");
    expect(rows(view, "How the Azure list prices are split")).toEqual([["USD", "USD 95.00", "USD 13.00", "USD 108.00"]]);
    const label = `table[aria-label="${ITEMS}"] thead th:nth-child(2)`;
    expect(view.querySelector(label)?.textContent).toBe("Azure list price, a month");
    expect(rows(view, ITEMS).map((row) => row[1])).toEqual(["USD 95.00", "Not priced"]);
    expect(rows(view, ITEMS)[1]?.[4]).toContain("Not comparedWe have no Azure list price that fits it.");
  });

  it.each<[string, Json]>([
    ["a saving", {}],
    ["no share", { totals: [{ ...TOTAL, currency: "USD", not_analysed: "0.00", compared_share: null }] }],
    ["no Azure price at all", { totals: [] }],
    ["no saving", { comparison: { ...COMPARISON, saving_on_demand: null, saving_savings_plan: null, no_saving: "too_few_azure_prices" } }],
    ["every note", { items: Object.keys(words.NOTE).filter((note) => !note.startsWith("today_has_")).map((note) => item({ currency: "USD", notes: [note] })), items_count: 50 }],
  ])("never call list prices a cost of the customer: %s", (_label, over) => {
    const view = results(estimated(over));
    expect(section(view, "comparison-heading")).toContain("This is an estimate.");
    for (const heading of ["comparison-heading", "outside-heading", "items-heading", "subscriptions-heading", "rest-heading"]) {
      expect(section(view, heading), heading).not.toMatch(FORBIDDEN);
    }
  });

  it("keep the words for a real bill", () => {
    const view = results();
    expect(view.textContent).not.toMatch(/estimate|Azure list price/i);
    expect(section(view, "comparison-heading")).toContain("This counts only the 1 item that has a known cost today and an AWS price that fits it.");
    expect(section(view, "comparison-heading")).toContain("On Azure, last monthUSD 95.00");
    expect(section(view, "outside-heading")).toContain(
      "This total adds up the cost of each resource. It can differ a little from the total above, which adds up the cost of each service. Each amount is rounded to cents, so a sum can differ by a few cents.",
    );
    expect(section(view, "outside-heading")).toContain(
      "One item can have several reasons and is then in several rows. The list of items below has the cost of each.",
    );
    expect(view.querySelector(`table[aria-label="${ITEMS}"] thead`)?.textContent).toContain("Azure, last month");
    expect(section(results({ month: null, cost: [], move: move({ totals: [] }) }), "outside-heading")).toContain("There is no cost to split.");
  });

  it("keep the currencies apart and give every amount its own", () => {
    const eur = { currency: "EUR", total: "10.00", by_service: [{ name: "Storage", amount: "10.00" }] };
    const view = results({
      cost: [...(azure().cost as Json[]), eur],
      move: move({ totals: [TOTAL, { ...TOTAL, currency: "EUR", total: "10.00", compared_share: "0.95" }] }),
    });
    const today = section(view, "today-heading");
    expect(today).toContain("Azure cost in INR, November 2026INR 9,120.00");
    expect(today).toContain("Azure cost in EUR, November 2026EUR 10.00");
    expect(today).toContain("Amounts in different currencies are never added together.");
    expect(view.textContent).not.toContain("9,130.00");
    expect(tiles(view)[0]).toContain("Compares 95% of the cost of all items in EUR");
    expect(rows(view, "How your cost is split")[0]).toEqual(["INR", "INR 8,000.00", "INR 1,000.00", "INR 120.00", "INR 9,120.00"]);
  });

  it("list each item with where it is, its target, both costs, reasons and notes", () => {
    const sql = item({
      kind: "databases",
      id: "s1/data/shop-sql",
      resources: ["s1/data/shop-sql/orders", "s1/data/shop-sql/users"],
      resources_count: 25,
      target: "db.m7i.large",
      multi_az: true,
      aws_savings_plan: null,
      reasons: ["no_cost"],
      notes: ["today_has_backups"],
      confidence: "low",
      today: null,
      today_usd: null,
    });
    const blobs = item({ kind: "storage_accounts", id: "s1/data/files", target: null, aws_savings_plan: null, notes: [], confidence: "normal" });
    const none = item({ kind: "disks", id: "s9/x/disk", target: null, aws_on_demand: null, aws_savings_plan: null, reasons: ["too_fast"], notes: [] });
    const set = item({ kind: "scale_sets", id: "s1/web/set", count: 3, currency: "USD", today: "95.00", reasons: ["count_can_differ"], notes: [] });
    const found = rows(results({ move: move({ items: [item(), sql, blobs, none, set], items_count: 5 }) }), ITEMS);
    expect(found[0]).toEqual([
      "web-1Server, centralindiaMain, web",
      "INR 8,000.00USD 95.00",
      "m7i.largeAmazon EC2",
      "USD 70.00USD 52.00 with a Savings Plan",
      `ComparedThe AWS price has low confidence.${words.NOTE.short_history}`,
    ]);
    expect(found[1]?.[0]).toBe("shop-sqlDatabase, centralindiaMain, data25 databases and poolsordersusersand 23 more");
    expect(found[1]?.slice(1, 4)).toEqual(["Not known", "db.m7i.largeAmazon RDS, Multi-AZ", "USD 70.00"]);
    expect(found[1]?.[4]).toContain(`Not compared${words.REASON.no_cost}`);
    expect(found[2]?.slice(2)).toEqual(["Amazon S3", "USD 70.00", "Compared"]);
    // A subscription that is not in the list: the whole ID. Low confidence says nothing without a price.
    expect(found[3]?.[0]).toBe("s9/x/diskManaged disk, centralindia");
    expect(found[3]?.slice(2)).toEqual(["No match", "Not priced", `Not compared${words.REASON.too_fast}`]);
    expect(found[4]?.slice(1, 3)).toEqual(["USD 95.00", "3 × m7i.largeAmazon EC2"]);
  });

  it("page through 500 items, say that there are more, and filter by kind", () => {
    const items = Array.from({ length: 500 }, (_, n) => item({ id: `s1/web/web-${n}`, kind: n < 30 ? "disks" : "servers" }));
    const view = results({ move: move({ items, items_count: 4_321 }) });
    expect(view.textContent).toContain("Showing the most expensive 500 of 4,321.");
    expect(rows(view, ITEMS)).toHaveLength(20);
    choose(view.querySelector("#azure-kind") as HTMLSelectElement, "Managed disks");
    expect(rows(view, ITEMS)).toHaveLength(20);
    act(() => [...view.querySelectorAll("button")].find((b) => b.textContent === "Next")?.click());
    expect(rows(view, ITEMS)).toHaveLength(10);
  });

  it("say what was not read, each warning and each subscription without a cost", () => {
    const view = results({
      complete: false,
      subscriptions: [
        subscription({ unread: ["sizes", "usage"], warnings: ["month_not_final"] }),
        subscription({ key: "s2", name: "Test", unread: ["cost"], cost_status: "denied" }),
      ],
    });
    expect(view.querySelector(".notice")?.textContent).toContain("These results are incomplete.");
    expect(section(view, "today-heading")).toContain("The cost of 1 subscription is not known and not in here.");
    expect(section(view, "today-heading")).toContain(words.WARNING.month_not_final);
    expect(rows(view, "Subscriptions")).toEqual([
      ["Main", "vCPU and memory of the server sizes, CPU and memory use", `The cost was read.${words.WARNING.month_not_final}`],
      ["Test", "cost", words.COST_STATUS.denied],
    ]);
  });

  it("never say that there is none of what could not be read", () => {
    const data = { disks_gb: "128.00", databases_gb: "0.00", blobs_gb: "0.00", total_gb: "128.00", unknown_sizes: 1 };
    const view = results({ complete: false, subscriptions: [subscription({ unread: ["databases"] })], move: move({ data }) });
    const read = section(view, "subscriptions-heading");
    expect(read).toContain("Scale sets0");
    expect(read).toContain("DatabasesNot known");
    const sizes = section(view, "rest-heading");
    expect(sizes).toContain("DatabasesNot knownBlobs0.00 GBTotal128.00 GB");
    expect(sizes).toContain("Without 1 item of unknown size");
  });

  it("say why there is no cost at all, and show no amount for it", () => {
    const view = results({ month: null, cost: [], subscriptions: [subscription({ cost_status: "no_data" })], move: null, move_unavailable: "calculation_failed" });
    expect(section(view, "today-heading")).toContain("Your cost on Azure is not known. Azure had no costs for the last full month.");
    expect(view.textContent).not.toMatch(/0\.00|[A-Z]{3} [0-9]/);
  });

  it.each(["prices_unavailable", "no_resources", "calculation_failed", NEW_CODE])("say why there is no comparison: %s", (code) => {
    const view = results({ move: null, move_unavailable: code });
    expect(section(view, "comparison-heading")).toContain("There is no comparison with AWS.");
    expect(section(view, "comparison-heading")).toContain(words.MOVE_UNAVAILABLE[code] ?? "There is another reason");
    expect(view.textContent).toContain("INR 9,120.00");
    expect(rows(view, "Subscriptions")).toHaveLength(1);
    expect(view.textContent).not.toContain(NEW_CODE);
    expect(view.querySelector("#items-heading, #rest-heading, #outside-heading")).toBeNull();
  });

  it.each([[undefined], [false], ["true"], [1]])("offer no download when reports is %j", (reports) => {
    expect(results({}, reports).textContent).not.toContain("Download");
  });

  it("offer both downloads when there are reports", () => {
    expect([...results({}, true).querySelectorAll(".results-head button")].map((b) => b.textContent)).toEqual([
      "Download PDF report",
      "Download CSV report",
    ]);
  });

  it("show every text of the file as text", () => {
    const view = results({
      label: HOSTILE,
      subscriptions: [subscription({ name: HOSTILE })],
      cost: [{ currency: "INR", total: "1.00", by_service: [{ name: HOSTILE, amount: "1.00" }] }],
      move: move({
        items: [item({ id: `s1/${HOSTILE}/${HOSTILE}`, region: HOSTILE, target: HOSTILE, resources: [HOSTILE, HOSTILE], resources_count: 2 })],
        not_analysed: [{ currency: "INR", category: HOSTILE, amount: "1.00" }],
      }),
    });
    expect(view.querySelector("img")).toBeNull();
    // Label, subscription twice, service, category, name, group, Region, target and two databases.
    expect(view.textContent?.split(HOSTILE)).toHaveLength(12);
  });

  it("never show a code that is not known", () => {
    const view = results({
      complete: false,
      subscriptions: [subscription({ unread: [NEW_CODE], warnings: [NEW_CODE], cost_status: NEW_CODE })],
      move: move({
        items: [item({ kind: NEW_CODE, reasons: [NEW_CODE], notes: [NEW_CODE], confidence: NEW_CODE }), item({ kind: "constructor" })],
        items_count: 2,
        not_compared: [{ kind: NEW_CODE, reason: NEW_CODE, items: 2 }],
        not_priced: [NEW_CODE],
      }),
    });
    expect(view.textContent).not.toContain(NEW_CODE);
    expect(rows(view, "Not compared, and why")).toEqual([["2 other resources", "There is another reason, which this page cannot name yet."]]);
  });
});

/** The values of an enum of the backend. */
function codesOf(file: string, name: string): string[] {
  const body = new RegExp(`^class ${name}\\(StrEnum\\):\\n([\\s\\S]*?)\\n\\n\\n`, "m").exec(read(`${CORE}/${file}`))?.[1] ?? "";
  return [...body.matchAll(/^ {4}[A-Z0-9_]+ = "(\w+)"/gm)].map((match) => match[1] ?? "");
}

describe("the words", () => {
  const covers = (map: Readonly<Record<string, unknown>>, codes: readonly string[]) => {
    expect(codes.length).toBeGreaterThan(0);
    expect(Object.keys(map).sort()).toEqual([...codes].sort());
  };

  it.each([
    ["Kind", words.KIND],
    ["Kind", words.AWS_SERVICE],
    ["Reason", words.REASON],
    ["Note", words.NOTE],
    ["NoSaving", words.NO_SAVING],
  ])("cover every code of %s", (name, map) => covers(map, codesOf("azure_move.py", name)));

  it("cover what is not priced", () => {
    const source = read(`${CORE}/aws_move.py`);
    const names = new Map([...source.matchAll(/^ {4}([A-Z_]+) = "(\w+)"/gm)].map((match) => [match[1], match[2] ?? ""]));
    const sameRegion = /^SAME_REGION_NOT_PRICED[^(]*\(([\s\S]*?)^\)/m.exec(source)?.[1] ?? "";
    const withBill = /^_WITH_THE_BILL[^{]*\{([\s\S]*?)^\}/m.exec(source)?.[1] ?? "";
    const left = [
      ...[...sameRegion.matchAll(/NotIncluded\.([A-Z_]+)/g)].map((match) => names.get(match[1])),
      ...[...withBill.matchAll(/: NotIncluded\.([A-Z_]+)/g)].map((match) => names.get(match[1])),
    ];
    expect(left).toHaveLength(7);
    covers(words.NOT_PRICED, [
      ...codesOf("aws_move.py", "NotIncluded").filter((code) => !left.includes(code)),
      ...codesOf("azure_move.py", "AlsoNotPriced"),
    ]);
  });

  it("cover the unread parts, the warnings, the cost statuses and the reasons for no comparison", () => {
    const reader = read(`${CORE}/azure_inventory.py`);
    const strings = (text = "") => [...text.matchAll(/"(\w+)"/g)].map((match) => match[1] ?? "");
    covers(words.UNREAD, strings(/^PARTS = frozenset\(([\s\S]*?)^\)/m.exec(reader)?.[1]));
    covers(words.WARNING, [...reader.matchAll(/^WARNING_\w+ = "(\w+)"/gm)].map((match) => match[1] ?? ""));
    const row = /\| `status` \| (.*) \|/.exec(read("docs/azure-inventory-format.md"))?.[1] ?? "";
    covers(words.COST_STATUS, [...row.matchAll(/`(\w+)`/g)].map((match) => match[1] ?? ""));
    const contract = read("docs/azure-assessment-api.md").split("`move` is null with a code")[1] ?? "";
    covers(words.MOVE_UNAVAILABLE, [...contract.matchAll(/^\| `(\w+)` \|/gm)].map((match) => match[1] ?? ""));
  });

  it("are those of the reports", () => {
    const python = read(`${CORE}/azure_words.py`);
    const tables = [...python.matchAll(/^([A-Z_]+) = \{\n([\s\S]*?)^\}/gm)].flatMap(([, name = "", body = ""]) => {
      const entries = body.split(/^ {4}(?="\w+": )/m).slice(1).map((entry) => {
        const [key = "", ...texts] = [...entry.replace(/^\s*#.*$/gm, "").matchAll(/"([^"\n]*)"/g)].map((match) => match[1] ?? "");
        return [key, name === "KIND" ? texts : texts.join("")] as const;
      });
      return [[name, Object.fromEntries(entries)] as const];
    });
    // The page says the confidence in its own way.
    const ours = Object.fromEntries(tables.filter(([name]) => name !== "CONFIDENCE"));
    expect(Object.keys(ours)).toHaveLength(10);
    expect(Object.fromEntries(Object.entries(words).filter(([, value]) => typeof value === "object" && !Array.isArray(value)))).toEqual(ours);
  });

  it("have the numbers of the calculation", () => {
    const source = read(`${CORE}/azure_move.py`) + read(`${CORE}/estate_move.py`);
    for (const line of [
      'ALWAYS_ON_SHARE: Final = Decimal("0.95")',
      "USAGE_WINDOW: Final = timedelta(days=14)",
      "MAX_DATABASE_GIB: Final = 16_384",
      '"GEN5": Decimal("5.1")',
      "STANDARD_EDITION_GIB: Final = 128",
      "MANY_DATABASES: Final = 30",
      'MIN_BLOB_TO_COST: Final = Decimal("0.8")',
    ]) {
      expect(source).toContain(line);
    }
    const move = read(`${CORE}/aws_move.py`);
    expect(move).toMatch(/^MIN_PRICED_SHARE\b.*"0\.8"/m);
    expect(move).toMatch(/^MIN_REAL_TO_LIST\b.*"0\.2"/m);
    const costs = read(`${CORE}/aws_costs.py`);
    expect(costs).toMatch(/^MIN_HISTORY_HOURS\b.* = 168$/m);
    expect(costs).toMatch(/^GP3_IOPS\b.* = 3_000$/m);
    expect(read(`${CORE}/azure_inventory.py`)).toMatch(/^LAST_DAY_OF_CHANGES = 5$/m);
  });
});

describe("the page", () => {
  let answers: Array<Json | Response>;
  let sent: Array<[string, string, unknown]>;
  let list: unknown[];
  let listFails: boolean;
  const settle = () => act(() => new Promise((done) => setTimeout(done, 30)));

  beforeEach(() => {
    answers = [];
    sent = [];
    list = [];
    listFails = false;
    vi.spyOn(window, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url === API && listFails) return Promise.resolve(jsonResponse(500, {}));
      if (url === API) return Promise.resolve(jsonResponse(200, { window_days: 7, truncated: false, assessments: list }));
      if (url.startsWith(config.uploadOrigin)) {
        sent.push(["UPLOAD", "", ((init?.body as FormData).get("file") as Blob).type]);
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      const body: unknown = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      sent.push([init?.method ?? "", url.slice(API.length), body]);
      if (url.endsWith("/upload-url")) {
        const fields = { key: "incoming/x", "Content-Type": "application/json", policy: fakePolicy() };
        return Promise.resolve(jsonResponse(200, { assessment_id: ID, upload: { url: `${config.uploadOrigin}/`, fields }, expires_in: 300 }));
      }
      const answer = answers.length > 1 ? answers.shift() : answers[0];
      return Promise.resolve(answer instanceof Response ? answer.clone() : jsonResponse(200, answer));
    });
  });

  async function open(path = "/azure-to-aws"): Promise<HTMLElement> {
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
  const region = (view: HTMLElement) => view.querySelector("main select") as HTMLSelectElement;
  const alert = (view: HTMLElement) => view.querySelector("main [role=alert]")?.textContent;
  const FILE = new File(['{"format":"migrateiq-azure-inventory"}'], "migrateiq-azure-inventory.json", { type: "application/json" });
  const listed = (status: string, over: Json = {}): Json => ({
    assessment_id: ID,
    file_name: FILE.name,
    created_at: new Date().toISOString().replace(/\.\d+Z/, "Z"),
    status,
    servers_total: null,
    connected: false,
    kind: "azure_estate",
    ...over,
  });

  it("gives five steps and the script with its checksum, and carries the preview label", async () => {
    const view = await open();
    expect(view.querySelector("h1")?.textContent).toBe("Azure to AWS");
    expect(view.querySelector(".start-hero")?.textContent).toContain("Preview");
    expect(view.querySelector(".start-hero")?.textContent).toContain("not yet been checked against a real Azure bill");
    expect([...view.querySelectorAll(".aws-steps h3")].map((h) => h.textContent)).toEqual([
      "Step 1: Download the script",
      "Step 2: Open Azure Cloud Shell",
      "Step 3: Upload the script there and run it",
      "Step 4: Download the result at once",
      "Step 5: Upload it here",
    ]);
    expect(view.querySelector(".aws-steps")?.textContent).toContain(
      "Without costs, the comparison is an estimate from Microsoft's public list prices.",
    );
    const link = view.querySelector("a[download]");
    expect(link?.getAttribute("download")).toBe("migrateiq_collect_azure.py");
    expect(link?.getAttribute("href")).toMatch(/^\/assets\/migrateiq_collect_azure\.py\?v=[0-9a-f]{16}$/);
    expect([...view.querySelectorAll(".command code")].some((code) => /^[0-9a-f]{64}$/.test(code.textContent ?? ""))).toBe(true);
    expect(view.querySelector("main")?.textContent).not.toMatch(/coming soon|connect an/i);
    expect(region(view).options).toHaveLength(REGION_GROUPS.flatMap((group) => group.regions).length + 1);
  });

  it("says of the script what the script and its guide say", async () => {
    const view = await open();
    const copy = view.querySelector("main")?.textContent ?? "";
    const guide = GUIDE.replace(/\s+/g, " ").replaceAll("**", "");
    const commands = [...view.querySelectorAll(".command code")].map((code) => code.textContent ?? "");
    const run = "python3 -I migrateiq_collect_azure.py --label Production";
    expect(commands[0]).toBe(run);
    expect(SCRIPT).toContain(run);
    expect(commands[1]).toBe(`${run} --subscription "Shop" --subscription "Shop test"`);
    for (const command of commands.slice(0, 2)) {
      expect(GUIDE).toContain(`\`${command}\``);
      for (const [option] of command.matchAll(/--\w+/g)) expect(SCRIPT).toContain(`"${option}"`);
    }
    expect(copy).toContain(/^OUTPUT = "([^"]+)"$/m.exec(SCRIPT)?.[1] ?? "missing");
    // The same words in the page and the guide.
    for (const text of [
      "Cloud Shell",
      "Bash",
      "Manage files > Upload",
      "Manage files > Download",
      "AO view charges",
      "Enterprise Agreement",
      "Reader",
      "az login --tenant",
      "from day 6 of a month",
      "after 20 minutes without a key press",
      "100 subscriptions and 5,000 servers, expect about a quarter of an hour",
      "1,000,000 requests",
      "0.01 USD",
      "Azure Government, Azure in China and other special clouds are not supported.",
      "tags, IP addresses, administrator names, user data, custom data, keys, connection strings or settings of extensions",
      "without storage (ephemeral",
    ]) {
      expect(copy, text).toContain(text);
      expect(guide.replaceAll("(**", "("), text).toContain(text);
    }
    expect(SCRIPT).toMatch(/^CACHE_HOURS = 24$/m);
    expect(SCRIPT).toMatch(/^LAST_DAY_OF_CHANGES = 5\b/m);
    expect(copy).toContain("For 24 hours, but not beyond the end of the month, it reads only what is missing.");
  });

  it("asks for the Region and the file, goes to what is missing and sends nothing", async () => {
    const view = await open();
    await press(view, "Upload and assess");
    expect(alert(view)).toBe("Choose the AWS Region to move to.");
    expect(document.activeElement).toBe(region(view));
    choose(region(view), "ap-south-1");
    await press(view, "Upload and assess");
    expect(alert(view)).toBe("Choose a file to upload.");
    expect(document.activeElement).toBe(view.querySelector("input[type=file]"));
    pick(view, new File(["name,os"], "servers.csv", { type: "text/csv" }));
    await press(view, "Upload and assess");
    expect(alert(view)).toContain("migrateiq-azure-inventory.json");
    pick(view, new File(['{"format":"migrateiq-aws-inventory"}'], "a.json", { type: "application/json" }));
    await press(view, "Upload and assess");
    expect(alert(view)).toBe("This is the file of our script for AWS. Upload it under AWS to AWS.");
    expect(sent).toEqual([]);
  });

  it("uploads with its source, starts with the Region and shows the results under Azure to AWS", async () => {
    answers = [{ status: "COMPLETED", assessment_id: ID }, completed(azure(), true)];
    const view = await open();
    choose(region(view), "eu-west-1");
    pick(view, FILE);
    await press(view, "Upload and assess");
    expect(sent).toEqual([
      ["POST", "/upload-url", { file_name: FILE.name, size: FILE.size, content_type: "application/json", source: "azure" }],
      ["UPLOAD", "", "application/json"],
      ["POST", `/${ID}/start`, { target_region: "eu-west-1" }],
      ["GET", `/${ID}`, undefined],
    ]);
    expect(view.querySelector(".back-link")?.getAttribute("href")).toBe("/azure-to-aws/history");
    expect(view.querySelector("nav[aria-label=Main] [aria-current]")?.textContent).toBe("Azure to AWS");
    await press(view, "Download PDF report");
    expect(sent.at(-1)).toEqual(["GET", `/${ID}/report/pdf`, undefined]);
    await press(view, "New assessment");
    expect(window.location.pathname).toBe("/azure-to-aws");
    expect(view.querySelector(".chosen-file")).toBeNull();
    expect(region(view).value).toBe("");
  });

  it("knows an Azure result by itself when the list fails", async () => {
    listFails = true;
    answers = [completed(azure())];
    const view = await open(`/assessments/${ID}`);
    expect(view.querySelector(".back-link")?.textContent).toBe("Back to Azure to AWS history");
  });

  it("lists only its own assessments, as the other options do", async () => {
    const other = (n: number, kind: string) => listed("COMPLETED", { assessment_id: ID.replace("0b", `0${n}`), file_name: kind, kind });
    list = [listed("COMPLETED", { file_name: "azure_estate" }), other(1, "aws_account"), other(2, "servers")];
    for (const [path, kind] of [
      ["/azure-to-aws/history", "azure_estate"],
      ["/aws-to-aws/history", "aws_account"],
      ["/on-prem/history", "servers"],
    ] as const) {
      const view = await open(path);
      expect([...view.querySelectorAll(".history-file")].map((cell) => cell.textContent)).toEqual([kind]);
    }
  });

  it("starts one that was left waiting with the stored Region, or with another", async () => {
    list = [listed("PENDING")];
    answers = [{ status: "PENDING" }];
    let view = await open(`/assessments/${ID}`);
    expect(view.querySelector("#resume-cost")).toBeNull();
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)).toEqual(["POST", `/${ID}/start`, {}]);
    answers = [{ status: "PENDING" }];
    view = await open(`/assessments/${ID}`);
    choose(region(view), "eu-west-1");
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)).toEqual(["POST", `/${ID}/start`, { target_region: "eu-west-1" }]);
  });

  it("asks for a Region when the service has none", async () => {
    list = [listed("PENDING")];
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    answers = [jsonResponse(400, { error: { correlation_id: "abcd-1234-efgh" } })];
    await press(view, "Start");
    expect(alert(view)).toContain("has no AWS Region to move to");
    choose(region(view), "ap-south-1");
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(alert(view)).toBeUndefined();
    expect(sent.at(-1)?.[2]).toEqual({ target_region: "ap-south-1" });
  });

  it("starts one again by itself when the service puts it back from the queue", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      list = [listed("QUEUED")];
      answers = [{ status: "PENDING" }];
      setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
      mount(<App config={config} signInError={null} />);
      for (let i = 0; i < 5; i += 1) await act(async () => void (await vi.advanceTimersByTimeAsync(3_000)));
      expect(sent[1]).toEqual(["POST", `/${ID}/start`, {}]);
    } finally {
      vi.useRealTimers();
    }
  });

  const messagesOf = (file: string): string[] => {
    const body = /^_?MESSAGES[^=\n]* = \{([\s\S]*?)^\}/m.exec(read(`${CORE}/${file}`))?.[1] ?? "";
    return [...body.matchAll(/^ {4}"(\w+)":/gm)].map((match) => match[1] ?? "");
  };
  it("explains every code of the reader in words, also when the kind is not known", async () => {
    const codes = [...messagesOf("inventory_checks.py"), ...messagesOf("azure_inventory.py"), "result_too_large"];
    expect(codes).toContain("unknown_resource");
    for (const known of [true, false]) {
      listFails = !known;
      list = [listed("INVALID")];
      for (const code of codes) {
        answers = [{ status: "INVALID", errors: [`file:${code}`] }];
        const card = (await open(`/assessments/${ID}`)).querySelector(".status-card")?.textContent ?? "";
        expect(card).not.toContain(code);
        expect(card, code).toMatch(/file |estate/);
        expect(card).not.toMatch(/10 MiB|This account/);
        if (known) expect(card).not.toContain("migrateiq-aws-inventory.json");
      }
    }
  });
});
