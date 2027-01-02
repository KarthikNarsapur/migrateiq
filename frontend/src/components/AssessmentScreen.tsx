import { useEffect, useRef, useState, type FormEvent } from "react";
import type { AppConfig } from "../config";
import { deleteAssessment } from "../api/assessments";
import { AlertIcon, ArrowRightIcon, CheckIcon, PlusIcon, TrashIcon } from "../landing/icons";
import { isRegionCode } from "../regions";
import type { Route } from "../router";
import { RouteLink } from "../shell/RouteLink";
import { scriptFileProblem, unknownFileProblem } from "../messages";
import { endText, runningText, stageOf, stagesOf } from "../tracker/progress";
import { estateOf, kindKnown, type AssessmentTracker, type OptionId, type TrackedAssessment } from "../tracker/tracker";
import { normaliseMonthlyCost } from "../upload/guard";
import { AwsResultsView } from "./AwsResultsView";
import { AzureResultsView } from "./AzureResultsView";
import { ErrorNotice } from "./ErrorNotice";
import { GcpResultsView } from "./GcpResultsView";
import { MoveFields, NO_MOVE, readMove, type MoveProblem } from "./MoveFields";
import { Notice } from "./Notice";
import { ESTATE_REGION, REGION_PROBLEM, RegionField } from "./RegionField";
import { ResultsView } from "./ResultsView";

const BACK_TEXT: Partial<Record<Route["name"], string>> = {
  history: "On-Prem to AWS history",
  "aws-history": "AWS to AWS history",
  "azure-history": "Azure to AWS history",
  "gcp-history": "GCP to AWS history",
};

