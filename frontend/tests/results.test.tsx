import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import type { AssessmentResult } from "../src/api/assessments";
import { grouped } from "../src/components/format";
import { ResultsView } from "../src/components/ResultsView";
import { NOTE_TEXT, STATUS_TEXT } from "../src/components/serverText";
import { testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
let root: Root | null = null;
let container: HTMLElement | null = null;

function render(result: AssessmentResult): HTMLElement {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<ResultsView config={testConfig()} assessmentId={ID} result={result} />));
  return container;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
});

const COMMON = {
  currency: "USD",
  current_monthly: "1000.00",
  aws_on_demand_monthly: "932.41",
  saving_on_demand_monthly: "67.59",
  saving_on_demand_pct: "6.76",
  saving_on_demand_annual: "811.08",
};

function rowValue(view: HTMLElement, label: string): string | undefined {
  const header = [...view.querySelectorAll("th[scope=row]")].find((th) => th.textContent === label);
  return header?.nextElementSibling?.textContent ?? undefined;
}

describe("ResultsView Savings Plan figures", () => {
  it("shows Not available with the reason when the backend withheld them", () => {
    const view = render({
      summary: {},
      tco: {
        ...COMMON,
        savings_plan_available: false,
        aws_one_year_sp_monthly: null,
        saving_one_year_sp_monthly: null,
        saving_one_year_sp_pct: null,
        saving_one_year_sp_annual: null,
        servers_without_sp_rate: 8,
      },
      servers: [{ name: "a", on_demand_monthly: "10.00", one_year_sp_monthly: null }],
    });
    for (const label of [
      "AWS 1-year Savings Plan, monthly",
      "Monthly saving, Savings Plan",
      "Saving, Savings Plan",
      "Annual saving, Savings Plan",
    ]) {
      expect(rowValue(view, label)).toBe("Not available");
    }
    expect(view.textContent).toContain("outside the Price List API; they are not included");
    expect(rowValue(view, "Servers without a Savings Plan rate")).toBe("8");
    expect(rowValue(view, "AWS on-demand, monthly")).toBe("USD 932.41");
  });

  it("suppresses on-demand numbers stored under the Savings Plan names by older runs", () => {
    const view = render({
      summary: {},
      tco: {
        ...COMMON,
        aws_one_year_sp_monthly: "932.41",
        saving_one_year_sp_monthly: "67.59",
        saving_one_year_sp_pct: "81.35",
        saving_one_year_sp_annual: "811.08",
        servers_without_sp_rate: 8,
      },
      servers: [{ name: "a", on_demand_monthly: "10.00", one_year_sp_monthly: "10.00" }],
    });
    expect(rowValue(view, "AWS 1-year Savings Plan, monthly")).toBe("Not available");
    expect(rowValue(view, "Saving, Savings Plan")).toBe("Not available");
    expect(view.textContent).not.toContain("81.35");
    const cells = [...view.querySelectorAll("tbody tr")].map((r) => r.textContent ?? "");
    expect(cells.some((c) => c.includes("Not available") && c.includes("USD 10.00"))).toBe(true);
  });

  it("shows the figures when every server has a rate", () => {
    const view = render({
      summary: {},
      tco: {
        ...COMMON,
        savings_plan_available: true,
        aws_one_year_sp_monthly: "700.00",
        saving_one_year_sp_monthly: "300.00",
        saving_one_year_sp_pct: "30.00",
        saving_one_year_sp_annual: "3600.00",
        servers_without_sp_rate: 0,
      },
      servers: [{ name: "a", on_demand_monthly: "10.00", one_year_sp_monthly: "7.00" }],
    });
    expect(rowValue(view, "AWS 1-year Savings Plan, monthly")).toBe("USD 700.00");
    expect(rowValue(view, "Saving, Savings Plan")).toBe("30.00%");
    expect(view.textContent).not.toContain("Not available");
  });
});

describe("ResultsView summary counts", () => {
  it("shows the licence and operating system counts", () => {
    const view = render({
      summary: { servers_licence_not_priced: 5, servers_os_unrecognised: 3 },
      tco: { ...COMMON, servers_licence_not_priced: 5, servers_os_unrecognised: 3 },
      servers: [{ name: "a", on_demand_monthly: "10.00", one_year_sp_monthly: null }],
    });
    expect(rowValue(view, "Licence not priced (Red Hat, SUSE, SQL Server, Oracle)")).toBe("5");
    expect(rowValue(view, "Operating system not recognised")).toBe("3");
  });

  it("shows a dash for results stored before the counts existed", () => {
    const view = render({
      summary: {},
      tco: { ...COMMON },
      servers: [{ name: "a", on_demand_monthly: "10.00", one_year_sp_monthly: null }],
    });
    expect(rowValue(view, "Operating system not recognised")).toBe("—");
  });
});

const ASSUMPTIONS = [
  { id: "power_state", text: "Powered off servers are not running.", value: "Excluded when off" },
  { id: "current_cost_currency", text: "Taken as US dollars.", value: "USD" },
];

