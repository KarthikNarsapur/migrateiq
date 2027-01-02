/** Google Cloud to AWS: the contract of docs/gcp-assessment-api.md, the start page, the upload, the results and their words. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { parseHistory, parseState, UnexpectedResponseError } from "../src/api/assessments";
import { parseGcpEstate } from "../src/api/gcpEstate";
import { clearSession, setSession } from "../src/auth/tokenStore";
import * as azureWords from "../src/components/azureWords";
import { MADE_SMALLER, SIZE_TODAY } from "../src/components/estateWords";
import { GcpResultsView } from "../src/components/GcpResultsView";
import * as words from "../src/components/gcpWords";
import { checkFile, MAX_ESTATE_JSON_BYTES, SCRIPT_FILE_TYPES } from "../src/upload/guard";
import answers from "./gcpAnswers.json";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const config = testConfig();
const API = `${config.apiBaseUrl}/assessments`;
const ID = "3f0c1f5e-6f0e-4a53-9f0f-2f6f4c1f7a10";
const HOSTILE = "<img src=x onerror=alert(1)>";
const NEW_CODE = "a_code_from_the_future";
const read = (name: string) => readFileSync(resolve(import.meta.dirname, "../..", name), "utf8");
const SCRIPT = read("collector/migrateiq_collect_gcp.py");
const GUIDE = read("docs/gcp-collector.md").replace(/\s+/g, " ").replaceAll("**", "");
const CONTRACT = read("docs/gcp-assessment-api.md");
const CORE = "backend/src/migrateiq/core";

type Json = Record<string, unknown>;
const ANSWERS: Readonly<Record<string, unknown>> = answers;

/** The example of the contract. A new one each time. */
const example = (): Json => JSON.parse(/```json\n([\s\S]*?)\n```/.exec(CONTRACT)?.[1] ?? "") as Json;
const gcp = (over: Json = {}): Json => ({ ...(example().gcp as Json), ...over });
const move = (over: Json = {}): Json => ({ ...(gcp().move as Json), ...over });
const items = move().items as Json[];
const item = (over: Json = {}): Json => ({ ...items[0], ...over });
const COMPARISON = move().comparison as Json;
const TOTAL = (move().totals as Json[])[0] ?? {};
const COMMITMENT = (move().commitments as Json[])[0] ?? {};
const PROJECT = (gcp().projects as Json[])[0] ?? {};
const BILL = (gcp().billing_accounts as Json[])[0] ?? {};
const COST = (gcp().cost as Json[])[0] ?? {};
const body = (over: Json = {}, top: Json = {}): Json => ({ ...example(), gcp: gcp(over), ...top });
const NO_SAVING = { items: 0, saving_on_demand: null, saving_savings_plan: null };

/** A file without a bill: sizes and AWS prices only. */
const withoutBill = (over: Json = {}, estate: Json = {}): Json => ({
  month: null,
  cost: [],
  billing_accounts: [{ key: "b1", cost_status: "no_export", warnings: [], other_projects: null }],
  move: move({
    totals: [],
    comparison: { ...COMPARISON, ...NO_SAVING, today_usd: "0.00", low_confidence_usd: "0.00", no_saving: "no_bill" },
    items: items.map((one) => ({ ...one, currency: null, today: null, today_usd: null, reasons: ["no_cost"] })),
    not_analysed: [],
    other_costs: [],
    counted: [],
    ...over,
  }),
  ...estate,
});

let root: Root | null = null;
let container: HTMLElement | null = null;
function unmount(): void {
  act(() => root?.unmount());
  container?.remove();
  root = null;
}
function mount(element: React.ReactNode): HTMLElement {
  unmount();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(element));
  return container;
}
afterEach(() => {
  unmount();
  clearSession();
  window.history.replaceState(null, "", "/");
});

function results(over: Json = {}, top: Json = {}): HTMLElement {
  const estate = parseGcpEstate(body(over, top));
  if (estate === null) throw new Error("not the contract");
  return mount(<GcpResultsView config={config} assessmentId={ID} estate={estate} />);
}
const section = (view: HTMLElement, heading: string) => view.querySelector(`[aria-labelledby=${heading}]`)?.textContent ?? "";
const rows = (view: HTMLElement, label: string) =>
  [...view.querySelectorAll(`table[aria-label="${label}"] tbody tr`)].map((row) =>
    [...row.children].map((cell) => (cell.querySelector(".cell-value") ?? cell).textContent),
  );
const panel = (view: HTMLElement, title: string) =>
  [...view.querySelectorAll(".panel")].find((one) => one.querySelector("h3")?.textContent === title)?.textContent ?? "";
const ITEMS = "Google Cloud resources and what replaces them";
const LIMITS = "What the saving does not show";
const COMMITMENTS = "Commitments that you still pay";

