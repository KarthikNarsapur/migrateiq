/** Savings and moves in the results of an AWS account: the contract, each state, and the words. */
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { parseAwsAccount } from "../src/api/awsAccount";
import { AwsResultsView } from "../src/components/AwsResultsView";
import * as words from "../src/components/awsWords";
import { comparedWithToday, isHalfOrMore, shareOf } from "../src/components/format";
import { MOVE, SAVINGS } from "./awsAdvice.fixture";
import { choose, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type Json = Record<string, unknown>;
const HOSTILE = "<img src=x onerror=alert(1)>";
const NEW_CODE = "brand_new_code";

const aws = (over: Json = {}): Json => ({
  label: "Production",
  collected_at: "2026-12-22T10:00:00Z",
  complete: true,
  unread: [],
  counts: { servers: 0, disks: 0, databases: 0, buckets: 0, commitments: 0 },
  cost: { status: "no_data", month: null, currency: null, total: null, net_total: null, credits: null, by_service: [], by_region: [] },
  servers: [],
  servers_shown: 0,
  savings: SAVINGS,
  savings_unavailable: null,
  move: MOVE,
  move_unavailable: null,
  ...over,
});
const savings = (over: Json): Json => aws({ savings: { ...SAVINGS, ...over } });
const move = (over: Json): Json => aws({ move: { ...MOVE, ...over } });
const first = (from: Json, key: string): Json => (from[key] as Json[])[0] ?? {};

let root: Root | null = null;
let container: HTMLElement | null = null;
function unmount(): void {
  act(() => root?.unmount());
  container?.remove();
}
afterEach(unmount);

function show(value: Json): HTMLElement {
  const account = parseAwsAccount(value);
  if (account === null) throw new Error("not the contract");
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<AwsResultsView config={testConfig()} assessmentId="" account={account} />));
  return container;
}
const part = (view: HTMLElement, id: string) => view.querySelector(`[aria-labelledby=${id}]`) as HTMLElement;
const tile = (view: HTMLElement, title: string) =>
  [...view.querySelectorAll(".tile")].find((one) => one.querySelector("dt")?.textContent === title)?.textContent ?? "";
const rows = (view: HTMLElement, label: string) =>
  [...view.querySelectorAll(`table[aria-label="${label}"] tbody tr`)].map((row) =>
    [...row.children].map((cell) => (cell.querySelector(".cell-value") ?? cell).textContent ?? ""),
  );

const tabs = (view: HTMLElement) => [...view.querySelectorAll<HTMLElement>("[role=tab]")];
const openPanels = (view: HTMLElement) =>
  [...view.querySelectorAll<HTMLElement>("[role=tabpanel]")].filter((panel) => !panel.hidden).map((panel) => panel.id);
const key = (name: string, over: KeyboardEventInit = {}) =>
  act(() => void document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...over })));

describe("the tabs", () => {
  it("show one part at a time below the headline figures, by click and by key", () => {
    const view = show(aws());
    expect(tabs(view).map((tab) => tab.textContent)).toEqual(["Savings", "Move", "Your account"]);
    expect(openPanels(view)).toEqual(["savings-panel"]);
    for (const title of ["You could save, a month", "Estimate at the target, a month"]) {
      expect([...view.querySelectorAll("[role=tabpanel] dt")].map((dt) => dt.textContent)).not.toContain(title);
    }
    act(() => {
      tabs(view)[1]?.focus();
      tabs(view)[1]?.click();
    });
    expect(openPanels(view)).toEqual(["move-panel"]);
    key("ArrowRight");
    expect(openPanels(view)).toEqual(["account-panel"]);
    key("ArrowRight");
    expect(openPanels(view)).toEqual(["savings-panel"]);
    key("ArrowLeft");
    expect(document.activeElement?.id).toBe("account-tab");
    key("Home");
    expect(document.activeElement?.id).toBe("savings-tab");
    key("ArrowRight", { altKey: true });
    expect(document.activeElement?.id).toBe("savings-tab");
    key("End");
    expect(tabs(view).map((tab) => [tab.getAttribute("aria-selected"), tab.tabIndex])).toEqual([
      ["false", -1],
      ["false", -1],
      ["true", 0],
    ]);
    for (const tab of tabs(view)) {
      expect(view.querySelector(`#${tab.getAttribute("aria-controls")}`)?.getAttribute("aria-labelledby")).toBe(tab.id);
    }
  });
});

