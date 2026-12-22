import { useEffect, useRef, useState, type FormEvent } from "react";
import type { AppConfig } from "../config";
import { deleteAssessment, type AssessmentState } from "../api/assessments";
import { pollAssessment, type PollOutcome } from "../api/poller";
import { AlertIcon, CheckIcon, PlusIcon, TrashIcon } from "../landing/icons";
import { normaliseMonthlyCost } from "../upload/guard";
import { ErrorNotice } from "./ErrorNotice";
import { Notice } from "./Notice";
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

const STAGES = ["Malware scan", "Sizing and pricing", "Results"] as const;

/** Where a running assessment is. The status line above it says the same in words. */
function Stages({ current }: { readonly current: number }) {
  return (
    <ol className="stages" aria-label="Progress">
      {STAGES.map((stage, index) => (
        <li
          key={stage}
          className={index < current ? "stage stage-done" : index === current ? "stage stage-current" : "stage"}
          aria-current={index === current ? "step" : undefined}
        >
          <span className="step-number" aria-hidden="true">
            {index < current ? <CheckIcon className="icon icon-sm" /> : index + 1}
          </span>
          <span>
            {stage}
            {index < current && <span className="visually-hidden"> (done)</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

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
  const [typedCost, setTypedCost] = useState<string | null>(null);
  // initialCost can still arrive while the screen is open, when its upload finishes (App.tsx).
  const cost = typedCost ?? initialCost;
  const [costInput, setCostInput] = useState("");
  const [costProblem, setCostProblem] = useState(false);
  const [state, setState] = useState<AssessmentState | null>(null);
  const [outcome, setOutcome] = useState<PollOutcome | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const [deleteStep, setDeleteStep] = useState<"idle" | "confirm" | "deleting">("idle");
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const cancelDelete = useRef<HTMLButtonElement>(null);
  const openDelete = useRef<HTMLButtonElement>(null);
  const asked = useRef(false);
  const statusCard = useRef<HTMLDivElement>(null);
  const inCostForm = useRef(false);
  // Another cost starts another poll (below): what the last one ended with no longer holds.
  const [polledCost, setPolledCost] = useState(cost);
  if (polledCost !== cost) {
    setPolledCost(cost);
    setOutcome(null);
    setError(null);
  }

  // The confirm step takes the focus on its safe choice, so Enter or Space cannot delete by accident;
  // when it closes, the focus goes back to the button that opened it.
  useEffect(() => {
    if (deleteStep === "confirm") {
      asked.current = true;
      cancelDelete.current?.focus();
    } else if (deleteStep === "idle" && asked.current) {
      asked.current = false;
      openDelete.current?.focus();
    }
  }, [deleteStep]);

  useEffect(() => {
    const controller = new AbortController();
    // A request that was under way when its poll was replaced can still be answered.
    const ifCurrent =
      <T,>(set: (value: T) => void) =>
      (value: T): void => {
        if (!controller.signal.aborted) set(value);
      };
    pollAssessment(config, assessmentId, cost, ifCurrent(setState), controller.signal)
      .then(ifCurrent(setOutcome))
      .catch(ifCurrent(setError));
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
      setTypedCost(value);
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
  const needsCost = outcome?.kind === "needs_cost";
  const running = settled === null && outcome === null && error === null;

  // The cost form went away with the focus in it: go on where its result is shown.
  useEffect(() => {
    if (needsCost || !inCostForm.current) return;
    inCostForm.current = false;
    statusCard.current?.focus();
  }, [needsCost]);

  const statusTone =
    settled === null ? "neutral" : settled.status === "COMPLETED" ? "success" : "error";
  return (
    <div className="screen">
      <header className="page-head">
        <div className="page-head-text">
          <h1>Assessment</h1>
          <p className="muted">
            ID: <code>{assessmentId}</code>
          </p>
        </div>
        {deleteStep === "idle" && (
          <div className="actions">
            <button type="button" className="lp-btn btn-secondary" onClick={onNew}>
              <PlusIcon className="icon icon-sm" />
              New assessment
            </button>
            {/* Only once nothing can still write for it: the backend refuses running ones anyway. */}
            {settled !== null && (
              <button
                ref={openDelete}
                type="button"
                className="lp-btn btn-secondary btn-danger-text"
                onClick={() => setDeleteStep("confirm")}
              >
                <TrashIcon className="icon icon-sm" />
                Delete assessment
              </button>
            )}
          </div>
        )}
      </header>

      {deleteError !== null && <ErrorNotice error={deleteError} context="delete" />}

      {deleteStep !== "idle" && (
        <div className="lp-card confirm" role="alertdialog" aria-labelledby="delete-question">
          <p id="delete-question">
            Delete this assessment? The uploaded file, the result and the reports are removed. This
            cannot be undone.
          </p>
          <div className="actions">
            <button
              type="button"
              className="lp-btn btn-danger"
              onClick={confirmDelete}
              disabled={deleteStep === "deleting"}
            >
              {deleteStep === "deleting" ? "Deleting…" : "Yes, delete"}
            </button>
            <button
              ref={cancelDelete}
              type="button"
              className="lp-btn btn-secondary"
              onClick={() => setDeleteStep("idle")}
              disabled={deleteStep === "deleting"}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {(state !== null || error === null) && (
        <div ref={statusCard} tabIndex={-1} className={`lp-card status-card status-${statusTone}`}>
          <div className="status-line">
            {running && <span className="spinner" aria-hidden="true" />}
            {statusTone === "success" && <CheckIcon />}
            {statusTone === "error" && <AlertIcon />}
            <p role="status">
              {state === null ? "Loading…" : needsCost ? "Not started yet." : STATUS_TEXT[state.status]}
            </p>
          </div>
          {running && state !== null && (
            // COMPLETED here means that the full result is still being fetched.
            <Stages current={state.status === "PENDING" ? 0 : state.status === "QUEUED" ? 1 : 2} />
          )}
          {settled?.status === "INVALID" && settled.errors.length > 0 && (
            <details className="problems">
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
        </div>
      )}

      {settled?.status === "COMPLETED" && settled.result !== null && (
        <ResultsView config={config} assessmentId={assessmentId} result={settled.result} />
      )}

      {needsCost && (
        <form
          className="lp-card resume-form"
          onSubmit={submitCost}
          onFocus={() => (inCostForm.current = true)}
          onBlur={(event) => {
            // Still the active element: only the window lost the focus.
            inCostForm.current = event.currentTarget.contains(document.activeElement);
          }}
          noValidate
        >
          <p>
            Enter the current monthly cost to start this assessment. If its file did not finish
            uploading, start a new assessment instead.
          </p>
          <label className="field-label" htmlFor="resume-cost">
            Current monthly cost (USD)
          </label>
          <div className="money-input">
            <span aria-hidden="true">USD</span>
            <input
              id="resume-cost"
              type="text"
              inputMode="decimal"
              autoComplete="off"
              maxLength={15}
              value={costInput}
              aria-invalid={costProblem}
              aria-describedby="resume-cost-problem"
              onChange={(event) => setCostInput(event.target.value)}
            />
          </div>
          {costProblem && (
            <Notice tone="error" id="resume-cost-problem">
              <p>Enter a plain number, for example 12500 or 12500.50.</p>
            </Notice>
          )}
          <button type="submit" className="lp-btn lp-btn-primary">
            Start
          </button>
        </form>
      )}

      {outcome?.kind === "timed_out" && (
        <Notice>
          <p>This is taking longer than expected. Check again later.</p>
          <button type="button" className="lp-btn btn-secondary" onClick={retry}>
            Check again
          </button>
        </Notice>
      )}

      {error !== null && (
        <>
          <ErrorNotice error={error} />
          <div className="actions">
            <button type="button" className="lp-btn btn-secondary" onClick={retry}>
              Try again
            </button>
          </div>
        </>
      )}
    </div>
  );
}