/** Where a running assessment is. The status line above it says the same in words. */
function Stages({ option, current }: { readonly option: OptionId; readonly current: number }) {
  return (
    <ol className="stages" aria-label="Progress">
      {stagesOf(option).map((stage, index) => (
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

/** One assessment, as the tracker sees it. The page asks nothing itself, so leaving it stops nothing. */
export function AssessmentScreen({
  config,
  assessmentId,
  tracker,
  assessment,
  back,
  onNew,
  onDeleted,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly tracker: AssessmentTracker;
  /** Undefined until the tracker has taken it up. */
  readonly assessment: TrackedAssessment | undefined;
  /** The list it is in, or the overview while its kind is not known. */
  readonly back: Route;
  readonly onNew: () => void;
  /** Called once the assessment has been deleted: the screen has nothing left to show. */
  readonly onDeleted: () => void;
}) {
  const [costInput, setCostInput] = useState("");
  const [costProblem, setCostProblem] = useState(false);
  const [region, setRegion] = useState("");
  const [regionProblem, setRegionProblem] = useState(false);
  const [move, setMove] = useState(NO_MOVE);
  const [moveProblem, setMoveProblem] = useState<MoveProblem | null>(null);
  const [deleteStep, setDeleteStep] = useState<"idle" | "confirm" | "deleting">("idle");
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const cancelDelete = useRef<HTMLButtonElement>(null);
  const openDelete = useRef<HTMLButtonElement>(null);
  const asked = useRef(false);
  const statusCard = useRef<HTMLDivElement>(null);
  const inStartForm = useRef(false);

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

  useEffect(() => tracker.watch("on-prem-to-aws", assessmentId), [tracker, assessmentId]);

  const connected = assessment?.connected === true;
  const isAws = assessment?.option === "aws-to-aws";
  const estate = estateOf(assessment?.option);
  const isAzure = estate === "azure";

  function submitStart(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (isAws) {
      const input = readMove(move);
      const refused = typeof input === "object" && "field" in input;
      setMoveProblem(refused ? input : null);
      if (!refused) tracker.start(assessmentId, input);
      return;
    }
    if (estate !== undefined) {
      // Without another choice, the service uses the Region it has stored.
      tracker.start(assessmentId, isRegionCode(region) ? { targetRegion: region } : "stored_region");
      return;
    }
    const value = normaliseMonthlyCost(costInput);
    setCostProblem(value === null);
    setRegionProblem(!isRegionCode(region));
    if (value !== null && isRegionCode(region)) {
      tracker.start(assessmentId, { currentMonthlyCost: value, region });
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

  const phase = assessment?.phase ?? "idle";
  const state = assessment?.state ?? null;
  const settled = phase === "settled" ? state : null;
  const fileProblem =
    settled?.status !== "INVALID" || assessment === undefined
      ? null
      : isAws && connected
        ? "What we read from this account could not be processed. Reading it again will probably not help: run our script in your account and upload the file it writes."
        : isAzure && connected
          ? "What we read from these subscriptions could not be processed. Reading them again will probably not help: run our script in Azure and upload the file it writes."
          : isAws || estate !== undefined
            ? scriptFileProblem(settled.errors[0] ?? "", estate ?? "aws")
            : kindKnown(assessment)
              ? null
              : unknownFileProblem(settled.errors[0] ?? "");
  const needsCost = phase === "needs_cost";
  const running = assessment?.running === true;
  const busy = running || phase === "polling" || phase === "idle" || (phase === "settled" && state === null);

  // The start form went away with the focus in it: go on where its result is shown.
  useEffect(() => {
    if (needsCost || !inStartForm.current) return;
    inStartForm.current = false;
    statusCard.current?.focus();
  }, [needsCost]);

  const statusTone =
    settled === null ? "neutral" : settled.status === "COMPLETED" ? "success" : "error";
  const statusText =
    assessment !== undefined && running
      ? runningText(assessment)
      : needsCost
        ? "Not started yet."
        : busy || state === null
          ? "Loading…"
          : endText(state, connected, isAzure);
  /** Where to go on after a reading that failed. The script is there also while accounts cannot be connected. */
  const again: { readonly to: Route; readonly text: string } | null =
    settled === null || !["FAILED", "EXPIRED"].includes(settled.status) || !(connected || "code" in settled)
      ? null
      : (isAzure ? config.azureReader : config.accountReaderRoleArn) === null ||
          ("code" in settled && settled.code === "account_too_large" && !isAzure)
        ? { to: { name: isAzure ? "azure-to-aws" : "aws-to-aws" }, text: "Use the script" }
        : { to: { name: isAzure ? "azure-connect" : "aws-connect" }, text: "Go to your connections" };
  return (
    <div className="screen">
      <header className="page-head">
        <div className="page-head-text">
          <RouteLink to={back} className="back-link">
            Back to{" "}
            {BACK_TEXT[back.name] ?? "overview"}
          </RouteLink>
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

      {(phase !== "failed" || state !== null) && (
        <div ref={statusCard} tabIndex={-1} className={`lp-card status-card status-${statusTone}`}>
          <div className="status-line">
            {busy && <span className="spinner" aria-hidden="true" />}
            {statusTone === "success" && <CheckIcon />}
            {statusTone === "error" && <AlertIcon />}
            <p role="status">{statusText}</p>
          </div>
          {running && state?.status === "READING" && (
            <p className="muted">You can close this page. Come back within a day to finish it: you will find it in History.</p>
          )}
          {assessment !== undefined && running && state?.status !== "READING" && (
            <>
              <Stages option={assessment.option} current={stageOf(assessment)} />
              {stageOf(assessment) < 1 && (
                <p className="muted">
                  You can use other pages meanwhile.{" "}
                  {connected
                    ? "If you close this tab, sign in again within a day, and the assessment goes on."
                    : "Keep this tab open until the malware scan is done."}
                </p>
              )}
            </>
          )}
          {again !== null && (
            <div className="actions">
              <RouteLink to={again.to} className="lp-btn btn-secondary">
                {again.text}
                <ArrowRightIcon className="icon icon-sm" />
              </RouteLink>
            </div>
          )}
          {fileProblem !== null && <p>{fileProblem}</p>}
          {fileProblem === null && settled?.status === "INVALID" && settled.errors.length > 0 && (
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

      {settled?.status === "COMPLETED" &&
        settled.result !== null &&
        (settled.result.kind === "aws_account" ? (
          <AwsResultsView config={config} assessmentId={assessmentId} account={settled.result} />
        ) : settled.result.kind === "azure_estate" ? (
          <AzureResultsView config={config} assessmentId={assessmentId} estate={settled.result} />
        ) : settled.result.kind === "gcp_estate" ? (
          <GcpResultsView config={config} assessmentId={assessmentId} estate={settled.result} />
        ) : (
          <ResultsView config={config} assessmentId={assessmentId} result={settled.result} />
        ))}

      {needsCost && assessment?.error != null && <ErrorNotice error={assessment.error} context="estate-start" />}

      {needsCost && (
        <form
          className="lp-card resume-form"
          onSubmit={submitStart}
          onFocus={() => (inStartForm.current = true)}
          onBlur={(event) => {
            // Still the active element: only the window lost the focus.
            inStartForm.current = event.currentTarget.contains(document.activeElement);
          }}
          noValidate
        >
          {isAws ? (
            <>
              <p>
                This assessment has not started. If its file did not finish uploading, start a new
                assessment instead. If you already started it with a move, that move is
                kept. Choose one here to add or change it.
              </p>
              <MoveFields
                id="resume-move"
                draft={move}
                problem={moveProblem}
                onChange={(next) => {
                  setMove(next);
                  setMoveProblem(null);
                }}
              />
            </>
          ) : estate !== undefined ? (
            <>
              <p>
                {connected
                  ? "Choose the AWS Region to move to, then this assessment goes on. If the subscriptions are still being read, it waits for them."
                  : "This assessment has not started. If its file did not finish uploading, start a new assessment instead. If you already chose an AWS Region for it, that Region is kept. Choose one here to add or change it."}
              </p>
              <RegionField
                id="resume-region"
                label={ESTATE_REGION.label}
                hint={connected ? ESTATE_REGION.connectedHint : ESTATE_REGION.hint}
                value={region}
                problem={null}
                onChange={setRegion}
              />
            </>
          ) : (
            <>
              <p>
                Enter the current monthly cost and choose the AWS Region to start this assessment. If its
                file did not finish uploading, start a new assessment instead.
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
              <RegionField
                id="resume-region"
                value={region}
                problem={regionProblem ? REGION_PROBLEM : null}
                onChange={(value) => {
                  setRegion(value);
                  setRegionProblem(false);
                }}
              />
            </>
          )}
          <button type="submit" className="lp-btn lp-btn-primary">
            Start
          </button>
        </form>
      )}

      {phase === "timed_out" && (
        <Notice>
          <p>This is taking longer than expected. Check again later.</p>
          <button type="button" className="lp-btn btn-secondary" onClick={() => tracker.retry(assessmentId)}>
            Check again
          </button>
        </Notice>
      )}

      {phase === "failed" && (
        <>
          <ErrorNotice error={assessment?.error} context={isAws ? "aws" : (estate ?? "default")} />
          <div className="actions">
            <button type="button" className="lp-btn btn-secondary" onClick={() => tracker.retry(assessmentId)}>
              Try again
            </button>
          </div>
        </>
      )}
    </div>
  );
}