describe("a long list on a narrow screen", () => {
  it("starts with 5 blocks, shows all on request and goes on at the sixth", () => {
    const view = show(aws());
    const button = view.querySelector<HTMLButtonElement>(".show-all");
    expect(button?.textContent).toBe("Show all (7) of Suggestions");
    // Only the suggestions have more than five.
    expect(view.querySelectorAll(".stack-short")).toHaveLength(1);
    act(() => button?.click());
    expect(view.querySelector(".stack-short, .show-all")).toBeNull();
    expect(document.activeElement).toBe(view.querySelectorAll("table[aria-label=Suggestions] tbody tr")[5]);
  });

  it("has the same number in the CSS", () => {
    const read = (file: string) => readFileSync(resolve(import.meta.dirname, "../src/components", file), "utf8");
    const short = Number(/const SHORT = (\d+);/.exec(read("AwsParts.tsx"))?.[1]);
    expect(read("screens.css")).toContain(`nth-child(n + ${short + 1})`);
  });
});

describe("the contract", () => {
  it("accepts all parts, and codes that are not known", () => {
    expect(parseAwsAccount(aws())).toMatchObject({ savings: { saving: "1111.18" }, move: { targetRegion: "ap-southeast-1" } });
    expect(parseAwsAccount(savings({ limits: [NEW_CODE], no_plan: NEW_CODE }))).not.toBeNull();
  });

  it("takes a result without the four fields for an older one", () => {
    const old = Object.fromEntries(Object.entries(aws()).filter(([key]) => !/^(savings|move)/.test(key)));
    expect(parseAwsAccount(old)).toMatchObject({ savings: null, savingsUnavailable: "older_result", move: null, moveUnavailable: null });
  });

  it.each<[string, Json]>([
    ["savings and a reason for none", aws({ savings_unavailable: "no_resources" })],
    ["neither savings nor a reason", aws({ savings: null })],
    ["a move and a reason for none", aws({ move_unavailable: "nothing_to_move" })],
    ["one field missing", aws({ move_unavailable: undefined })],
    ["another basis", savings({ basis: "guess" })],
    ["money as a number", savings({ saving: 81.4 })],
    ["a date that does not exist", savings({ prices_as_of: "2026-02-30" })],
    ["fewer suggestions than it lists", savings({ suggestions_count: 1 })],
    ["over 500 options", savings({ options: Array.from({ length: 501 }, () => first(SAVINGS, "options")), options_count: 501 })],
    ["CPU over 100", savings({ suggestions: [{ ...first(SAVINGS, "suggestions"), cpu_p95: 101 }] })],
    ["a limit that is no text", savings({ limits: [1] })],
    ["another account choice", move({ account: "mine" })],
    ["fewer blockers than it lists", move({ blockers_count: 0 })],
    ["an estimate without notes", move({ estimate: { today: "1.00", target: "1.00", not_estimated: 0 } })],
    ["an hourly amount as a number", move({ commitments: [{ ...first(MOVE, "commitments"), hourly_commitment: 0.1 }] })],
    ["negative days", move({ both_sides: { days: -1, cost: null, not_priced: 0 } })],
  ])("is refused with %s", (_label, value) => {
    expect(parseAwsAccount(value)).toBeNull();
  });
});

