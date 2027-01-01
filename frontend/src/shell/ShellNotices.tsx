/**
 * News about an assessment whose page the user has left. The region is always there, so that what is
 * put in it is announced (role="status"); nothing moves the focus. Texts are fixed: of a failure only
 * a correlation ID is shown (CLAUDE.md rule 7), never an error. A file name is untrusted: text only.
 */

import type { MouseEvent } from "react";
import { AlertIcon, CheckIcon, ClockIcon, CloseIcon } from "../landing/icons";
import { UPLOAD_LIMIT_REACHED } from "../messages";
import { pathFor } from "../router";
import type { TrackerNotice } from "../tracker/tracker";

/** More would cover a small screen. The others follow as these are dismissed. */
const MAX_SHOWN = 2;

type AssessmentNotice = Exclude<TrackerNotice, { kind: "upload_failed" }>;

const TEXT: Record<AssessmentNotice["kind"], string> = {
  complete: "Assessment complete",
  incomplete: "Assessment did not complete",
  slow: "Assessment is taking longer than expected",
  needs_cost: "Assessment needs its monthly cost and AWS Region again",
  needs_region: "Assessment needs an AWS Region to move to",
  unknown: "The progress of an assessment could not be checked",
};

function icon(kind: TrackerNotice["kind"]) {
  return kind === "complete" ? <CheckIcon /> : ["slow", "needs_cost", "needs_region"].includes(kind) ? <ClockIcon /> : <AlertIcon />;
}

export function ShellNotices({
  notices,
  onOpen,
  onDismiss,
}: {
  readonly notices: readonly TrackerNotice[];
  readonly onOpen: (event: MouseEvent<HTMLAnchorElement>, assessmentId: string) => void;
  readonly onDismiss: (notice: TrackerNotice) => void;
}) {
  return (
    <div className="app-notices" role="status" aria-atomic="false">
      {notices.slice(0, MAX_SHOWN).map((notice) => {
        const bad = notice.kind === "incomplete" || notice.kind === "upload_failed";
        return (
          <div key={notice.key} className={bad ? "notice notice-error" : "notice"}>
            {icon(notice.kind)}
            <div className="notice-body">
              {notice.kind === "upload_failed" ? (
                <>
                  <p>
                    Your upload did not finish.{" "}
                    {notice.limitReached ? UPLOAD_LIMIT_REACHED : "Start a new assessment to upload the file again."}
                  </p>
                  {notice.correlationId !== null && (
                    <p className="muted">
                      Reference: <code>{notice.correlationId}</code>
                    </p>
                  )}
                </>
              ) : (
                <>
                  <p className="app-notice-text">
                    <strong>{TEXT[notice.kind]}</strong>
                    {notice.fileName !== null && (
                      <>
                        : <bdi>{notice.fileName}</bdi>
                      </>
                    )}
                  </p>
                  <a
                    className="app-notice-link"
                    href={pathFor({ name: "assessment", assessmentId: notice.assessmentId })}
                    onClick={(event) => onOpen(event, notice.assessmentId)}
                  >
                    Open the assessment
                  </a>
                </>
              )}
            </div>
            <button
              type="button"
              className="lp-btn btn-ghost btn-icon"
              aria-label="Dismiss"
              onClick={() => onDismiss(notice)}
            >
              <CloseIcon />
            </button>
          </div>
        );
      })}
    </div>
  );
}