describe("ResultsView pilot estimate defaults", () => {
  it("lists powered-off servers apart, out of the table and the totals", () => {
    const view = render({
      summary: {},
      tco: { ...COMMON, servers_excluded: 1, excluded_would_add_monthly: "55.10" },
      servers: [
        { name: "live-01", included: true, power_state: "on", on_demand_monthly: "10.00" },
        { name: "off-01", included: false, power_state: "off", on_demand_monthly: "55.10" },
      ],
      serviceSummary: {
        totalMonthly: "10.00",
        lines: [
          { id: "ec2", service: "Amazon EC2 (compute)", servers: 1, monthly: "8.00" },
          { id: "ebs", service: "Amazon EBS (gp3 storage)", servers: 1, monthly: "2.00" },
        ],
      },
    });
    expect(view.textContent).toContain("Servers left out of the total: powered off or suspended");
    expect(view.textContent).toContain("would add USD 55.10 a month");
    const tables = [...view.querySelectorAll("table")].map((t) => t.textContent ?? "");
    const main = tables.find((t) => t.includes("live-01")) ?? "";
    expect(main).not.toContain("off-01");
    expect(tables.some((t) => t.includes("off-01") && t.includes("USD 55.10"))).toBe(true);
    const rowText = (label: string) =>
      [...view.querySelectorAll("th[scope=row]")].find((th) => th.textContent === label)?.parentElement
        ?.textContent;
    expect(rowText("Amazon EC2 (compute)")).toBe("Amazon EC2 (compute)1USD 8.00");
    expect(rowText("Total (equals AWS on-demand, monthly)")).toContain("USD 10.00");
  });

  it("shows licences not included (non-zero kinds only) and the assumptions", () => {
    const view = render({
      summary: {},
      tco: { ...COMMON },
      servers: [{ name: "a", on_demand_monthly: "10.00", storage_gb: 100, storage_in_use_gb: 50.5498046875 }],
      licences: [
        { id: "rhel", label: "Red Hat Enterprise Linux", servers: 3 },
        { id: "oracle_database", label: "Oracle Database", servers: 0 },
      ],
      assumptions: ASSUMPTIONS,
    });
    expect(rowValue(view, "Red Hat Enterprise Linux")).toBe("3");
    expect(view.textContent).not.toContain("Oracle Database");
    expect(view.textContent).toContain("Assumptions");
    expect(view.textContent).toContain("Taken as US dollars.");
    expect(view.textContent).toContain("Storage in use (GB)");
    expect([...view.querySelectorAll("td")].map((td) => td.textContent)).toContain("50.5");
    expect(view.textContent).toContain("Current monthly cost (as you entered it, USD)");
  });

  it("still renders a result stored before these keys existed", () => {
    const view = render({
      summary: {},
      tco: { ...COMMON },
      servers: [{ name: "old-01", on_demand_monthly: "10.00", one_year_sp_monthly: null }],
    });
    expect(view.textContent).toContain("old-01");
    expect(view.textContent).not.toContain("Assumptions");
    expect(view.textContent).not.toContain("Licences not included");
    expect(view.textContent).not.toContain("powered off or suspended, so");
    expect(rowValue(view, "Servers left out: powered off or suspended")).toBeUndefined();
  });
});

describe("ResultsView with nothing to compare", () => {
  it("says there are no running servers instead of showing a saving", () => {
    const view = render({
      summary: {},
      tco: {
        ...COMMON,
        aws_on_demand_monthly: "0.00",
        saving_on_demand_monthly: null,
        saving_on_demand_pct: null,
        saving_on_demand_annual: null,
        comparison_available: false,
        servers_excluded: 2,
        excluded_would_add_monthly: "20.00",
      },
      servers: [{ name: "off-1", included: false, power_state: "off", on_demand_monthly: "10.00" }],
    });
    expect(view.textContent).toContain("No running servers to compare");
    expect(rowValue(view, "Monthly saving, on-demand")).toBe("Not available");
    expect(rowValue(view, "Saving, on-demand")).toBe("Not available");
    expect(view.textContent).not.toContain("100%");
  });
});

describe("ResultsView excluded list cap", () => {
  it("shows the first 100 excluded servers and says how many more", () => {
    const servers = Array.from({ length: 130 }, (_, n) => ({
      name: `off-${n}`,
      included: false,
      power_state: "off",
      on_demand_monthly: "1.00",
    }));
    const view = render({
      summary: {},
      tco: { ...COMMON, servers_excluded: 130, excluded_would_add_monthly: "130.00" },
      servers,
    });
    expect(view.textContent).toContain("off-99");
    expect(view.textContent).not.toContain("off-100");
    expect(view.textContent).toContain("and 30 more");
    expect(view.textContent).toContain("CSV or PDF");
  });

  it("gives the licences table column headers", () => {
    const view = render({
      summary: {},
      tco: { ...COMMON },
      servers: [{ name: "a", on_demand_monthly: "1.00" }],
      licences: [{ id: "rhel", label: "Red Hat Enterprise Linux", servers: 1 }],
    });
    const heads = [...view.querySelectorAll("th[scope=col]")].map((th) => th.textContent);
    expect(heads).toContain("Licence");
  });
});