describe("the savings", () => {
  it("show today, after, the saving, its share, the source and every limit", () => {
    const all = show(aws());
    const view = part(all, "savings-heading");
    expect(tile(all, "You could save, a month")).toContain("USD 1,111.1823.1% of USD 4,812.50");
    expect(tile(view, "Today, a month")).toContain("USD 4,812.50");
    expect(tile(view, "After the suggestions, a month")).toContain("USD 3,701.32");
    expect(view.textContent).toContain("From your bill, before credits. AWS prices of 22 December 2026.");
    expect(all.querySelectorAll(":scope > section > .notice li")).toHaveLength((SAVINGS.limits as string[]).length);
  });

  it("show each suggestion with its change, amounts, reason, warnings and confidence", () => {
    const view = show(aws());
    const row = rows(view, "Suggestions")[1] ?? [];
    expect(row[0]).toContain("orders-api-1");
    expect(row[1]).toBe("Smaller sizem5.2xlarge →becomes m5.xlarge");
    expect(row.slice(2, 5)).toEqual(["USD 588.24", "USD 294.12", "USD 294.12"]);
    expect(row[5]).toContain("CPU peak 21.0%, highest CPU 38.5%, highest memory 44.2%");
    expect(row[5]).toContain("The memory stays the same");
    expect(row[6]).toBe("Medium");
    expect(rows(view, "Other options")[0]?.[5]).toContain("USD 6,840.00 is due at the start.");
    expect(rows(view, "Suggestions")[2]?.[0]).toContain("Multi-AZ");
    expect(view.querySelectorAll("table[aria-label=Suggestions] thead th[scope=col]")).toHaveLength(7);
  });

  it("filter by kind", () => {
    const view = show(aws());
    choose(view.querySelector("#suggestion-kind") as HTMLSelectElement, "gp2 disk to gp3");
    expect(rows(view, "Suggestions").map((row) => row[4])).toEqual(["USD 63.60", "USD 22.00"]);
    expect(view.querySelector(".filter [role=status]")?.textContent).toBe("2 of 7 shown");
    expect(rows(view, "Other options")).toHaveLength(3);
    choose(view.querySelector("#suggestion-kind") as HTMLSelectElement, "");
    expect(rows(view, "Suggestions")).toHaveLength(7);
  });

  it("keep the options apart and say that they are in no total", () => {
    const panel = [...show(aws()).querySelectorAll(".panel")].find((one) => one.textContent?.startsWith("Other options, not in the total"));
    expect(panel?.textContent).toContain("Do not add these up.");
    expect(panel?.querySelector("table[aria-label=Suggestions]")).toBeNull();
  });

  it("say what was not decided or analysed, and why", () => {
    const view = show(aws());
    expect(rows(view, "Resources without a full answer")[2]).toEqual(["3 servers", "It runs at a Spot price, which changes all the time."]);
    expect(rows(view, "Cost that we did not analyse")[0]).toEqual(["Services that we do not analyse", "USD 540.10"]);
    expect(rows(view, "Cost that we did not analyse, by service")[2]).toEqual([
      "Amazon Route 53",
      "Global",
      "Services that we do not analyse",
      "USD 40.10",
    ]);
  });

  it("page a long list and say when it is cut", () => {
    const view = show(savings({ suggestions: Array.from({ length: 500 }, () => first(SAVINGS, "suggestions")), suggestions_count: 1234 }));
    expect(rows(view, "Suggestions")).toHaveLength(20);
    expect(view.textContent).toContain("Showing the largest 500 of 1,234.");
    expect(view.textContent).toContain("The saving at the top counts all 1,234.");
  });

  it("say that list prices are not the bill, and never show a zero for what has no price", () => {
    const byList = {
      basis: "list",
      today: null,
      after: null,
      saving: null,
      suggestions: [{ ...first(SAVINGS, "suggestions"), today: null, after: null, saving: null }],
      suggestions_count: 1,
      options: [],
      options_count: 0,
      unmatched: null,
      no_plan: "no_server_ran_all_month",
      limits: ["estimated_from_list_prices", "shared_commitments_not_visible"],
      regions_not_priced: ["me-south-1"],
    };
    const view = show({ ...savings(byList), move: null });
    expect(view.textContent).toContain("Estimated from AWS list prices, not your bill.");
    expect(tile(view, "You could save, a month")).toContain("Not priced");
    expect(rows(view, "Suggestions")[0]?.slice(2, 5)).toEqual(["Not priced", "Not priced", "Not known"]);
    expect(view.textContent).toContain("No server ran for the whole month.");
    expect(view.textContent).toContain("no AWS prices for Middle East (Bahrain), me-south-1");
    expect(view.textContent).not.toMatch(/USD (0|null)|% of USD|Other options, not/);
  });

  it.each([
    ["prices_unavailable", "no current AWS prices"],
    ["no_resources", "none of the resources that we analyse"],
    ["calculation_failed", "went wrong on our side"],
    ["result_too_large", "more suggestions than the result can hold"],
    ["older_result", "before MigrateIQ could suggest savings"],
    [NEW_CODE, "another reason"],
  ])("say why there are none: %s", (code, why) => {
    const view = show(aws({ savings: null, savings_unavailable: code, move: null }));
    expect(part(view, "savings-heading").textContent).toContain(why);
    expect(tabs(view).map((tab) => tab.textContent)).toEqual(["Savings", "Your account"]);
    expect(view.textContent).not.toContain(code);
    expect(view.textContent).toContain("What is in the account");
  });
});

