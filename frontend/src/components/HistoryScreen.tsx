import { useEffect, useRef, useState, type ReactNode } from "react";
import { HISTORY_DAYS, type AssessmentState, type History, type HistoryRow } from "../api/assessments";
import { AlertIcon, ArrowRightIcon, CheckIcon, ClockIcon, GaugeIcon, RefreshIcon } from "../landing/icons";
import { RouteLink } from "../shell/RouteLink";
import type { AssessmentTracker, TrackedAssessment } from "../tracker/tracker";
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
  READING: { text: "Reading your account", tone: "neutral", icon: <GaugeIcon className="icon icon-sm" /> },
  PENDING: { text: "Not started. Open it to start.", tone: "neutral", icon: <ClockIcon className="icon icon-sm" /> },
  QUEUED: { text: "In progress", tone: "neutral", icon: <GaugeIcon className="icon icon-sm" /> },
  COMPLETED: { text: "Complete", tone: "success", icon: <CheckIcon className="icon icon-sm" /> },
  REJECTED: { text: "File not accepted", tone: "error", icon: ALERT },
  INVALID: { text: "File could not be read", tone: "error", icon: ALERT },
  FAILED: { text: "Could not be completed", tone: "error", icon: ALERT },
  EXPIRED: { text: "Expired before it finished", tone: "error", icon: ALERT },
};

/** The service lists it as not started: only this session knows that its file did not get there. */
const UPLOAD_FAILED: StatusView = { text: "Upload may not have finished. Upload the file again.", tone: "error", icon: ALERT };

/** The tracker follows an assessment that the list, loaded once, may show in an earlier state. */
function statusOf(row: HistoryRow, tracked: TrackedAssessment | undefined, uploadFailed: boolean): StatusView {
  const listed = uploadFailed && row.status === "PENDING" ? UPLOAD_FAILED : STATUS[row.status];
  if (tracked === undefined || !["READING", "PENDING", "QUEUED"].includes(row.status)) return listed;
  if (tracked.final !== null) return STATUS[tracked.final];
  if (tracked.phase === "uploading") return { ...STATUS.QUEUED, text: "Uploading the file" };
  if (tracked.state?.status === "READING") return STATUS.READING;
  if (tracked.state !== null && tracked.state.status !== "PENDING") return STATUS.QUEUED;
  return tracked.running ? { ...STATUS.QUEUED, text: "Waiting for the malware scan" } : listed;
}

/** The browser's time zone, and a month in letters: no doubt about which number is the day. */
const LOCAL_TIME = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" });

const WORDS = {
  servers: {
    option: "On-Prem to AWS",
    empty: "Your assessments are listed here once you have uploaded a server list.",
  },
  aws_account: {
    option: "AWS to AWS",
    empty: "Your assessments are listed here once you have started one for an AWS account.",
  },
  azure_estate: {
    option: "Azure to AWS",
    empty: "Your assessments are listed here once you have started one for an Azure estate.",
  },
  gcp_estate: {
    option: "GCP to AWS",
    empty: "Your assessments are listed here once you have started one for a Google Cloud estate.",
  },
} as const;

const counted = (n: number): string => `${n} ${n === 1 ? "assessment" : "assessments"}`;

/** The visible label of a stacked row. Screen readers already get it from the column header. */
function CellLabel({ children }: { readonly children: string }) {
  return (
    <span className="cell-label" aria-hidden="true">
      {children}
    </span>
  );
}

function Row({
  row,
  tracked,
  uploadFailed,
}: {
  readonly row: HistoryRow;
  readonly tracked: TrackedAssessment | undefined;
  readonly uploadFailed: boolean;
}) {
  const found = statusOf(row, tracked, uploadFailed);
  const status = found === STATUS.READING && row.kind === "azure_estate" ? { ...found, text: "Reading your subscriptions" } : found;
  // Two uploads can have the same file name.
  const createdId = `created-${row.assessmentId}`;
  return (
    <tr role="row">
      <th role="rowheader" scope="row" className="history-file">
        <RouteLink to={{ name: "assessment", assessmentId: row.assessmentId }} aria-describedby={createdId}>
          <bdi>{row.fileName}</bdi>
        </RouteLink>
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
 * The assessments of one kind of the last days: the service sends all kinds in one list. Loaded when the page is opened and on Refresh, never by itself,
 * and kept only while the page is shown. The status of an assessment that the tracker follows is live.
 */
export function HistoryScreen({
  kind,
  tracker,
  assessments,
  failedUploads,
  onNew,
}: {
  readonly kind: HistoryRow["kind"];
  readonly tracker: AssessmentTracker;
  readonly assessments: readonly TrackedAssessment[];
  readonly failedUploads: ReadonlySet<string>;
  readonly onNew: () => void;
}) {
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const refreshButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    // Aborted by the next refresh, by leaving the page and by the end of the session: an answer that
    // still arrives is ignored. (The session's own first request, which this may share, goes on.)
    const controller = new AbortController();
    const { signal } = controller;
    tracker
      .history(signal, attempt > 0)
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
  }, [tracker, attempt]);

  function refresh(): void {
    setError(null);
    setLoading(true);
    setAttempt((n) => n + 1);
  }

  const { option, empty } = WORDS[kind];
  const rows = history?.rows.filter((row) => row.kind === kind) ?? [];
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
        : incomplete
          ? `No ${option} assessments among the ones we received.${warnings}`
          : "No assessments to show.";
  return (
    <div className="screen">
      <header className="page-head history-head">
        <div className="page-head-text">
          <h1>{option} history</h1>
          <p className="muted">
            Assessments from the last {HISTORY_DAYS} days. Times are in your local time zone.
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
          <table role="table" className="data-table history-table" aria-label={`${option} assessments`}>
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
                <Row
                  key={row.assessmentId}
                  row={row}
                  tracked={assessments.find((a) => a.assessmentId === row.assessmentId)}
                  uploadFailed={failedUploads.has(row.assessmentId)}
                />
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
          {incomplete ? (
            <p>There may be some that are missing from this list.</p>
          ) : (
            <>
              <h2>
                No {option} assessments in the last {HISTORY_DAYS} days
              </h2>
              <p>{empty}</p>
            </>
          )}
          <button type="button" className="lp-btn lp-btn-primary" onClick={onNew}>
            Start a new assessment
            <ArrowRightIcon className="icon icon-sm" />
          </button>
        </section>
      )}
    </div>
  );
}
