import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import type { AppConfig } from "../config";
import { HISTORY_DAYS, listAssessments, type AssessmentState, type History, type HistoryRow } from "../api/assessments";
import { AlertIcon, ArrowRightIcon, CheckIcon, ClockIcon, GaugeIcon, RefreshIcon } from "../landing/icons";
import { navigate, pathFor, type Route } from "../router";
import { isPlainClick } from "../shell/plainClick";
import { ErrorNotice } from "./ErrorNotice";
import { grouped } from "./format";
import { Notice } from "./Notice";

interface StatusView {
  readonly text: string;
  readonly tone: "neutral" | "success" | "error";
  readonly icon: ReactNode;
}

const ALERT = <AlertIcon className="icon icon-sm" />;

/** In step with what the assessment page says about each status (AssessmentScreen.tsx). */
const STATUS: Record<AssessmentState["status"], StatusView> = {
  PENDING: { text: "Not started. Open it to start.", tone: "neutral", icon: <ClockIcon className="icon icon-sm" /> },
  QUEUED: { text: "In progress", tone: "neutral", icon: <GaugeIcon className="icon icon-sm" /> },
  COMPLETED: { text: "Complete", tone: "success", icon: <CheckIcon className="icon icon-sm" /> },
  REJECTED: { text: "File not accepted", tone: "error", icon: ALERT },
  INVALID: { text: "File could not be read", tone: "error", icon: ALERT },
  FAILED: { text: "Could not be completed", tone: "error", icon: ALERT },
  EXPIRED: { text: "Expired before it finished", tone: "error", icon: ALERT },
};

/** The browser's time zone, and a month in letters: no doubt about which number is the day. */
const LOCAL_TIME = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" });

const counted = (n: number): string => `${n} ${n === 1 ? "assessment" : "assessments"}`;

function open(event: MouseEvent<HTMLAnchorElement>, route: Route): void {
  if (!isPlainClick(event)) return;
  event.preventDefault();
  navigate(route);
}

/** The visible label of a stacked row. Screen readers already get it from the column header. */
function CellLabel({ children }: { readonly children: string }) {
  return (
    <span className="cell-label" aria-hidden="true">
      {children}
    </span>
  );
}

function Row({ row }: { readonly row: HistoryRow }) {
  const status = STATUS[row.status];
  // Two uploads can have the same file name.
  const createdId = `created-${row.assessmentId}`;
  const route: Route = { name: "assessment", assessmentId: row.assessmentId };
  return (
    <tr role="row">
      <th role="rowheader" scope="row" className="history-file">
        <a href={pathFor(route)} aria-describedby={createdId} onClick={(event) => open(event, route)}>
          <bdi>{row.fileName}</bdi>
        </a>
      </th>
      <td role="cell">
        <CellLabel>Created</CellLabel>
        <time id={createdId} dateTime={row.createdAt}>{LOCAL_TIME.format(new Date(row.createdAt))}</time>
      </td>
      <td role="cell">
        <CellLabel>Status</CellLabel>
        <span className={`history-status history-status-${status.tone}`}>
          {status.icon}
          <span>{status.text}</span>
        </span>
      </td>
      <td role="cell" className="num">
        <CellLabel>Servers</CellLabel>
        {row.serversTotal !== null ? (
          grouped(row.serversTotal)
        ) : (
          <span>
            <span aria-hidden="true">–</span>
            <span className="visually-hidden">Not available</span>
          </span>
        )}
      </td>
    </tr>
  );
}

/**
 * The assessments of the last days. Loaded when the page is opened and on Refresh, never by itself,
 * and kept only while the page is shown.
 */
export function HistoryScreen({ config, onNew }: { readonly config: AppConfig; readonly onNew: () => void }) {
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const refreshButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    // Aborted by the next refresh, by leaving the page and by the end of the session: an answer that
    // still arrives is ignored.
    const controller = new AbortController();
    const { signal } = controller;
    listAssessments(config, signal)
      .then((next) => {
        if (signal.aborted) return;
        setHistory(next);
        setLoading(false);
      })
      .catch((caught: unknown) => {
        if (signal.aborted) return;
        setError(caught);
        setLoading(false);
      });
    return () => controller.abort();
  }, [config, attempt]);

  function refresh(): void {
    setError(null);
    setLoading(true);
    setAttempt((n) => n + 1);
  }

  const rows = history?.rows ?? [];
  const incomplete = history !== null && (history.truncated || history.skipped > 0);
  // Said with the count, so that the warnings below are announced too.
  const warnings = [
    history?.truncated === true ? " This list may be incomplete." : "",
    history !== null && history.skipped > 0 ? ` ${counted(history.skipped)} could not be shown.` : "",
  ].join("");
  const summary = loading
    ? "Loading your assessments…"
    : error !== null || history === null
      ? ""
      : rows.length > 0
        ? `Showing ${counted(rows.length)}${rows.length > 1 ? ", newest first" : ""}.${warnings}`
        : `No assessments to show.${warnings}`;
  return (
    <div className="screen">
      <header className="page-head history-head">
        <div className="page-head-text">
          <h1>History</h1>
          <p className="muted">
            On-Prem to AWS assessments from the last {HISTORY_DAYS} days. Times are in your local time
            zone.
          </p>
        </div>
        <div className="actions">
          <button ref={refreshButton} type="button" className="lp-btn btn-secondary" onClick={refresh}>
            <RefreshIcon className="icon icon-sm" />
            Refresh
          </button>
        </div>
      </header>

      <div className="history-summary">
        {loading && <span className="spinner" aria-hidden="true" />}
        <p role="status">{summary}</p>
      </div>

      {error !== null && (
        <>
          <ErrorNotice error={error} context="history" />
          <div className="actions">
            <button
              type="button"
              className="lp-btn btn-secondary"
              onClick={() => {
                // This button goes away.
                refreshButton.current?.focus();
                refresh();
              }}
            >
              Try again
            </button>
          </div>
          {rows.length > 0 && <p className="muted">The list below is from before this refresh.</p>}
        </>
      )}

      {history?.truncated === true && (
        <Notice>
          <p>
            Some assessments from the last {HISTORY_DAYS} days may be
            missing, newer ones included.
          </p>
        </Notice>
      )}
      {history !== null && history.skipped > 0 && (
        <Notice>
          <p>{counted(history.skipped)} could not be shown, because the details received were not valid.</p>
        </Notice>
      )}

      {rows.length > 0 && (
        // The roles are the elements' own. Said again because the stacked layout changes `display`,
        // and some browsers then drop them.
        <div className="lp-card history-card">
          <table role="table" className="data-table history-table" aria-label="Assessments">
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">
                  File
                </th>
                <th role="columnheader" scope="col">
                  Created
                </th>
                <th role="columnheader" scope="col">
                  Status
                </th>
                <th role="columnheader" scope="col" className="num">
                  Servers
                </th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {rows.map((row) => (
                <Row key={row.assessmentId} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {history !== null && rows.length === 0 && error === null && (
        <section className="lp-card history-empty">
          <span className="lp-icon-tile">
            <ClockIcon />
          </span>
          {!incomplete && <h2>No assessments in the last {HISTORY_DAYS} days</h2>}
          <p>Upload a server inventory to get a sized and priced AWS plan. It is then listed here.</p>
          <button type="button" className="lp-btn lp-btn-primary" onClick={onNew}>
            Start a new assessment
            <ArrowRightIcon className="icon icon-sm" />
          </button>
        </section>
      )}
    </div>
  );
}