describe("the completed body", () => {
  it("is accepted as the contract gives it", () => {
    expect(parseState(example())).toMatchObject({
      status: "COMPLETED",
      result: {
        kind: "gcp_estate",
        reports: true,
        targetRegion: "ap-south-1",
        subscriptions: [{ key: "p1", name: "Web shop", costStatus: "available", warnings: ["unknown_credit"] }],
        move: { azurePricesAsOf: null, comparison: { savingOnDemand: "35.24" }, data: { blobsGb: "100.00" } },
      },
    });
  });

  it("is accepted without a bill, without a move and with new codes", () => {
    expect(parseGcpEstate(body(withoutBill()))).toMatchObject({ month: null, cost: [] });
    expect(parseGcpEstate(body({ ...withoutBill(), move: null, move_unavailable: "no_resources" }))).toMatchObject({ move: null });
    expect(parseGcpEstate(body({ billing_accounts: [BILL, { ...BILL, key: "b2", cost_status: NEW_CODE }] }))).not.toBeNull();
    const lost = { projects: [{ ...PROJECT, billing_account: null, unread: ["billing_account"] }] };
    expect(parseGcpEstate(body(lost))?.subscriptions[0]?.costStatus).toBe("billing_account_not_read");
  });

  const without = (from: Json, key: string): Json => Object.fromEntries(Object.entries(from).filter(([name]) => name !== key));
  const each = (from: Json, name: string, put: (value: Json) => Json): Array<[string, unknown]> =>
    Object.keys(from).map((key) => [`no ${name}.${key}`, body(put(without(from, key)))]);
  it.each<[string, unknown]>([
    ["no gcp", without(example(), "gcp")],
    ["a list", { ...example(), gcp: [] }],
    ...Object.keys(gcp()).map((key): [string, unknown] => [`no ${key}`, { ...example(), gcp: without(gcp(), key) }]),
    ...each(PROJECT, "project", (one) => ({ projects: [one] })),
    ...each(BILL, "billing account", (one) => ({ billing_accounts: [one] })),
    ...each(COST, "cost", (one) => ({ cost: [one] })),
    ...each(gcp().counts as Json, "counts", (counts) => ({ counts })),
    ...each(move(), "move", (one) => ({ move: one })),
    ...each(item(), "item", (one) => ({ move: move({ items: [one] }) })),
    ...each(COMPARISON, "comparison", (comparison) => ({ move: move({ comparison }) })),
    ...each(COMMITMENT, "commitment", (one) => ({ move: move({ commitments: [one] }) })),
    ...each(move().data as Json, "data", (data) => ({ move: move({ data }) })),
    ["customer_presentable false", body({}, { customer_presentable: false })],
    ["customer_presentable as a text", body({}, { customer_presentable: "true" })],
    ["complete with unread parts", body({ complete: true })],
    ["a cost without its month", body({ month: null })],
    ["a month without a cost", body({ cost: [] })],
    ["a bill with a cost but no month", body({ ...withoutBill(), billing_accounts: [BILL] })],
    ["amounts with neither a month nor the date of prices", body({ month: null, cost: [], billing_accounts: withoutBill().billing_accounts })],
    ["a total without a bill", body(withoutBill({ totals: move().totals }))],
    ["a cost of an item without a bill", body(withoutBill({ items: [item()], items_count: 1 }))],
    ["a saving without a bill", body(withoutBill({ comparison: COMPARISON }))],
    ["a cost by service without a bill", body(withoutBill({ not_analysed: move().not_analysed }))],
    ["a date of Google prices, which do not exist yet", body(withoutBill({ gcp_prices_as_of: "2026-12-28" }))],
    ["no date of AWS prices", body({ move: move({ prices_as_of: null }) })],
    ["a project of a billing account that is not there", body({ projects: [{ ...PROJECT, billing_account: "b9" }] })],
    ["a cost without whether it is for other projects too", body({ billing_accounts: [{ ...BILL, other_projects: null }] })],
    ["money as a number", body({ cost: [{ ...COST, total: 21400 }] })],
    ["a move and a reason for none", body({ move_unavailable: "no_resources" })],
    ["neither a move nor a reason", body({ move: null })],
    ["a saving and a reason for none", body({ move: move({ comparison: { ...COMPARISON, no_saving: "no_usd" } }) })],
    ["a saving without a total", body({ move: move({ totals: [] }) })],
    ["a saving and no compared share", body({ move: move({ totals: [{ ...TOTAL, compared_share: null }] }) })],
    ["a saving and a compared share that is too small for one", body({ move: move({ totals: [{ ...TOTAL, compared_share: "0.10" }] }) })],
    ["a saving of no items", body({ move: move({ comparison: { ...COMPARISON, items: 0 } }) })],
    ["a saving without the cost on AWS", body({ move: move({ comparison: { ...COMPARISON, aws_on_demand: null } }) })],
    ["a saving and totals in a currency of no bill", body({ move: move({ totals: [{ ...TOTAL, currency: "EUR" }] }) })],
    ["a saving and a bill without its total", body({ cost: [COST, { ...COST, currency: "EUR" }] })],
    ["a saving from a bill without single resources", body({ billing_accounts: [{ ...BILL, cost_status: "standard_only" }] })],
    ["a saving from a bill that was not read", body({ billing_accounts: [{ ...BILL, cost_status: "denied" }] })],
    ["two billing accounts with one key", body({ billing_accounts: [BILL, { ...BILL, cost_status: "denied", other_projects: null }] })],
    ["an end that is no time", body({ move: move({ commitments: [{ ...COMMITMENT, ends_at: "soon" }] }) })],
    ["a negative size", body({ move: move({ commitments: [{ ...COMMITMENT, memory_gib: -1 }] }) })],
    ["over 500 items", body({ move: move({ items: Array.from({ length: 501 }, () => item()), items_count: 501 }) })],
    ["more items than it counts", body({ move: move({ items_count: 0 }) })],
  ])("is refused with %s", (_label, value) => {
    expect(() => parseState(value)).toThrow(UnexpectedResponseError);
  });

  it("is accepted with a saving when one of two currencies has a small compared share", () => {
    // The rule of 80 percent counts all currencies together (`compare` in core/estate_move.py).
    const two = body({
      cost: [COST, { ...COST, currency: "EUR" }],
      move: move({ totals: [TOTAL, { ...TOTAL, currency: "EUR", compared_share: "0.10" }] }),
    });
    expect(parseGcpEstate(two)?.move?.comparison.savingOnDemand).toBe("35.24");
  });

  it("is never taken for another kind", () => {
    for (const kind of ["azure_estate", "aws_account", "gcp"]) {
      expect(() => parseState({ ...example(), kind })).toThrow(UnexpectedResponseError);
    }
  });
});