describe("the move", () => {
  it("shows what cannot move first, with the closest alternative", () => {
    const view = part(show(aws()), "move-heading");
    expect(view.querySelector("h3")?.textContent).toBe("What cannot move as it is");
    const found = rows(view, "What cannot move as it is");
    expect(found[0]?.[0]).toBe("m5.largeServer type, Linux");
    expect(found[0]?.[3]).toBe("m6i.large");
    expect(found[1]?.[3]).toContain("We did not check your database version.");
    expect(found[2]?.[3]).toBe("We found none to suggest");
    unmount();
    const other = { ...first(MOVE, "blockers"), detail: "RunInstances:0102" };
    expect(rows(show(move({ blockers: [other], blockers_count: 1 })), "What cannot move as it is")[0]?.[0]).toBe(
      "m5.largeServer type, another operating system or licence",
    );
    unmount();
    expect(show(move({ blockers: [], blockers_count: 0 })).textContent).toContain("We found nothing that the target Region does not offer.");
  });

  it("shows the estimate and its warnings in one place", () => {
    const view = show(aws());
    const estimate = tile(view, "Estimate at the target, a month");
    expect(estimate).toContain("USD 3,727.24In Asia Pacific (Singapore), ap-southeast-1USD 338.84 more than today");
    expect(estimate).toContain("This can be too low");
    expect(estimate).toContain("1 Region is not in here. The Move tab says why.");
    expect(estimate).toContain("2 rows of the cost by service have no estimate");
    const services = rows(view, "Cost by service, a month");
    expect(services[0]?.[3]).toContain("USD 2,454.20This can be too low");
    expect(services[3]?.[3]).toBe("Not knownThe size of something without a price is not known.");
    expect(services[4]?.slice(4, 6)).toEqual(["Not priced", "Not priced"]);
  });

  it.each([
    ["no_bill", "There is no bill in the file."],
    ["share_too_small", words.MOST_NOT_ESTIMATED],
    [NEW_CODE, words.OTHER_REASON],
    [undefined, "The cost by service in the Move tab says why."],
  ])("without an estimate, gives the reason (%s) and the list price at the target", (code, why) => {
    const view = show(move({ estimate: null, estimate_unavailable: code }));
    const headline = tile(view, "Estimate at the target, a month");
    expect(headline).toContain("Not known");
    expect(headline).toContain(why);
    expect(headline).toContain("At AWS list prices: USD 4,279.22");
    expect(view.textContent).not.toContain(NEW_CODE);
    unmount();
    expect(tile(show(move({ estimate: null, list_target: null, bill: null })), "Estimate at the target, a month")).not.toMatch(/USD|list price/);
  });

  it("says beside the estimate how much of the bill it does not compare", () => {
    const words = "of your bill is not in this comparison.";
    const headline = (over: Json) => {
      const text = tile(show(move(over)), "Estimate at the target, a month");
      unmount();
      return text;
    };
    expect(headline({})).toContain(`USD 1,200.10 ${words}`);
    expect(headline({ estimate: null })).toContain(`USD 1,200.10 ${words}`);
    for (const not_analysed of ["0.00", "-0.01", null]) {
      expect(headline({ bill: { ...(MOVE.bill as Json), not_analysed } })).not.toContain(words);
    }
    expect(headline({ bill: null })).not.toContain(words);
  });

  it("ignores rows whose cost today is not known in the guard", () => {
    const [servers, disks] = MOVE.services as Json[];
    const unknown = { ...servers, real_today: null, estimated_target: null, estimate_notes: [], estimate_gap: "no_real_cost" };
    expect(tile(show(move({ services: [unknown, disks] })), "Estimate at the target, a month")).toContain("USD 3,727.24");
  });

  it("shows no amount for less than half of today's cost", () => {
    const [servers, disks] = MOVE.services as Json[];
    const none = { estimated_target: null, estimate_notes: [], estimate_gap: "share_too_small" };
    const estimate = { today: "10.00", target: "11.00", not_estimated: 1, notes: [] };
    const of = (large: string) =>
      show(move({ estimate, services: [{ ...servers, ...none, real_today: large }, { ...disks, real_today: "10.00", estimated_target: "11.00" }] }));
    let view = of("10.01");
    expect(tile(view, "Estimate at the target, a month")).toContain(`Not known`);
    expect(tile(view, "Estimate at the target, a month")).toContain(words.MOST_NOT_ESTIMATED);
    expect(tile(view, "Estimate at the target, a month")).not.toContain("USD 11.00");
    expect(tile(view, "The same things today, a month")).toBe(`The same things today, a monthNot known${words.MOST_NOT_ESTIMATED}`);
    unmount();
    view = of("10.00");
    expect(tile(view, "Estimate at the target, a month")).toContain("USD 11.00");
  });

  it("shows the data, what is paid once, the commitments and what is missing", () => {
    const view = show(aws());
    expect(tile(view, "Data transfer between Regions")).toContain("USD 853.16For one full copy, at list priceWithout 1 Region");
    expect(tile(view, "Both sides for 30 days")).toContain("USD 4,220.33");
    expect(rows(view, "Data to move")[0]?.slice(4, 6)).toEqual(["0.00", "9,920.50Without 2 items of unknown size"]);
    expect(rows(view, "Data to move")[1]?.slice(4)).toEqual(["Not known", "500.00", "Not priced"]);
    expect(rows(view, "Commitments that may not move")[1]).toEqual([
      "EC2 Instance Savings PlanSavings Plan",
      "ap-south-1",
      "All UpfrontUSD 0.125 an hour",
      "Not known",
      "It works only in its own Region.",
    ]);
    expect(view.textContent).toContain("Middle East (Bahrain), me-south-1: the file has nothing about this Region.");
    expect(view.textContent).toContain("Load balancers, NAT gateways");
    expect(rows(view, "What to know about single items")).toHaveLength(3);
  });

  it("never shows a zero for what is not known", () => {
    const service = { ...first(MOVE, "services"), list_today: null, list_target: null, real_today: null, estimated_target: null, estimate_notes: [], estimate_gap: "no_bill" };
    const view = show(
      move({
        list_today: null,
        list_target: null,
        estimate: null,
        bill: null,
        services: [service],
        data: [],
        transfer_total: null,
        both_sides: { days: 1, cost: null, not_priced: 3 },
        commitments: [],
        commitments_count: 0,
      }),
    );
    expect(tile(view, "Estimate at the target, a month")).toContain("Not known");
    expect(tile(view, "AWS list price at the target, a month")).toContain("Not priced");
    expect(tile(view, "Data transfer between Regions")).toContain("Not priced");
    expect(tile(view, "Both sides for 1 day")).toContain("Not priced");
    expect(view.textContent).toContain("There is no bill in the file.");
    expect(part(view, "move-heading").textContent).not.toMatch(/USD/);
  });

  it("says that a move in one Region has no charge between Regions", () => {
    const data = [{ ...first(MOVE, "data"), transfer_cost: null, transfer_status: "same_region" }];
    const view = show(move({ data, transfer_total: null, account: "other" }));
    expect(tile(view, "Data transfer between Regions")).toContain("No charge");
    expect(rows(view, "Data to move")[0]?.[6]).toBe("No charge");
  });

  it.each([
    ["prices_unavailable", "no current AWS prices"],
    ["nothing_to_move", "The Regions that move have none of the resources"],
    ["stored_move_not_valid", "We can no longer use the move you chose"],
    ["calculation_failed", "went wrong on our side"],
    ["result_too_large", "more to compare than the result can hold"],
    [NEW_CODE, "another reason"],
  ])("says why there is none: %s", (code, why) => {
    const view = show(aws({ move: null, move_unavailable: code }));
    expect(part(view, "move-heading").textContent).toContain(why);
    expect(view.textContent).not.toContain(code);
  });
});