describe("thousands separators", () => {
  it.each([
    ["0.00", "0.00"],
    ["999.99", "999.99"],
    ["1000.00", "1,000.00"],
    ["32701.40", "32,701.40"],
    ["-23456789.12", "-23,456,789.12"],
    ["-100.00", "-100.00"],
    // Beyond what a floating-point number can hold: every digit must survive.
    ["12345678901234567890.10", "12,345,678,901,234,567,890.10"],
    [5000, "5,000"],
    // Not a plain decimal: shown exactly as received.
    ["", ""],
    ["n/a", "n/a"],
    ["1e6", "1e6"],
    ["1,000.00", "1,000.00"],
    ["12345.", "12345."],
    ["12345.6.7", "12345.6.7"],
    [" 12345", " 12345"],
    ["+12345", "+12345"],
    [1e21, "1e+21"],
  ])("groups %j as %j", (input, expected) => {
    expect(grouped(input)).toBe(expected);
  });

  it("applies to amounts and counts, and leaves names and missing values alone", () => {
    const view = render({
      summary: { servers_total: 4321, servers_priced: 4200 },
      tco: { ...COMMON, current_monthly: "48500.00", aws_on_demand_monthly: null },
      servers: [{ name: "20261234", on_demand_monthly: "12345.67" }],
      serviceSummary: {
        totalMonthly: "32701.40",
        lines: [{ id: "ec2", service: "Amazon EC2 (compute)", servers: 4200, monthly: "32701.40" }],
      },
      licences: [{ id: "rhel", label: "Red Hat Enterprise Linux", servers: 1234 }],
    });
    expect(rowValue(view, "Current monthly cost (as you entered it, USD)")).toBe("USD 48,500.00");
    expect(rowValue(view, "AWS on-demand, monthly")).toBe("—");
    expect(rowValue(view, "Servers in the inventory")).toBe("4,321");
    expect(rowValue(view, "Red Hat Enterprise Linux")).toBe("1,234");
    expect(view.textContent).toContain("Amazon EC2 (compute)4,200USD 32,701.40");
    expect(view.textContent).toContain("USD 12,345.67");
    expect(view.textContent).toContain("20261234");
  });
});

describe("pricing region", () => {
  it("names the region and its code before the totals", () => {
    const pricingRegion = { code: "sa-east-1", name: "South America (Sao Paulo)" };
    const view = render({ summary: {}, tco: COMMON, servers: [], pricingRegion });
    const line = view.querySelector(".results-region");
    expect(line?.textContent).toBe("AWS prices for South America (Sao Paulo), sa-east-1");
    expect(line?.nextElementSibling).toBe(view.querySelector(".tiles"));
  });

  it("says nothing for a result stored before the region was a choice", () => {
    const view = render({ summary: {}, tco: COMMON, servers: [] });
    expect(view.querySelector(".results-region")).toBeNull();
    expect(view.querySelector(".tiles")?.textContent).toContain("932.41");
  });
});

describe("saving tile", () => {
  const tiles = (tco: AssessmentResult["tco"]) =>
    render({ summary: {}, tco, servers: [] }).querySelector(".tiles")?.textContent;

  it("shows the share of the current cost only when there is one", () => {
    expect(tiles({ ...COMMON })).toContain("6.76% of the current cost");
    act(() => root?.unmount());
    container?.remove();
    expect(tiles({ ...COMMON, saving_on_demand_pct: null })).not.toContain("of the current cost");
  });
});

describe("ResultsView server codes", () => {
  it("shows the words of the reports, and a code that it does not know as it is", () => {
    render({
      summary: {},
      tco: COMMON,
      servers: [
        { name: "a", status: "sized", notes: ["os_licence_not_priced", "cpu_utilisation_missing"] },
        { name: "b", status: "no_fit", notes: ["constructor"] },
      ],
    });
    const rows = [...document.querySelectorAll("td.cell-notes")].map((cell) => cell.textContent);
    expect(rows).toEqual([
      "Red Hat or SUSE licence premium not included; CPU utilisation missing: sized on allocated vCPU",
      "constructor",
    ]);
    const page = document.body.textContent ?? "";
    expect(page).toContain("No fit");
    expect(page).not.toContain("no_fit");
  });

  it("has the same words as the backend's reports", () => {
    const report = readFileSync(resolve(import.meta.dirname, "../../backend/src/migrateiq/core/report.py"), "utf8");
    const parse = (name: string): Record<string, string> => {
      const block = new RegExp(`^${name} = \\{([\\s\\S]*?)\\}$`, "m").exec(report)?.[1] ?? "";
      const joined = block.replace(/"\s*\n\s*"/g, "");
      return Object.fromEntries([...joined.matchAll(/"(\w+)":\s*\(?\s*"([^"]*)"/g)].map((m) => [m[1], m[2]]));
    };
    expect(Object.keys(parse("NOTE_TEXT")).length).toBeGreaterThan(5);
    expect(parse("NOTE_TEXT")).toEqual(NOTE_TEXT);
    expect(parse("STATUS_TEXT")).toEqual(STATUS_TEXT);
  });
});