describe("the answers that the API really gives", () => {
  // Written and checked by backend/tests/test_gcp_page_answers.py.
  const shown = (name: string): HTMLElement => {
    expect(parseState(ANSWERS[name])).toMatchObject({ status: "COMPLETED", result: { kind: "gcp_estate" } });
    const estate = parseGcpEstate(ANSWERS[name] as Json);
    if (estate === null) throw new Error(name);
    return mount(<GcpResultsView config={config} assessmentId={ID} estate={estate} />);
  };
  const codes = [words.REASON, words.NOTE, words.NO_SAVING, words.UNREAD, words.WARNING, words.COST_STATUS, words.OTHER_COST, words.NOT_PRICED]
    .flatMap((map) => Object.keys(map))
    .filter((code) => code.includes("_"));

  it.each(Object.keys(ANSWERS))("%s: is accepted, and shown without a code or a neutral word", (name) => {
    const text = shown(name).textContent ?? "";
    for (const code of codes) expect(text).not.toContain(code);
    expect(text).not.toMatch(/cannot name yet|another reason|Type not known|undefined|NaN/);
  });

  it("has the total, the saving and its limits", () => {
    const view = shown("complete");
    expect(section(view, "today-heading")).toContain("USD 605.01");
    expect(section(view, "comparison-heading")).toContain("USD 371.28 a month");
    expect(panel(view, LIMITS)).toContain("One-time credits of USD 100.00");
    expect(panel(view, LIMITS)).toContain("Tax, USD 90.00 on your last bill");
    expect(rows(view, COMMITMENTS)).toHaveLength(1);
  });

  it.each(["no_bill", "denied", "standard_export", "first_days_of_the_month", "nothing_to_move", "no_prices"])(
    "%s: states no saving",
    (name) => {
      expect(shown(name).textContent).not.toContain("Possible saving");
    },
  );

  it("says at the total that a large bill was not read in full", () => {
    const today = section(shown("large_bill"), "today-heading");
    for (const code of ["late_costs_missing", "small_costs_merged"]) expect(today).toContain(words.WARNING[code]);
  });

  it("says to run the script again when it was run in the first days of a month", () => {
    const view = shown("first_days_of_the_month");
    expect(panel(view, "What else to know")).toContain("Run the script again after the 5th of the month");
    expect(rows(view, "Not compared, and why").flat()).toContain(words.REASON.discount_not_final);
  });
});

