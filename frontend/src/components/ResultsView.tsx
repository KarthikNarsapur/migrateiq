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
  ["Current monthly cost (as you entered it, USD)", "current_monthly", "money"],
  ["AWS on-demand, monthly", "aws_on_demand_monthly", "money"],
  ["AWS 1-year Savings Plan, monthly", "aws_one_year_sp_monthly", "money"],
  ["Monthly saving, on-demand", "saving_on_demand_monthly", "money"],
  ["Monthly saving, Savings Plan", "saving_one_year_sp_monthly", "money"],
  ["Saving, on-demand", "saving_on_demand_pct", "percent"],
  ["Saving, Savings Plan", "saving_one_year_sp_pct", "percent"],
  ["Annual saving, on-demand", "saving_on_demand_annual", "money"],
  ["Annual saving, Savings Plan", "saving_one_year_sp_annual", "money"],
];

const NO_COMPARISON = "No running servers to compare";
const EXCLUDED_CAP = 100;

const SUMMARY_ROWS: ReadonlyArray<readonly [string, string]> = [
  ["Servers in the inventory", "servers_total"],
  ["Servers priced (in the total)", "servers_priced"],
  ["Servers left out: powered off or suspended", "servers_excluded"],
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
  // A server with included === false is powered off or suspended: listed apart, in no total.
  const included = result.servers.filter((server) => server.included !== false);
  const excluded = result.servers.filter((server) => server.included === false);
  const pages = Math.max(1, Math.ceil(included.length / PAGE_SIZE));
  const visible = included.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  const comparable = result.tco.comparison_available !== false;
  // Results stored before the pilot defaults have no exclusion count: leave the row out.
  const summaryRows = SUMMARY_ROWS.filter(
    ([, key]) => key !== "servers_excluded" || result.tco[key] !== undefined || result.summary[key] !== undefined,
  );
  const licences = (result.licences ?? []).filter((line) => Number(line.servers) > 0);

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
                {(key.includes("_sp_") && !spAvailable) || (key.startsWith("saving_") && !comparable)
                  ? NOT_AVAILABLE
                  : kind === "money"
                    ? money(result.tco[key], currency)
                    : percent(result.tco[key])}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!comparable && <p><strong>{NO_COMPARISON}.</strong> There is no running server in the total, so there is no saving to show.</p>}
      {!spAvailable && <p className="muted">Savings Plan figures: {SP_UNAVAILABLE_REASON}.</p>}

      {result.serviceSummary && (
        <>
          <h3>Monthly cost by AWS service (On-Demand)</h3>
          <table>
            <thead>
              <tr>
                <th scope="col">Service</th>
                <th scope="col">Servers</th>
                <th scope="col">Monthly cost</th>
              </tr>
            </thead>
            <tbody>
              {result.serviceSummary.lines.map((line) => (
                <tr key={line.id}>
                  <th scope="row">{line.service}</th>
                  <td>{text(line.servers)}</td>
                  <td>{money(line.monthly, currency)}</td>
                </tr>
              ))}
              <tr>
                <th scope="row">Total (equals AWS on-demand, monthly)</th>
                <td />
                <td>{money(result.serviceSummary.totalMonthly, currency)}</td>
              </tr>
            </tbody>
          </table>
        </>
      )}

      {excluded.length > 0 && (
        <>
          <h3>Servers left out of the total: powered off or suspended</h3>
          <p>
            {excluded.length} {excluded.length === 1 ? "server is" : "servers are"} powered off or
            suspended, so {excluded.length === 1 ? "it is" : "they are"} not in any total on this
            page. If migrated, {excluded.length === 1 ? "it" : "they"} would add{" "}
            {money(result.tco.excluded_would_add_monthly, currency)} a month (On-Demand).
          </p>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Power state</th>
                  <th scope="col">vCPU</th>
                  <th scope="col">Memory (GB)</th>
                  <th scope="col">Storage (GB)</th>
                  <th scope="col">Would cost / month</th>
                </tr>
              </thead>
              <tbody>
                {excluded.slice(0, EXCLUDED_CAP).map((server, index) => (
                  <tr key={index}>
                    <td>{text(server.name)}</td>
                    <td>{text(server.power_state)}</td>
                    <td>{text(server.vcpu)}</td>
                    <td>{text(server.memory_gb)}</td>
                    <td>{text(server.storage_gb)}</td>
                    <td>{money(server.on_demand_monthly, currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {excluded.length > EXCLUDED_CAP && (
            <p className="muted">
              Showing the first {EXCLUDED_CAP} of {excluded.length}, and {excluded.length - EXCLUDED_CAP} more:
              see the CSV or PDF report for the full list.
            </p>
          )}
        </>
      )}

      {result.licences !== undefined && (
        <>
          <h3>Licences not included in the total</h3>
          {licences.length === 0 ? (
            <p className="muted">No servers were flagged.</p>
          ) : (
            <>
              <p className="muted">
                Prices are bring-your-own-licence. Servers in the total, by the licence that is not
                in their price:
              </p>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Licence</th>
                    <th scope="col">Servers</th>
                  </tr>
                </thead>
                <tbody>
                  {licences.map((line) => (
                    <tr key={line.id}>
                      <th scope="row">{line.label}</th>
                      <td>{text(line.servers)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </>
      )}

      <h3>Summary</h3>
      <table>
        <tbody>
          {summaryRows.map(([label, key]) => (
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
              <th scope="col">Storage provisioned (GB)</th>
              <th scope="col">Storage in use (GB)</th>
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
                <td>{text(server.storage_gb)}</td>
                <td>{text(server.storage_in_use_gb)}</td>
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
      <p className="muted">
        Storage is priced on the provisioned size. Storage in use is shown for information only.
      </p>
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
      {result.assumptions !== undefined && result.assumptions.length > 0 && (
        <>
          <h3>Assumptions</h3>
          <ul>
            {result.assumptions.map((item) => (
              <li key={item.id}>
                <strong>{item.value}</strong>: {item.text}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
