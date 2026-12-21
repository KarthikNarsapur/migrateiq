import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import type { AssessmentResult } from "../src/api/assessments";
import { ResultsView } from "../src/components/ResultsView";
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