describe("the results", () => {
  it("come in the order of the other clouds, with the preview label first", () => {
    const view = results();
    expect(view.querySelector(".preview-badge")?.textContent).toBe("Preview");
    expect(view.textContent).toContain("The figures have not yet been checked against a real Google Cloud bill.");
    expect([...view.querySelectorAll("h2")].map((h) => h.textContent)).toEqual([
      "Results",
      "What you pay today",
      "Comparison with AWS",
      "What is not in the comparison",
      "Every item",
      "What was read",
      "What else a move needs",
    ]);
    expect(view.textContent).toContain("Google Cloud estate Production");
    expect(view.textContent).toContain("it changes nothing in your projects");
    expect(view.textContent).not.toMatch(/azure|microsoft|subscription/i);
  });

  it("give the total in the customer's currency and the comparison in USD", () => {
    const view = results();
    const today = section(view, "today-heading");
    expect(today).toContain("Google Cloud cost in INR, November 2026INR 21,400.00");
    expect(today).toContain("Without tax, and one-time credits are not taken off");
    expect(rows(view, "Also on the bill, but not in the cost above")).toEqual([
      ["One-time credits, such as those of a free trial", "INR -1,000.00"],
      ["Tax", "INR 3,672.00"],
    ]);
    const comparison = section(view, "comparison-heading");
    expect(comparison).toContain("Possible saving, on demandUSD 35.24 a month");
    expect(comparison).toContain("On Google Cloud, last monthUSD 188.24");
    expect(comparison).toContain("Compares 80% of the cost of all items and of commitment fees that belong to none of them, in INR");
  });

  it("have what limits the saving right after it", () => {
    const view = results();
    const limits = panel(view, LIMITS);
    expect(limits).not.toBe("");
    expect(section(view, "comparison-heading")).toContain(limits);
    for (const text of [
      "The script could not read everything",
      "You have 1 commitment for machines or licences.",
      words.COMMITMENTS,
      "2 of 3 items are not compared. The next part says why.",
      "One-time credits of INR 1,000.00 lowered your last bill. We did not take them off, because they end.",
      "Tax, INR 3,672.00 on your last bill, is not in the cost of today and not in the AWS prices.",
      "Google can charge for sending your data out, here up to 200.00 GB.",
      "Google waives it only for a customer who leaves Google Cloud, and only on request.",
    ]) {
      expect(limits).toContain(text);
    }
    expect(rows(view, COMMITMENTS)).toEqual([["n2-three-yearsWeb shop, asia-south1", "Machines4 vCPUs, 16 GiB of memory", "3 years", "1 March 2028Running"]]);
  });

  it("say of a commitment what is not known, and that it renews by itself", () => {
    const commitments = [
      { ...COMMITMENT, months: null, ends_at: null, category: NEW_CODE, state: "not_yet_active", vcpus: 0, memory_gib: 0 },
      { ...COMMITMENT, months: 12, auto_renew: true, category: "licence", licences: 1, vcpus: 1, memory_gib: 7.5, gpus: 2, local_ssd_gib: 375 },
    ];
    const view = results({ move: move({ commitments, spend_based_commitments: true }) });
    const found = rows(view, COMMITMENTS);
    expect(found[0]?.slice(1)).toEqual([words.OTHER_COMMITMENT, "Not known", "Not knownHas not started yet"]);
    expect(found[1]?.slice(1)).toEqual([
      "Licences1 vCPU, 7.5 GiB of memory, 2 GPUs or TPUs, 375 GB of Local SSD, 1 licence",
      "1 year",
      "1 March 2028RunningIt is set to renew by itself then.",
    ]);
    expect(panel(view, LIMITS)).toContain("You have 2 commitments");
    expect(panel(view, LIMITS)).toContain(words.SPEND_BASED_COMMITMENTS);
  });

  it.each([
    ["active", "Running"],
    ["not_yet_active", "Has not started yet"],
    ["creating", "Is being created"],
    [NEW_CODE, "State not known"],
  ])("have words for the state of a commitment: %s", (state, text) => {
    const view = results({ move: move({ commitments: [{ ...COMMITMENT, state }] }) });
    expect(rows(view, COMMITMENTS)[0]?.[3]).toBe(`1 March 2028${text}`);
  });

  it("say that commitments could not be read, and that their fees can go on", () => {
    const unread = (names: string[], over: Json = {}) =>
      results({ projects: [{ ...PROJECT, unread: names }], ...over });
    const text = "The script could not read the running commitments of 1 project. Google bills a commitment until it ends, so their fees can go on after a move.";
    expect(panel(unread(["commitments"], { move: move({ commitments: [] }) }), LIMITS)).toContain(text);
    expect(panel(unread(["commitments"], withoutBill()), "What else to know")).toContain(text);
    expect(panel(unread(["spanner"]), LIMITS)).not.toContain("running commitments");
  });

  it("say beside the saving that the bill was not final", () => {
    const early = { ...BILL, warnings: ["month_not_final"] };
    for (const billing_accounts of [[early], [BILL, { ...early, key: "b2" }]]) {
      expect(panel(results({ billing_accounts }), LIMITS)).toContain(words.WARNING.month_not_final);
    }
    expect(panel(results(), LIMITS)).not.toContain(words.WARNING.month_not_final);
  });

  it("leave out what there is nothing of", () => {
    const view = results({
      complete: true,
      projects: [{ ...PROJECT, unread: [] }],
      cost: [{ ...COST, not_in_total: [] }],
      move: move({
        commitments: [],
        items: [item()],
        items_count: 1,
        counted: [],
        not_compared: [],
        data: { disks_gb: "0.00", databases_gb: "0.00", buckets_gb: "0.00", total_gb: "0.00", unknown_sizes: 0 },
      }),
    });
    expect(panel(view, LIMITS)).toBe(
      `${LIMITS}Tax is not in the cost of today and not in the AWS prices.Google can charge for sending your data out. That is not in any figure here. Google waives it only for a customer who leaves Google Cloud, and only on request.`,
    );
    expect(view.textContent).not.toMatch(/Also on the bill|Only named in the bill|incomplete/);
  });

  it("say what is not compared and why, and what is only on the bill", () => {
    const view = results({
      move: move({
        not_compared: [
          { kind: "sql_instances", reason: "stopped", items: 2 },
          { kind: "servers", reason: "discount_not_final", items: 1 },
        ],
      }),
    });
    expect(rows(view, "Not compared, and why")).toEqual([
      ["2 Cloud SQL instances", words.REASON.stopped],
      ["1 server", words.REASON.discount_not_final],
    ]);
    expect(panel(view, LIMITS)).toContain("Run the script again after the 5th of the month");
    expect(rows(view, "Not analysed")).toEqual([
      ["Cloud Run", "INR 500.00"],
      [words.OTHER_COST.commitment_fees_unused, "INR 900.00"],
    ]);
    expect(rows(view, "Only named in the bill")).toEqual([["Cloud Run", "3"]]);
    expect(section(view, "outside-heading")).toContain("This is the total from above.");
  });

  it("list each item with its project, target, both costs, reasons and notes", () => {
    const found = rows(results(), ITEMS);
    expect(found[0]).toEqual([
      "web-1Server, asia-south1Web shop, asia-south1-a",
      "INR 16,000.00USD 188.24",
      "m7i.xlargeAmazon EC2",
      "USD 153.00USD 110.00 with a Savings Plan",
      `ComparedThe AWS price has low confidence.${words.NOTE.commitment_fee_spread}`,
    ]);
    const spanner = item({ kind: "spanner_instances", target: null, aws_on_demand: null, aws_savings_plan: null, reasons: ["application_change"] });
    expect(rows(results({ move: move({ items: [spanner], items_count: 1 }) }), ITEMS)[0]?.[2]).toBe("No match");
  });

  it("say beside the saving how many servers were made smaller, and what the bill does not show", () => {
    const said = (made_smaller?: number, comparison: object = COMPARISON): string =>
      section(results({ move: move({ made_smaller, comparison }) }), "comparison-heading");
    expect(said(1)).toContain(`1 server gets${MADE_SMALLER}`);
    expect(said(1200)).toContain(`1,200 servers get${MADE_SMALLER}`);
    expect(said(0)).not.toContain(MADE_SMALLER);
    expect(said(0)).toContain(SIZE_TODAY);
    const none = { ...COMPARISON, saving_on_demand: null, saving_savings_plan: null, no_saving: "share_too_small" };
    expect(said(1, none)).toContain(MADE_SMALLER);
    expect(said(1, none)).not.toContain(SIZE_TODAY);
  });

  it("say it when a discount is still missing, and what the AWS disk and storage class lack", () => {
    const late = item({ reasons: ["discount_not_final"], notes: ["lower_performance", "minimum_object_size", "performance_not_included"] });
    const said = rows(results({ move: move({ items: [late], items_count: 1 }) }), ITEMS)[0]?.[4] ?? "";
    expect(said).toContain("Google can still add its sustained use discount");
    expect(said).toContain("gp3 at its limit");
    expect(said).toContain("at least 128 KB");
    expect(said).toContain("125 MiB/s");
    expect(words.NO_SAVING.share_too_small).toContain("Commitment fees that we cannot give to a resource");
  });

  it("without a bill, have sizes and AWS prices, no cost and no saving", () => {
    const view = results(withoutBill());
    expect(section(view, "today-heading")).toContain(`Your cost on Google Cloud is not known. ${words.COST_STATUS.no_export}`);
    expect(section(view, "comparison-heading")).toContain(`We state no saving. ${words.NO_SAVING.no_bill}`);
    expect(panel(view, "What else to know")).toContain("You have 1 commitment");
    expect(panel(view, "What else to know")).not.toMatch(/saving|cost of today/);
    expect(rows(view, ITEMS)[0]?.slice(1, 4)).toEqual(["Not known", "m7i.xlargeAmazon EC2", "USD 153.00USD 110.00 with a Savings Plan"]);
    expect(view.textContent).not.toMatch(/INR|Possible saving|188\.24|list price of/);
  });

  it.each(["no_bill", "bill_without_resources", "bill_incomplete", "nothing_compared", "no_usd", "share_too_small", NEW_CODE])(
    "state no saving and say why: %s",
    (code) => {
      const view = results({ move: move({ comparison: { ...COMPARISON, ...NO_SAVING, no_saving: code } }) });
      expect(section(view, "comparison-heading")).toContain(`We state no saving. ${words.NO_SAVING[code] ?? "There is another reason"}`);
      expect(view.querySelector("[aria-labelledby=comparison-heading] .tile")).toBeNull();
      expect(view.textContent).not.toContain(NEW_CODE);
    },
  );

  it.each(["prices_unavailable", "no_resources", "calculation_failed", NEW_CODE])("say why there is no comparison: %s", (code) => {
    const view = results({ move: null, move_unavailable: code });
    expect(section(view, "comparison-heading")).toContain(words.MOVE_UNAVAILABLE[code] ?? "There is another reason");
    expect(view.textContent).toContain("INR 21,400.00");
    expect(view.textContent).not.toContain(NEW_CODE);
  });

  it("say of each project what is missing, and of bills of no project too", () => {
    const view = results({
      projects: [
        PROJECT,
        { key: "p2", name: "Tools", billing_account: "b2", unread: [] },
        { key: "p3", name: "Lost", billing_account: null, unread: ["billing_account"] },
      ],
      billing_accounts: [
        { ...BILL, other_projects: true },
        { key: "b2", cost_status: "standard_only", warnings: [], other_projects: false },
        { key: "b3", cost_status: "denied", warnings: [], other_projects: null },
      ],
    });
    const found = rows(view, "Projects");
    expect(found.map(([name]) => name)).toEqual(["Web shop", "Tools", "Lost"]);
    expect(found[0]?.at(-1)).toContain(words.WARNING.unknown_credit);
    expect(found[1]?.at(-1)).toContain(words.COST_STATUS.standard_only);
    expect(found[2]?.at(-1)).toBe("The script could not read which billing account pays for this project.");
    const today = section(view, "today-heading");
    expect(today).toContain("The cost of 1 project is not known and not in here.");
    expect(today).toContain(words.OTHER_PROJECTS);
    expect(today).toContain(`For a billing account that none of these projects uses now: ${words.COST_STATUS.denied}`);
  });

  it("never say that there is none of what could not be read", () => {
    const zero = { disks_gb: "0.00", databases_gb: "0.00", buckets_gb: "0.00", total_gb: "0.00", unknown_sizes: 0 };
    const view = results({ projects: [{ ...PROJECT, unread: ["alloydb", "storage_used"] }], move: move({ data: zero }) });
    expect(section(view, "subscriptions-heading")).toContain("AlloyDB clustersNot knownAlloyDB instancesNot knownSpanner instances0");
    expect(section(view, "rest-heading")).toContain("Disks0.00 GBDatabasesNot knownBucketsNot knownTotalNot known");
  });

  it("show every text of the file as text", () => {
    const view = results({
      label: HOSTILE,
      projects: [{ ...PROJECT, name: HOSTILE }],
      cost: [{ ...COST, by_service: [{ name: HOSTILE, amount: "1.00" }] }],
      move: move({
        items: [item({ id: `p1/${HOSTILE}/${HOSTILE}`, region: HOSTILE, target: HOSTILE, resources: [HOSTILE, HOSTILE], resources_count: 2 })],
        not_analysed: [{ currency: "INR", category: HOSTILE, amount: "1.00" }],
        counted: [{ service: HOSTILE, count: 1 }],
        commitments: [{ ...COMMITMENT, id: `p1/${HOSTILE}/${HOSTILE}`, region: HOSTILE }],
      }),
    });
    expect(view.querySelector("img")).toBeNull();
    expect(view.textContent).toContain(HOSTILE);
  });

  it("never show a code that is not known", () => {
    const view = results({
      projects: [{ ...PROJECT, unread: [NEW_CODE] }, { ...PROJECT, key: "p2", billing_account: "b3" }],
      billing_accounts: [
        { ...BILL, warnings: [NEW_CODE] },
        { ...BILL, key: "b3", cost_status: NEW_CODE },
        { key: "b2", cost_status: NEW_CODE, warnings: [NEW_CODE], other_projects: null },
      ],
      cost: [{ ...COST, not_in_total: [{ code: NEW_CODE, amount: "1.00" }] }],
      move: move({
        items: [item({ kind: NEW_CODE, reasons: [NEW_CODE], notes: [NEW_CODE], confidence: NEW_CODE }), item({ kind: "constructor" })],
        items_count: 2,
        commitments: [{ ...COMMITMENT, category: NEW_CODE, state: NEW_CODE, type: NEW_CODE }],
        not_compared: [{ kind: NEW_CODE, reason: NEW_CODE, items: 2 }],
        other_costs: [{ currency: "INR", code: NEW_CODE, amount: "1.00" }],
        not_priced: [NEW_CODE],
      }),
    });
    expect(view.textContent).not.toContain(NEW_CODE);
    expect(rows(view, "Not analysed").at(-1)).toEqual([words.OTHER_OTHER_COST, "INR 1.00"]);
  });

  it.each([[undefined], [false], ["true"]])("offer no download when reports is %j", (reports) => {
    expect(results({}, { reports }).textContent).not.toContain("Download");
  });
});