/** Every code of a result replaced by one that no version of the page knows. */
function unknownCodes(value: unknown, key = ""): unknown {
  const CODES = /^(kind|resource_kind|confidence|reason|no_plan|note|service|estimate_gap|transfer_status)$/;
  const LISTS = /^(notes|limits|estimate_notes|tied_to|bill_warnings|not_included)$/;
  if (Array.isArray(value)) return LISTS.test(key) ? [NEW_CODE] : value.map((one) => unknownCodes(one));
  if (typeof value === "object" && value !== null) {
    // Beside an amount, `service` is the name on the bill and no code.
    const named = "amount" in value;
    return Object.fromEntries(
      Object.entries(value).map(([name, inner]) => [name, unknownCodes(inner, named && name === "service" ? "" : name)]),
    );
  }
  return typeof value === "string" && CODES.test(key) ? NEW_CODE : value;
}

describe("sentences that depend on the rest of the result", () => {
  const bill = (net: string | null): Json => ({
    status: "available",
    month: "2026-11",
    currency: "USD",
    total: "5020.75",
    net_total: net,
    credits: null,
    by_service: [],
    by_region: [],
  });

  it("without a bill, say what the savings use and that a move has no estimate", () => {
    const words = "Savings then use AWS list prices, and a move has no estimate.";
    expect(show(aws()).textContent).toContain(words);
    unmount();
    expect(show(aws({ savings: null, savings_unavailable: "older_result", move: null })).textContent).not.toContain(words);
  });

  it("promise the cost only when there is one", () => {
    const none = { savings: null, savings_unavailable: "no_resources" };
    expect(part(show(aws(none)), "savings-heading").textContent).toContain("What you have is still shown.");
    unmount();
    expect(part(show(aws({ ...none, cost: bill(null) })), "savings-heading").textContent).toContain(
      "What you have and what it costs is still shown.",
    );
  });

  it("say what the percent is of", () => {
    let view = show(aws({ cost: bill("4812.50") }));
    expect(tile(view, "You could save, a month")).toContain("23.1% of USD 4,812.50 after your discounts");
    expect(tile(view, "Today, a month")).toContain("Your whole bill after your discounts, before credits");
    unmount();
    view = show(aws({ cost: bill(null) }));
    expect(tile(view, "You could save, a month")).not.toContain("discounts");
    expect(tile(view, "Today, a month")).toContain("Your whole bill, before credits");
    unmount();
    expect(tile(show({ ...savings({ basis: "list" }), cost: bill("4812.50") }), "You could save, a month")).not.toContain("discounts");
  });

  it("claim that everything was analysed only when all was read and priced", () => {
    const empty = { skipped: [], unmatched: null, regions_not_priced: [] };
    const all = "everything in the file was analysed";
    expect(show(savings(empty)).textContent).toContain(all);
    for (const partly of [
      savings({ ...empty, regions_not_priced: ["me-south-1"] }),
      { ...savings(empty), complete: false, unread: [{ region: "eu-north-1", parts: ["servers"] }] },
    ]) {
      unmount();
      const view = show(partly);
      expect(view.textContent).not.toContain(all);
      expect(view.textContent).toContain("Nothing to list.");
    }
  });

  it("show what no figure includes, and say so beside the estimate", () => {
    const view = show(aws());
    const item = [...view.querySelectorAll("li")].find((li) => li.textContent?.startsWith("Load balancers"));
    expect(item).toBeDefined();
    expect(item?.closest("details")).toBeNull();
    const note = "Some costs at the target and of the move are not in here.";
    expect(tile(view, "Estimate at the target, a month")).toContain(note);
    expect(tile(view, "The same things today, a month")).toContain("From your bill");
    unmount();
    const none = show(move({ estimate: null }));
    expect(tile(none, "Estimate at the target, a month")).not.toContain(note);
    expect(tile(none, "The same things today, a month")).toBe(
      "The same things today, a monthNot knownThe cost by service in the Move tab says why.",
    );
  });

  it("say how much a commitment covers", () => {
    const found = rows(show(aws()), "Suggestions");
    expect(found[0]?.[5]).toContain("about 80% of what runs all the time");
    expect(found[2]?.[5]).toContain("about 80% of what runs all the time");
  });
});

