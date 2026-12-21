import { useEffect, useRef, useState, type FormEvent } from "react";
import type { AppConfig } from "../config";
import { deleteAssessment, type AssessmentState } from "../api/assessments";
import { pollAssessment, type PollOutcome } from "../api/poller";
import { normaliseMonthlyCost } from "../upload/guard";
import { ErrorNotice } from "./ErrorNotice";
import { ResultsView } from "./ResultsView";

const STATUS_TEXT: Record<AssessmentState["status"], string> = {
  PENDING: "Waiting for the malware scan to finish…",
  QUEUED: "Assessing the inventory…",
  COMPLETED: "Assessment complete.",
  REJECTED: "The file could not be accepted.",
  INVALID: "The file could not be read as an inventory.",
  FAILED: "The assessment could not be completed. Upload the file again to retry.",
  EXPIRED: "The assessment expired before it finished. Upload the file again to retry.",
};

export function AssessmentScreen({
  config,
  assessmentId,
  initialCost,
  onNew,
  onDeleted,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly initialCost: string | null;
  readonly onNew: () => void;
  /** Called once the assessment has been deleted: the screen has nothing left to show. */
  readonly onDeleted: () => void;
}) {
  const [cost, setCost] = useState<string | null>(initialCost);
  const [costInput, setCostInput] = useState("");
  const [costProblem, setCostProblem] = useState(false);
  const [state, setState] = useState<AssessmentState | null>(null);
  const [outcome, setOutcome] = useState<PollOutcome | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const [deleteStep, setDeleteStep] = useState<"idle" | "confirm" | "deleting">("idle");
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const cancelDelete = useRef<HTMLButtonElement>(null);

  // The confirm step takes the focus on its safe choice, so Enter or Space cannot delete by accident.
  useEffect(() => {
    if (deleteStep === "confirm") cancelDelete.current?.focus();
  }, [deleteStep]);

  useEffect(() => {
    const controller = new AbortController();
    pollAssessment(config, assessmentId, cost, setState, controller.signal)
      .then(setOutcome)
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setError(caught);
      });
    return () => controller.abort();
  }, [config, assessmentId, cost, attempt]);

  function retry(): void {
    setOutcome(null);
    setError(null);
    setAttempt((n) => n + 1);
  }

  function submitCost(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const value = normaliseMonthlyCost(costInput);
    setCostProblem(value === null);
    if (value !== null) {
      setOutcome(null);
      setError(null);
      setCost(value);
    }
  }

  function confirmDelete(): void {
    setDeleteStep("deleting");
    setDeleteError(null);
    deleteAssessment(config, assessmentId)
      .then(onDeleted)
      .catch((caught: unknown) => {
        setDeleteError(caught);
        setDeleteStep("idle");
      });
  }

  const settled = outcome?.kind === "settled" ? outcome.state : null;
  return (
    <section aria-labelledby="assessment-heading">
      <h2 id="assessment-heading">Assessment</h2>
      <p className="muted">
        ID: <code>{assessmentId}</code>
      </p>
      {state !== null && (
        <p role="status" className={settled === null ? "busy" : undefined}>
          {STATUS_TEXT[state.status]}
        </p>
      )}
      {state === null && error === null && <p role="status">Loading…</p>}

      {settled?.status === "INVALID" && settled.errors.length > 0 && (
        <details>
          <summary>Problems found ({settled.errors.length})</summary>
          <ul>
            {settled.errors.map((code, index) => (
              <li key={index}>
                <code>{code}</code>
              </li>
            ))}
          </ul>
        </details>
      )}

      {settled?.status === "COMPLETED" && settled.result !== null && (
        <ResultsView config={config} assessmentId={assessmentId} result={settled.result} />
      )}

      {outcome?.kind === "needs_cost" && (
        <form onSubmit={submitCost} noValidate>
          <p>This assessment has not started yet. Enter the current monthly cost to start it.</p>
          <label htmlFor="resume-cost">Current monthly cost (USD)</label>
          <input
            id="resume-cost"
            type="text"
            inputMode="decimal"
            autoComplete="off"
            maxLength={15}
            value={costInput}
            onChange={(event) => setCostInput(event.target.value)}
          />
          <button type="submit">Start</button>
          {costProblem && (
            <div className="notice notice-error" role="alert">
              <p>Enter a plain number, for example 12500 or 12500.50.</p>
            </div>
          )}
        </form>
      )}

      {outcome?.kind === "timed_out" && (
        <div className="notice">
          <p>This is taking longer than expected. Check again later.</p>
          <button type="button" onClick={retry}>
            Check again
          </button>
        </div>
      )}

      {error !== null && (
        <>
          <ErrorNotice error={error} />
          <button type="button" onClick={retry}>
            Try again
          </button>
        </>
      )}

      {deleteError !== null && <ErrorNotice error={deleteError} context="delete" />}

      {deleteStep === "idle" ? (
        <div className="actions">
          <button type="button" onClick={onNew}>
            New assessment
          </button>
          {/* Only once nothing can still write for it: the backend refuses running ones anyway. */}
          {settled !== null && (
            <button type="button" onClick={() => setDeleteStep("confirm")}>
              Delete assessment
            </button>
          )}
        </div>
      ) : (
        <div className="notice" role="alertdialog" aria-labelledby="delete-question">
          <p id="delete-question">
            Delete this assessment? The uploaded file, the result and the reports are removed. This
            cannot be undone.
          </p>
          <div className="actions">
            <button type="button" onClick={confirmDelete} disabled={deleteStep === "deleting"}>
              {deleteStep === "deleting" ? "Deleting…" : "Yes, delete"}
            </button>
            <button
              ref={cancelDelete}
              type="button"
              onClick={() => setDeleteStep("idle")}
              disabled={deleteStep === "deleting"}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