/** The values of an enum of the backend. */
function codesOf(name: string): string[] {
  const text = new RegExp(`^class ${name}\\(StrEnum\\):\\n([\\s\\S]*?)\\n\\n\\n`, "m").exec(read(`${CORE}/gcp_move.py`))?.[1] ?? "";
  return [...text.matchAll(/^ {4}[A-Z0-9_]+ = "(\w+)"/gm)].map((match) => match[1] ?? "");
}
const strings = (text = "") => [...text.matchAll(/"(\w+)"/g)].map((match) => match[1] ?? "");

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
    ["OtherCost", { ...words.BESIDE, ...words.OTHER_COST }],
  ])("cover every code of %s", (name, map) => covers(map, codesOf(name)));

  it("cover what is not priced, the unread parts, the warnings, the cost statuses and the reasons for no comparison", () => {
    // Azure's list is tied to the calculation in azure.test.tsx; only the last entry differs.
    covers(words.NOT_PRICED, [
      ...Object.keys(azureWords.NOT_PRICED).filter((code) => code !== "data_out_of_azure" && code !== "both_sides_at_the_same_time"),
      ...codesOf("AlsoNotPriced"),
    ]);
    const reader = read(`${CORE}/gcp_inventory.py`);
    covers(words.UNREAD, strings(/^PARTS = frozenset\(([\s\S]*?)^\)/m.exec(reader)?.[1]));
    covers(words.WARNING, [...reader.matchAll(/^WARNING_\w+ = "(\w+)"/gm)].map((match) => match[1] ?? ""));
    covers(words.COST_STATUS, strings(/^WITH_LINES = .*\nWITHOUT_LINES = .*$/m.exec(reader)?.[0]));
    const table = CONTRACT.split("`move` is null with a code")[1] ?? "";
    covers(words.MOVE_UNAVAILABLE, [...table.matchAll(/^\| `(\w+)` \|/gm)].map((match) => match[1] ?? ""));
    covers(words.COMMITMENT, ["machine", "licence", "unknown"]);
  });

  it("are those of the reports", () => {
    const tables = [...read(`${CORE}/gcp_words.py`).matchAll(/^([A-Z_]+) = \{\n([\s\S]*?)^\}/gm)].map(([, name = "", text = ""]) => {
      const entries = text.split(/^ {4}(?="\w+": )/m).slice(1).map((entry) => {
        const [key = "", ...texts] = [...entry.replace(/^\s*#.*$/gm, "").matchAll(/"([^"\n]*)"/g)].map((match) => match[1] ?? "");
        return [key, name === "KIND" ? texts : texts.join("")] as const;
      });
      return [name, Object.fromEntries(entries)] as const;
    });
    // The page says the confidence in its own way.
    const theirs = Object.fromEntries(tables.filter(([name]) => name !== "CONFIDENCE"));
    expect(Object.fromEntries(Object.entries(words).filter(([, value]) => typeof value === "object" && !Array.isArray(value)))).toEqual(theirs);
  });
});

