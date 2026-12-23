import { useState, type ReactNode } from "react";
import type { AppConfig } from "../config";
import type { AssessmentResult, Cell } from "../api/assessments";
import { downloadReport, getReportLink, type ReportFormat } from "../api/reports";
import { DownloadIcon } from "../landing/icons";
import { ErrorNotice } from "./ErrorNotice";
import { grouped } from "./format";
import { NOTE_TEXT, STATUS_TEXT, wordsFor } from "./serverText";

export const PAGE_SIZE = 100;

function text(value: Value): string {
  if (value === undefined || value === null) return "—";
  if (Array.isArray(value)) return value.length === 0 ? "—" : value.join("; ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

type Value = Cell | readonly string[] | undefined;

/** Space in use is measured in MiB, so its GB have up to 10 decimals. */
const oneDecimal = (value: Value): string =>
  text(typeof value === "number" ? Math.round(value * 10) / 10 : value);

/** The codes of a server row, in the words of the reports. */
function inWords(value: Value, words: Readonly<Record<string, string>>): Value {
  if (typeof value === "string") return wordsFor(value, words);
  return Array.isArray(value) ? value.map((code: string) => wordsFor(code, words)) : value;
}

export function money(value: Value, currency: string): string {
  if (typeof value !== "string" && typeof value !== "number") return "—";
  return `${currency} ${grouped(value)}`;
}

/** A number of servers; other values (a missing one, Yes or No) read as everywhere else. */
function countText(value: Value): string {
  return typeof value === "string" || typeof value === "number" ? grouped(value) : text(value);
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

/** A titled card. The title is a heading, so the page can be scanned by headings. */
export function Panel({
  title,
  wide = false,
  children,
}: {
  readonly title: string;
  readonly wide?: boolean;
  readonly children: ReactNode;
}) {
  return (
    <div className={wide ? "lp-card panel panel-wide" : "lp-card panel"}>
      <h3>{title}</h3>
      {children}
    </div>
  );
}

/** A wide table scrolls in its own box, never the page; focusable so the keyboard can scroll it. */
export function TableScroll({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>
      {children}
    </div>
  );
}

/** Nothing while there is one page. */
export function Pager({
  page,
  pages,
  onPage,
}: {
  readonly page: number;
  readonly pages: number;
  readonly onPage: (page: number) => void;
}) {
  if (pages <= 1) return null;
  return (
    <div className="actions">
      <button type="button" className="lp-btn btn-secondary" disabled={page === 0} onClick={() => onPage(page - 1)}>
        Previous
      </button>
      <span className="muted">
        Page {page + 1} of {pages}
      </span>
      <button
        type="button"
        className="lp-btn btn-secondary"
        disabled={page >= pages - 1}
        onClick={() => onPage(page + 1)}
      >
        Next
      </button>
    </div>
  );
}

const SERIES = 4;

function seriesClass(index: number): string {
  return `series-${Math.min(index, SERIES - 1) + 1}`;
}

/**
 * The service lines as shares of one bar. Decorative: the table next to it has the figures. Left
 * out unless every line is a plain amount. Widths are SVG attributes: the CSP forbids styles.
 */
function ServiceBar({ amounts }: { readonly amounts: readonly number[] }) {
  const total = amounts.reduce((sum, amount) => sum + amount, 0);
  if (!amounts.every((amount) => amount >= 0) || !(total > 0) || !Number.isFinite(total)) return null;
  return (
    <svg className="service-bar" aria-hidden="true" focusable="false" width="100%" height="12">
      {amounts.map((amount, index) => {
        const before = amounts.slice(0, index).reduce((sum, a) => sum + a, 0);
        return (
          <rect
            key={index}
            className={seriesClass(index)}
            x={`${(before / total) * 100}%`}
            width={`${(amount / total) * 100}%`}
            height="12"
          />
        );
      })}
    </svg>
  );
}

/** For the width of a bar segment only; every figure shown comes from the string itself. */
function amountOf(value: Cell): number {
  return typeof value === "string" && value.trim() !== "" ? Number(value) : typeof value === "number" ? value : NaN;
}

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

  /** One comparison figure as shown everywhere on the page: withheld ones read "Not available". */
  function tcoText(key: string, kind: "money" | "percent"): string {
    if ((key.includes("_sp_") && !spAvailable) || (key.startsWith("saving_") && !comparable)) {
      return NOT_AVAILABLE;
    }
    return kind === "money" ? money(result.tco[key], currency) : percent(result.tco[key]);
  }
  const count = (key: string): Value => result.summary[key] ?? result.tco[key];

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
    <section className="results" aria-labelledby="results-heading">
      <div className="results-head">
        <h2 id="results-heading">Results</h2>
        <div className="actions">
          <button
            type="button"
            className="lp-btn lp-btn-primary"
            disabled={downloading !== null}
            onClick={() => void download("pdf")}
          >
            <DownloadIcon className="icon icon-sm" />
            Download PDF report
          </button>
          <button
            type="button"
            className="lp-btn btn-secondary"
            disabled={downloading !== null}
            onClick={() => void download("csv")}
          >
            <DownloadIcon className="icon icon-sm" />
            Download CSV report
          </button>
        </div>
      </div>
      {error !== null && <ErrorNotice error={error} context="report" />}

      {result.pricingRegion && (
        <p className="results-region">
          AWS prices for{" "}
          <strong>
            {result.pricingRegion.name}, <span className="nowrap">{result.pricingRegion.code}</span>
          </strong>
        </p>
      )}

      <dl className="tiles">
        <div className="lp-card tile tile-main">
          <dt>AWS on-demand, monthly</dt>
          <dd>{tcoText("aws_on_demand_monthly", "money")}</dd>
        </div>
        <div className="lp-card tile">
          <dt>Current monthly cost</dt>
          <dd>{tcoText("current_monthly", "money")}</dd>
          <dd className="tile-note">As you entered it</dd>
        </div>
        <div className="lp-card tile">
          <dt>Monthly saving, on-demand</dt>
          <dd>{tcoText("saving_on_demand_monthly", "money")}</dd>
          {comparable && (result.tco.saving_on_demand_pct ?? null) !== null && (
            <dd className="tile-note">{tcoText("saving_on_demand_pct", "percent")} of the current cost</dd>
          )}
        </div>
        <div className="lp-card tile">
          <dt>Servers in the total</dt>
          <dd>{countText(count("servers_priced"))}</dd>
          <dd className="tile-note">{countText(count("servers_total"))} in the inventory</dd>
        </div>
      </dl>

      <div className="panels">
        <Panel title="Cost comparison">
          <table className="key-values">
            <tbody>
              {TCO_ROWS.map(([label, key, kind]) => (
                <tr key={key}>
                  <th scope="row">{label}</th>
                  <td>{tcoText(key, kind)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!comparable && (
            <p>
              <strong>{NO_COMPARISON}.</strong> There is no running server in the total, so there is
              no saving to show.
            </p>
          )}
          {!spAvailable && <p className="muted">Savings Plan figures: {SP_UNAVAILABLE_REASON}.</p>}
        </Panel>

        <Panel title="Summary">
          <table className="key-values">
            <tbody>
              {summaryRows.map(([label, key]) => (
                <tr key={key}>
                  <th scope="row">{label}</th>
                  <td>{countText(count(key))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>

        {result.serviceSummary && (
          <Panel title="Monthly cost by AWS service (On-Demand)">
            <ServiceBar amounts={result.serviceSummary.lines.map((line) => amountOf(line.monthly))} />
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Service</th>
                  <th scope="col" className="num">
                    Servers
                  </th>
                  <th scope="col" className="num">
                    Monthly cost
                  </th>
                </tr>
              </thead>
              <tbody>
                {result.serviceSummary.lines.map((line, index) => (
                  <tr key={line.id}>
                    <th scope="row">
                      <span className={`swatch ${seriesClass(index)}`} aria-hidden="true" />
                      {line.service}
                    </th>
                    <td className="num">{countText(line.servers)}</td>
                    <td className="num">{money(line.monthly, currency)}</td>
                  </tr>
                ))}
                <tr className="total-row">
                  <th scope="row">Total (equals AWS on-demand, monthly)</th>
                  <td />
                  <td className="num">{money(result.serviceSummary.totalMonthly, currency)}</td>
                </tr>
              </tbody>
            </table>
          </Panel>
        )}

        {result.licences !== undefined && (
          <Panel title="Licences not included in the total">
            {licences.length === 0 ? (
              <p className="muted">No servers were flagged.</p>
            ) : (
              <>
                <p className="muted">
                  Prices are bring-your-own-licence. Servers in the total, by the licence that is not
                  in their price:
                </p>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">Licence</th>
                      <th scope="col" className="num">
                        Servers
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {licences.map((line) => (
                      <tr key={line.id}>
                        <th scope="row">{line.label}</th>
                        <td className="num">{countText(line.servers)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </Panel>
        )}

        {excluded.length > 0 && (
          <Panel title="Servers left out of the total: powered off or suspended" wide>
            <p>
              {grouped(excluded.length)} {excluded.length === 1 ? "server is" : "servers are"} powered off or
              suspended, so {excluded.length === 1 ? "it is" : "they are"} not in any total on this
              page. If migrated, {excluded.length === 1 ? "it" : "they"} would add{" "}
              {money(result.tco.excluded_would_add_monthly, currency)} a month (On-Demand).
            </p>
            <TableScroll label="Servers left out of the total">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">Name</th>
                    <th scope="col">Power state</th>
                    <th scope="col" className="num">
                      vCPU
                    </th>
                    <th scope="col" className="num">
                      Memory (GB)
                    </th>
                    <th scope="col" className="num">
                      Storage (GB)
                    </th>
                    <th scope="col" className="num">
                      Would cost / month
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {excluded.slice(0, EXCLUDED_CAP).map((server, index) => (
                    <tr key={index}>
                      <td className="cell-name">{text(server.name)}</td>
                      <td>{text(server.power_state)}</td>
                      <td className="num">{text(server.vcpu)}</td>
                      <td className="num">{text(server.memory_gb)}</td>
                      <td className="num">{text(server.storage_gb)}</td>
                      <td className="num">{money(server.on_demand_monthly, currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
            {excluded.length > EXCLUDED_CAP && (
              <p className="muted">
                Showing the first {EXCLUDED_CAP} of {grouped(excluded.length)}, and{" "}
                {grouped(excluded.length - EXCLUDED_CAP)} more: see the CSV or PDF report for the full list.
              </p>
            )}
          </Panel>
        )}

        <Panel title="Servers" wide>
          <TableScroll label="Servers">
            <table className="data-table servers-table">
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">OS</th>
                  <th scope="col" className="num">
                    vCPU
                  </th>
                  <th scope="col" className="num">
                    Memory (GB)
                  </th>
                  <th scope="col" className="num">
                    Storage provisioned (GB)
                  </th>
                  <th scope="col" className="num">
                    Storage in use (GB)
                  </th>
                  <th scope="col">Status</th>
                  <th scope="col">Instance type</th>
                  <th scope="col">Confidence</th>
                  <th scope="col" className="num">
                    On-demand / month
                  </th>
                  <th scope="col" className="num">
                    Savings Plan / month
                  </th>
                  <th scope="col">Notes</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((server, index) => (
                  <tr key={page * PAGE_SIZE + index}>
                    <td className="cell-name">{text(server.name)}</td>
                    <td className="cell-os">{text(server.os)}</td>
                    <td className="num">{text(server.vcpu)}</td>
                    <td className="num">{text(server.memory_gb)}</td>
                    <td className="num">{text(server.storage_gb)}</td>
                    <td className="num">{oneDecimal(server.storage_in_use_gb)}</td>
                    <td>{text(inWords(server.status, STATUS_TEXT))}</td>
                    <td>
                      {server.instance_type ? (
                        <span className="lp-chip">{text(server.instance_type)}</span>
                      ) : (
                        text(server.instance_type)
                      )}
                    </td>
                    <td>{text(server.confidence)}</td>
                    <td className="num">{money(server.on_demand_monthly, currency)}</td>
                    <td className="num">
                      {spAvailable ? money(server.one_year_sp_monthly, currency) : NOT_AVAILABLE}
                    </td>
                    <td className="cell-notes">{text(inWords(server.notes, NOTE_TEXT))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
          <p className="muted">
            Storage is priced on the provisioned size. Storage in use is shown for information only.
          </p>
          <Pager page={page} pages={pages} onPage={setPage} />
        </Panel>

        {result.assumptions !== undefined && result.assumptions.length > 0 && (
          <Panel title="Assumptions" wide>
            <ul className="assumptions">
              {result.assumptions.map((item) => (
                <li key={item.id}>
                  <strong>{item.value}</strong>: {item.text}
                </li>
              ))}
            </ul>
          </Panel>
        )}
      </div>
    </section>
  );
}
