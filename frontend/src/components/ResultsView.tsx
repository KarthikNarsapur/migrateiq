import { useState } from "react";
import type { AppConfig } from "../config";
import type { AssessmentResult, Cell } from "../api/assessments";
import { downloadReport, getReportLink, type ReportFormat } from "../api/reports";
import { ErrorNotice } from "./ErrorNotice";

const PAGE_SIZE = 100;

function text(value: Value): string {
  if (value === undefined || value === null) return "—";
  if (Array.isArray(value)) return value.length === 0 ? "—" : value.join("; ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

type Value = Cell | readonly string[] | undefined;

function money(value: Value, currency: string): string {
  if (typeof value !== "string" && typeof value !== "number") return "—";
  return `${currency} ${String(value)}`;
}

function percent(value: Value): string {
  if (typeof value !== "string" && typeof value !== "number") return "—";
  return `${String(value)}%`;
}

const SP_UNAVAILABLE_REASON =
  "AWS publishes Savings Plan rates outside the Price List API; they are not included";
const NOT_AVAILABLE = "Not available";

/**
 * Savings Plan figures exist only when every priced server has a rate. The backend withholds them
 * otherwise; results stored by earlier versions may still carry on-demand numbers under the
 * Savings Plan names, so a count of servers without a rate also suppresses them here.
 */
function savingsPlanAvailable(tco: Readonly<Record<string, Cell>>): boolean {
  if (tco.savings_plan_available === false) return false;
  const without = tco.servers_without_sp_rate;
  if (typeof without === "number" && without > 0) return false;
  return typeof tco.aws_one_year_sp_monthly === "string" || typeof tco.aws_one_year_sp_monthly === "number";
}

const TCO_ROWS: ReadonlyArray<readonly [string, string, "money" | "percent"]> = [
  ["Current monthly cost", "current_monthly", "money"],
  ["AWS on-demand, monthly", "aws_on_demand_monthly", "money"],
  ["AWS 1-year Savings Plan, monthly", "aws_one_year_sp_monthly", "money"],
  ["Monthly saving, on-demand", "saving_on_demand_monthly", "money"],
  ["Monthly saving, Savings Plan", "saving_one_year_sp_monthly", "money"],
  ["Saving, on-demand", "saving_on_demand_pct", "percent"],
  ["Saving, Savings Plan", "saving_one_year_sp_pct", "percent"],
  ["Annual saving, on-demand", "saving_on_demand_annual", "money"],
  ["Annual saving, Savings Plan", "saving_one_year_sp_annual", "money"],
];

const SUMMARY_ROWS: ReadonlyArray<readonly [string, string]> = [
  ["Servers in the inventory", "servers_total"],
  ["Servers priced", "servers_priced"],
  ["Servers not sized", "servers_unsized"],
  ["Sized on allocated capacity", "servers_sized_on_allocated"],
  ["Licence not priced (Red Hat, SUSE, SQL Server, Oracle)", "servers_licence_not_priced"],
  ["Operating system not recognised", "servers_os_unrecognised"],
  ["Low confidence", "low_confidence"],
  ["Servers without a Savings Plan rate", "servers_without_sp_rate"],
  ["Complete", "is_complete"],
];

export function ResultsView({
  config,
  assessmentId,
  result,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly result: AssessmentResult;
}) {
  const [page, setPage] = useState(0);
  const [downloading, setDownloading] = useState<ReportFormat | null>(null);
  const [error, setError] = useState<unknown>(null);
  const spAvailable = savingsPlanAvailable(result.tco);
  const currency = typeof result.tco.currency === "string" ? result.tco.currency : "USD";
  const pages = Math.max(1, Math.ceil(result.servers.length / PAGE_SIZE));
  const visible = result.servers.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);

  async function download(format: ReportFormat): Promise<void> {
    setError(null);
    setDownloading(format);
    try {
      // Same tab: the attachment response downloads without unloading the page or the session.
      await downloadReport(() => getReportLink(config, assessmentId, format));
    } catch (caught) {
      setError(caught);
    } finally {
      setDownloading(null);
    }
  }

  return (
    <section aria-labelledby="results-heading">
      <h2 id="results-heading">Results</h2>

      <div className="actions">
        <button type="button" disabled={downloading !== null} onClick={() => void download("pdf")}>
          Download PDF report
        </button>
        <button type="button" disabled={downloading !== null} onClick={() => void download("csv")}>
          Download CSV report
        </button>
      </div>
      {error !== null && <ErrorNotice error={error} context="report" />}

      <h3>Cost comparison</h3>
      <table>
        <tbody>
          {TCO_ROWS.map(([label, key, kind]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              <td>
                {key.includes("_sp_") && !spAvailable
                  ? NOT_AVAILABLE
                  : kind === "money"
                    ? money(result.tco[key], currency)
                    : percent(result.tco[key])}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!spAvailable && <p className="muted">Savings Plan figures: {SP_UNAVAILABLE_REASON}.</p>}

      <h3>Summary</h3>
      <table>
        <tbody>
          {SUMMARY_ROWS.map(([label, key]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              <td>{text(result.summary[key] ?? result.tco[key])}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>Servers</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">OS</th>
              <th scope="col">vCPU</th>
              <th scope="col">Memory (GB)</th>
              <th scope="col">Status</th>
              <th scope="col">Instance type</th>
              <th scope="col">Confidence</th>
              <th scope="col">On-demand / month</th>
              <th scope="col">Savings Plan / month</th>
              <th scope="col">Notes</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((server, index) => (
              <tr key={page * PAGE_SIZE + index}>
                <td>{text(server.name)}</td>
                <td>{text(server.os)}</td>
                <td>{text(server.vcpu)}</td>
                <td>{text(server.memory_gb)}</td>
                <td>{text(server.status)}</td>
                <td>{text(server.instance_type)}</td>
                <td>{text(server.confidence)}</td>
                <td>{money(server.on_demand_monthly, currency)}</td>
                <td>{spAvailable ? money(server.one_year_sp_monthly, currency) : NOT_AVAILABLE}</td>
                <td>{text(server.notes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="actions">
          <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>
            Previous
          </button>
          <span className="muted">
            Page {page + 1} of {pages}
          </span>
          <button type="button" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>
            Next
          </button>
        </div>
      )}
    </section>
  );
}