describe("the file", () => {
  const file = (format: string, size = 100) => {
    const bytes = new TextEncoder().encode(`{"format": "migrateiq-${format}-inventory"`);
    return { name: "a.json", size, type: "application/json", slice: () => ({ arrayBuffer: () => Promise.resolve(bytes.buffer) }) };
  };
  it("of each script is accepted only by its own page, up to 20 MiB", async () => {
    await expect(checkFile(file("gcp", MAX_ESTATE_JSON_BYTES), SCRIPT_FILE_TYPES, "gcp")).resolves.toMatchObject({ ok: true });
    await expect(checkFile(file("gcp", MAX_ESTATE_JSON_BYTES + 1), SCRIPT_FILE_TYPES, "gcp")).resolves.toEqual({ ok: false, reason: "too_large" });
    for (const cloud of ["aws", "azure"] as const) {
      await expect(checkFile(file("gcp"), SCRIPT_FILE_TYPES, cloud)).resolves.toEqual({ ok: false, reason: "gcp_script" });
      await expect(checkFile(file(cloud), SCRIPT_FILE_TYPES, "gcp")).resolves.toEqual({ ok: false, reason: "other_script" });
    }
    expect(read(`${CORE}/gcp_inventory.py`)).toMatch(/^MAX_BYTES = 20 \* 1024 \* 1024/m);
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
      if (url.startsWith(config.uploadOrigin)) return Promise.resolve(new Response(null, { status: 204 }));
      sent.push([init?.method ?? "", url.slice(API.length), typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : undefined]);
      if (url.endsWith("/upload-url")) {
        const fields = { key: "incoming/x", "Content-Type": "application/json", policy: fakePolicy() };
        return Promise.resolve(jsonResponse(200, { assessment_id: ID, upload: { url: `${config.uploadOrigin}/`, fields }, expires_in: 300 }));
      }
      const answer = answers.length > 1 ? answers.shift() : answers[0];
      return Promise.resolve(answer instanceof Response ? answer.clone() : jsonResponse(200, answer));
    });
  });

  async function open(address = "/gcp-to-aws"): Promise<HTMLElement> {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
    window.history.replaceState(null, "", address);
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
  const FILE = new File(['{"format":"migrateiq-gcp-inventory"}'], "migrateiq-gcp-inventory.json", { type: "application/json" });
  const listed = (status: string, over: Json = {}): Json => ({
    assessment_id: ID,
    file_name: FILE.name,
    created_at: new Date().toISOString().replace(/\.\d+Z/, "Z"),
    status,
    servers_total: null,
    connected: false,
    kind: "gcp_estate",
    ...over,
  });

  it("asks for the billing export first, then gives the roles, the script with its checksum and the upload", async () => {
    const view = await open();
    expect(view.querySelector("h1")?.textContent).toBe("GCP to AWS");
    expect(view.querySelector(".start-hero")?.textContent).toContain("Preview");
    expect([...view.querySelectorAll(".aws-steps h3")].map((h) => h.textContent)).toEqual([
      "Step 1: Switch on the detailed billing export",
      "Step 2: Check your roles",
      "Step 3: Download the script",
      "Step 4: Run it in Google Cloud Shell",
      "Step 5: Download the result",
      "Step 6: Upload it here",
    ]);
    const link = view.querySelector("a[download]");
    expect(link?.getAttribute("download")).toBe("migrateiq_collect_gcp.py");
    expect(link?.getAttribute("href")).toMatch(/^\/assets\/migrateiq_collect_gcp\.py\?v=[0-9a-f]{16}$/);
    expect([...view.querySelectorAll(".command code")].some((code) => /^[0-9a-f]{64}$/.test(code.textContent ?? ""))).toBe(true);
    const copy = view.querySelector("main")?.textContent ?? "";
    for (const text of [
      "Google shows what each server and disk costs only in this export.",
      "As the data location, select the multi-region EU or US.",
      "switch on Detailed usage cost with that project and dataset",
      "In a single region, such as Mumbai, the export starts on the day you switch it on",
      "Billing Account Costs Manager or Billing Account Administrator on the billing account, and BigQuery User on the project with the dataset",
      "They can read, and change nothing:",
      "you also need BigQuery Data Viewer on the dataset with the export, and BigQuery Job User on the project of that dataset or on one of the first projects that the script lists.",
      "It sends nothing to us or anyone else, only its questions to Google.",
      "It is normally within the 1 TiB that Google lets you read free of charge each month.",
      "The script shows first how much it will read.",
      "It reads at most 100 GiB for each billing account. Above the free amount, that costs at most 0.61 USD (US price, December 2026).",
      "If it needs more than 1 TiB in one run, it asks you first.",
      "With that role on the table alone, the script cannot find the table.",
      "The costs are those of the last full month",
      "The names of your projects, and which of them share a billing account",
      "Last month's cost from the billing export, by service, price item and resource, with credits and tax",
      "In a very large bill, the smallest costs are added up without their resource",
      "If the export is larger than 100 GiB, it reads only what Google loaded since one month before the month of the bill, and a few costs can be missing. If that is still too much, it does not read the bill, and says so.",
      "What it never reads",
      "What stays in names",
      "Project IDs and numbers, billing account IDs and e-mail addresses are replaced, also inside other names.",
      "All else in a name stays as you typed it: the names of projects, servers, disks, databases and buckets.",
      "the script still works, and you see sizes and AWS prices, but no saving",
      "Only with EU or US does Google fill in the month before.",
      "That can take up to five days.",
      "It changes no resource and no setting",
      "You will see it in your query history in BigQuery.",
      "BigQuery Job User",
      "BigQuery Data Viewer",
    ]) {
      expect(copy, text).toContain(text);
    }
    expect(copy).not.toMatch(/coming soon|connect an/i);
  });

  it("says of the script what the script and its guide say", async () => {
    const view = await open();
    const copy = view.querySelector("main")?.textContent ?? "";
    const commands = [...view.querySelectorAll(".command code")].map((code) => code.textContent ?? "");
    const run = "python3 -I migrateiq_collect_gcp.py --label Production";
    expect(commands.slice(0, 5)).toEqual([
      `${run} --billing-table PROJECT.DATASET.TABLE`,
      run,
      `${run} --project shop-prod --project shop-test`,
      `${run} --folder 123`,
      `${run} --organization 123`,
    ]);
    expect(GUIDE).toContain(run);
    for (const [option] of commands.slice(0, 5).join(" ").matchAll(/--[\w-]+/g)) expect(SCRIPT).toContain(`"${option}"`);
    expect(GUIDE).toContain(commands.at(-1));
    expect(copy).toContain(/^OUTPUT = "([^"]+)"$/m.exec(SCRIPT)?.[1] ?? "missing");
    // Every role of the guide's table, and the same words in the page and the guide.
    const roles = [...read("docs/gcp-collector.md").matchAll(/^\| ([A-Z][\w ]+?) \| .+ \| .*`[\w.]+`.* \|$/gm)].map((match) => match[1] ?? "");
    expect(roles).toHaveLength(7);
    for (const text of [
      ...roles,
      "Activate Cloud Shell",
      "More > Upload",
      "Authorize",
      "at most 500 projects",
      "5,000 servers",
      "after 40 minutes without a key press",
      "after 12 hours in any case",
      "ephemeral mode",
      "metadata, startup scripts, labels, tags, descriptions, IP addresses, service accounts",
      ".migrateiq-gcp-collector-cache",
      "0.50 USD",
      "35,000",
      "last 14 days",
    ]) {
      expect(copy, text).toContain(text);
      expect(GUIDE, text).toContain(text);
    }
    expect(SCRIPT).toMatch(/^CACHE_HOURS = 24$/m);
    expect(copy).toContain("For 24 hours, but not past the end of the month, it reads only what is missing.");
    expect(read(`${CORE}/gcp_inventory.py`)).toMatch(/^LAST_DAY_OF_CHANGES = 5$/m);
    expect(copy).toContain("Run it from day 6 of a month.");
  });

  // The page says that the script reads the bill. The script without that part must not be published with it.
  it("says what the script and its guide say about the bill", () => {
    expect(SCRIPT).toContain("bigquery.googleapis.com");
    expect(SCRIPT).toMatch(/^MAX_BYTES_BILLED = 100 \* GIB/m);
    expect(SCRIPT).toMatch(/^FREE_BYTES = 1024 \* GIB/m);
    // For a large export and a large bill.
    expect(SCRIPT).toMatch(/^RECENT_BILL = /m);
    expect(GUIDE).toContain("it reads only what Google loaded since one month before the month");
    expect(GUIDE).toContain("the smallest costs of resources are added up for each price item, without their resource");
    for (const text of ["100 GiB", "0.61 USD", "--billing-table PROJECT.DATASET.TABLE", "more than 1 TiB together", "need the role on the dataset"]) expect(GUIDE).toContain(text);
    for (const text of ["BigQuery Job User", "BigQuery Data Viewer"]) expect(GUIDE).toContain(text);
    expect(GUIDE).not.toContain("does not read costs");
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
    expect(alert(view)).toContain("migrateiq-gcp-inventory.json");
    pick(view, new File(['{"format":"migrateiq-azure-inventory"}'], "a.json", { type: "application/json" }));
    await press(view, "Upload and assess");
    expect(alert(view)).toContain("This is the file of our script for AWS or Azure.");
    expect(sent).toEqual([]);
  });

  it.each(["/aws-to-aws", "/azure-to-aws"])("%s sends a Google Cloud file to the right page", async (address) => {
    const view = await open(address);
    if (address === "/azure-to-aws") choose(region(view), "ap-south-1");
    pick(view, FILE);
    await press(view, "Upload and assess");
    expect(alert(view)).toBe("This is the file of our script for Google Cloud. Upload it under GCP to AWS.");
    expect(sent).toEqual([]);
  });

  it("uploads with its source, starts with the Region and shows the results under GCP to AWS", async () => {
    answers = [{ status: "COMPLETED", assessment_id: ID }, example()];
    const view = await open();
    choose(region(view), "eu-west-1");
    pick(view, FILE);
    await press(view, "Upload and assess");
    expect(sent).toEqual([
      ["POST", "/upload-url", { file_name: FILE.name, size: FILE.size, content_type: "application/json", source: "gcp" }],
      ["POST", `/${ID}/start`, { target_region: "eu-west-1" }],
      ["GET", `/${ID}`, undefined],
    ]);
    expect(view.querySelector(".back-link")?.getAttribute("href")).toBe("/gcp-to-aws/history");
    expect(view.querySelector("nav[aria-label=Main] [aria-current]")?.textContent).toBe("GCP to AWS");
    for (const format of ["PDF", "CSV"]) {
      await press(view, `Download ${format} report`);
      expect(sent.at(-1)).toEqual(["GET", `/${ID}/report/${format.toLowerCase()}`, undefined]);
    }
    await press(view, "New assessment");
    expect(window.location.pathname).toBe("/gcp-to-aws");
    expect(view.querySelector(".chosen-file")).toBeNull();
    expect(region(view).value).toBe("");
  });

  it("knows a Google Cloud result by itself when the list fails", async () => {
    listFails = true;
    answers = [example()];
    expect((await open(`/assessments/${ID}`)).querySelector(".back-link")?.textContent).toBe("Back to GCP to AWS history");
  });

  it("lists only its own assessments, and the others do not list them", async () => {
    const kinds = ["gcp_estate", "azure_estate", "aws_account", "servers"];
    list = kinds.map((kind, n) => listed("COMPLETED", { assessment_id: ID.replace("3f", `0${n}`), file_name: kind, kind }));
    expect(parseHistory({ window_days: 7, truncated: false, assessments: list }).skipped).toBe(0);
    for (const [n, address] of ["/gcp-to-aws/history", "/azure-to-aws/history", "/aws-to-aws/history", "/on-prem/history"].entries()) {
      const view = await open(address);
      expect([...view.querySelectorAll(".history-file")].map((cell) => cell.textContent)).toEqual([kinds[n]]);
    }
    list = [];
    expect((await open("/gcp-to-aws/history")).textContent).toContain("once you have started one for a Google Cloud estate");
  });

  it("starts one that was left waiting, and asks for a Region when the service has none", async () => {
    list = [listed("PENDING")];
    answers = [{ status: "PENDING" }];
    const view = await open(`/assessments/${ID}`);
    expect(view.querySelector("#resume-cost")).toBeNull();
    answers = [jsonResponse(400, { error: { correlation_id: "abcd-1234-efgh" } })];
    await press(view, "Start");
    expect(sent.at(-1)).toEqual(["POST", `/${ID}/start`, {}]);
    expect(alert(view)).toContain("has no AWS Region to move to");
    choose(region(view), "ap-south-1");
    answers = [{ status: "QUEUED" }];
    await press(view, "Start");
    expect(sent.at(-1)?.[2]).toEqual({ target_region: "ap-south-1" });
  });

  const messagesOf = (file: string): string[] =>
    [...(/^_?MESSAGES[^=\n]* = \{([\s\S]*?)^\}/m.exec(read(`${CORE}/${file}`))?.[1] ?? "").matchAll(/^ {4}"(\w+)":/gm)].map((match) => match[1] ?? "");
  it("explains every code of the reader in words, also when the kind is not known", async () => {
    const codes = [...messagesOf("inventory_checks.py"), ...messagesOf("gcp_inventory.py"), "result_too_large"];
    expect(codes).toContain("total_differs");
    for (const known of [true, false]) {
      listFails = !known;
      list = [listed("INVALID")];
      for (const code of codes) {
        answers = [{ status: "INVALID", errors: [`file:${code}`] }];
        const card = (await open(`/assessments/${ID}`)).querySelector(".status-card")?.textContent ?? "";
        expect(card).not.toContain(code);
        expect(card, code).toMatch(/file |estate/);
        expect(card).not.toMatch(/10 MiB|This account/);
        if (known) expect(card).not.toMatch(/migrateiq-(aws|azure)-inventory\.json/);
      }
    }
  });
});
