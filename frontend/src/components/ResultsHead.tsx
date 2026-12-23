import { useState } from "react";
import { downloadReport, getReportLink, type ReportFormat } from "../api/reports";
import type { AppConfig } from "../config";
import { DownloadIcon } from "../landing/icons";
import { ErrorNotice } from "./ErrorNotice";

/** The title of the results, with the reports to download. */
export function ResultsHead({
  config,
  assessmentId,
  reports = true,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  /** Whether the assessment has reports. */
  readonly reports?: boolean;
}) {
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function download(format: ReportFormat): Promise<void> {
    setError(null);
    setDownloading(true);
    try {
      // Same tab: the attachment response downloads without unloading the page or the session.
      await downloadReport(() => getReportLink(config, assessmentId, format));
    } catch (caught) {
      setError(caught);
    } finally {
      setDownloading(false);
    }
  }

  return (
    <>
      <div className="results-head">
        <h2 id="results-heading">Results</h2>
        {reports ? (
          <div className="actions">
            <button
              type="button"
              className="lp-btn lp-btn-primary"
              disabled={downloading}
              onClick={() => void download("pdf")}
            >
              <DownloadIcon className="icon icon-sm" />
              Download PDF report
            </button>
            <button
              type="button"
              className="lp-btn btn-secondary"
              disabled={downloading}
              onClick={() => void download("csv")}
            >
              <DownloadIcon className="icon icon-sm" />
              Download CSV report
            </button>
          </div>
        ) : (
          <p className="muted">This assessment has no report. Upload the file again to get one.</p>
        )}
      </div>
      {error !== null && <ErrorNotice error={error} context="report" />}
    </>
  );
}
