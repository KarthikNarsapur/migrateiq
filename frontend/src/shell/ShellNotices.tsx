/**
 * News about an upload whose page the user has left. The region is always there, so that what is
 * put in it is announced (role="status"); nothing moves the focus. Texts are fixed: only a
 * correlation ID from a failure is shown (CLAUDE.md rule 7), never an error or a file name.
 */

import type { MouseEvent } from "react";
import { AlertIcon, CheckIcon, CloseIcon } from "../landing/icons";
import { pathFor } from "../router";

export type ShellNotice =
  | { readonly key: number; readonly kind: "uploaded"; readonly assessmentId: string }
  | { readonly key: number; readonly kind: "failed"; readonly correlationId: string | null };

export function ShellNotices({
  notices,
  onOpen,
  onDismiss,
}: {
  readonly notices: readonly ShellNotice[];
  readonly onOpen: (event: MouseEvent<HTMLAnchorElement>, notice: ShellNotice) => void;
  readonly onDismiss: (notice: ShellNotice) => void;
}) {
  return (
    <div className="app-notices" role="status" aria-atomic="false">
      {notices.map((notice) => (
        <div key={notice.key} className={notice.kind === "failed" ? "notice notice-error" : "notice"}>
          {notice.kind === "failed" ? <AlertIcon /> : <CheckIcon />}
          <div className="notice-body">
            {notice.kind === "uploaded" ? (
              <p>
                Your upload finished. The assessment starts when you open it.{" "}
                <a
                  className="app-notice-link"
                  href={pathFor({ name: "assessment", assessmentId: notice.assessmentId })}
                  onClick={(event) => onOpen(event, notice)}
                >
                  Open the assessment
                </a>
              </p>
            ) : (
              <>
                <p>Your upload did not finish. Start a new assessment to upload the file again.</p>
                {notice.correlationId !== null && (
                  <p className="muted">
                    Reference: <code>{notice.correlationId}</code>
                  </p>
                )}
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
      ))}
    </div>
  );
}