describe("the words", () => {
  it("never show a code that is not known, and still warn about it", () => {
    const view = show(aws({ savings: unknownCodes(SAVINGS), move: unknownCodes(MOVE) }));
    expect(view.textContent).not.toContain(NEW_CODE);
    expect(view.textContent).toContain(words.OTHER_WARNING);
    expect(view.textContent).toContain(words.OTHER_KIND);
    expect(tile(view, "Estimate at the target, a month")).toContain(words.OTHER_WARNING);
    expect(words.databaseText(`postgres, ${NEW_CODE}`)).toBe("postgres, another setup");
    expect(words.databaseText("postgres, multi")).toBe("postgres, Multi-AZ");
    expect(words.databaseText("postgres")).toBe("postgres");
    unmount();
    const plan = { ...(MOVE.commitments as Json[])[1], description: NEW_CODE };
    const plans = rows(show(move({ commitments: [plan], commitments_count: 1 })), "Commitments that may not move");
    expect(plans[0]?.[0]).toBe("Other Savings PlanSavings Plan");
    expect(words.say("constructor", words.LIMIT, "neutral")).toBe("neutral");
  });

  it("show no code raw for the known ones", () => {
    expect(show(aws()).textContent).not.toMatch(/[a-z]+_[a-z]+/);
  });

  it("show every name as text", () => {
    const suggestion = first(SAVINGS, "suggestions");
    const resource = { kind: "server", region: "ap-south-1", id: HOSTILE, name: HOSTILE };
    const view = show(
      aws({
        savings: { ...SAVINGS, suggestions: [{ ...suggestion, resource, current: HOSTILE, proposed: HOSTILE }], suggestions_count: 1 },
        move: { ...MOVE, blockers: [{ ...first(MOVE, "blockers"), name: HOSTILE, resources: [HOSTILE] }], blockers_count: 1 },
      }),
    );
    expect(view.querySelector("img")).toBeNull();
    expect(view.textContent?.split(HOSTILE)).toHaveLength(7);
  });

  // The calculations join this branch from another one; the check starts by itself when they are here.
  const CORE = resolve(import.meta.dirname, "../../backend/src/migrateiq/core");
  it.skipIf(!["aws_costs.py", "aws_optimise.py", "aws_move.py"].every((file) => existsSync(resolve(CORE, file)))).each([
    ["aws_costs.py", "Reason", [words.UNMATCHED]],
    ["aws_costs.py", "Limit", [words.LIMIT]],
    ["aws_optimise.py", "Kind", [words.KIND, words.KIND_REASON]],
    ["aws_optimise.py", "Confidence", [words.CONFIDENCE]],
    ["aws_optimise.py", "SkipReason", [words.SKIPPED]],
    ["aws_optimise.py", "SuggestionNote", [words.SUGGESTION_NOTE]],
    ["aws_optimise.py", "NoPlan", [words.NO_PLAN]],
    ["aws_move.py", "NotIncluded", [words.NOT_INCLUDED]],
    ["aws_move.py", "Service", [words.SERVICE]],
    ["aws_move.py", "Reason", [words.NOT_PRICED]],
    ["aws_move.py", "Note", [words.ITEM_NOTE]],
    ["aws_move.py", "BlockerKind", [words.BLOCKER]],
    ["aws_move.py", "BlockerNote", [words.BLOCKER_NOTE]],
    ["aws_move.py", "EstimateNote", [words.ESTIMATE_NOTE]],
    ["aws_move.py", "EstimateGap", [words.ESTIMATE_GAP]],
    ["aws_move.py", "TiedTo", [words.TIED_TO]],
  ])("cover every code of %s, %s", (file, name, maps) => {
    const body = new RegExp(`^class ${name}\\(StrEnum\\):\\n([\\s\\S]*?)\\n\\n\\n`, "m").exec(readFileSync(resolve(CORE, file), "utf8"))?.[1] ?? "";
    const codes = [...body.matchAll(/^ {4}[A-Z0-9_]+ = "(\w+)"/gm)].map((match) => match[1] ?? "");
    expect(codes.length).toBeGreaterThan(0);
    for (const map of maps) expect(Object.keys(map).sort()).toEqual([...codes].sort());
  });
});

describe("the amounts", () => {
  it("are compared to the cent", () => {
    expect(comparedWithToday("190.00", "209.00")).toBe("USD 19.00 more than today");
    expect(comparedWithToday("99999999999999.99", "99999999999999.94")).toBe("USD 0.05 less than today");
    expect(comparedWithToday("1.00", "1.00")).toBe("The same as today");
  });

  it.each<[string, string[], string[], boolean]>([
    ["exactly half", ["1.00"], ["1.00", "1.00"], true],
    ["a cent less", ["0.99"], ["0.99", "1.00"], false],
    ["a refund elsewhere, which hides no cost", ["1.00"], ["1.00", "5.00", "-5.00"], false],
    ["a refund in the part", ["3.00", "-2.00"], ["3.00", "-2.00", "2.00"], true],
    ["all zero", ["0.00"], ["0.00", "0.00"], true],
    ["none known", [], [], true],
    ["none known in the part", [], ["1.00"], false],
  ])("are at least half or not: %s", (_label, part, all, expected) => {
    expect(isHalfOrMore(part, all)).toBe(expected);
  });

  it("have a share only of something", () => {
    expect(shareOf("81.40", "412.50")).toBe("19.7%");
    expect(shareOf("0.01", "5000.00")).toBe("less than 0.1%");
    expect(shareOf("0.00", "0.00")).toBeNull();
  });
});
