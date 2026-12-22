import { useEffect, useRef, useState, type Dispatch, type DragEvent, type FormEvent, type ReactNode, type SetStateAction } from "react";
import {
  ArrowRightIcon,
  CheckIcon,
  CoinIcon,
  GaugeIcon,
  ReportIcon,
  ScaleIcon,
  ScanIcon,
  ServerIcon,
  SheetIcon,
  UploadIcon,
} from "../landing/icons";
import { checkFile, MAX_CSV_BYTES, MAX_XLSX_BYTES, normaliseMonthlyCost, XLSX_TYPE } from "../upload/guard";
import { UPLOAD_GUARD_MESSAGES } from "../messages";
import { carriesFiles } from "../shell/fileDrag";
import { isRegionCode } from "../regions";
import type { AssessmentTracker, TrackedAssessment } from "../tracker/tracker";
import { ErrorNotice } from "./ErrorNotice";
import { Notice } from "./Notice";
import { REGION_PROBLEM, RegionField } from "./RegionField";
import { RunningPanel } from "./RunningPanel";

type Phase = "idle" | "checking" | "requesting" | "uploading";

const PHASE_TEXT: Record<Phase, string> = {
  idle: "",
  checking: "Checking the file…",
  requesting: "Preparing the upload…",
  uploading: "Uploading…",
};

const MIB = 1024 * 1024;
export const XLSX_LIMIT = `${MAX_XLSX_BYTES / MIB} MiB`;
export const CSV_LIMIT = `${MAX_CSV_BYTES / MIB} MiB`;
/** For display: the parser's MAX_ROWS (backend core/inventory.py). A test keeps them equal. */
export const MAX_SERVERS = 5000;

function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} bytes`;
  return bytes < MIB ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / MIB).toFixed(1)} MiB`;
}

interface Item {
  readonly title: string;
  readonly text: ReactNode;
  readonly icon: ReactNode;
}

const REPORT_CONTENTS: readonly Item[] = [
  {
    title: "Instance type recommendations",
    text: "An EC2 instance type for each server where one fits, with a confidence level. Servers that cannot be sized are listed. The CSV report adds EBS storage and findings per server.",
    icon: <ServerIcon />,
  },
  {
    title: "Monthly AWS cost",
    text: "On-Demand rates from the AWS Price List for the AWS Region you choose, per server and per AWS service.",
    icon: <CoinIcon />,
  },
  {
    title: "Comparison with today",
    text: "The monthly and annual difference against the current cost you enter.",
    icon: <ScaleIcon />,
  },
  {
    title: "What is left out, and why",
    text: "Powered-off or suspended servers, licences not in the price, and the assumptions behind the estimate.",
    icon: <ReportIcon />,
  },
];

const STEPS: readonly Item[] = [
  {
    title: "Malware scan",
    text: "The uploaded file is scanned first. Nothing reads it until the scan is clean. You can use other pages meanwhile, but keep this tab open until the scan is done.",
    icon: <ScanIcon />,
  },
  {
    title: "Sizing and pricing",
    text: "Each server is matched to an EC2 instance type where one fits, then priced with its EBS storage.",
    icon: <GaugeIcon />,
  },
  {
    title: "Results and reports",
    text: "Review the results here, then download them as a PDF and a CSV.",
    icon: <ReportIcon />,
  },
];

/** What is filled in but not submitted. The App holds it, so it outlives a visit to another page. */
export interface UploadDraft {
  readonly file: File | null;
  readonly cost: string;
  /** "" while none is chosen. */
  readonly region: string;
}

export const EMPTY_DRAFT: UploadDraft = { file: null, cost: "", region: "" };

export function UploadScreen({
  tracker,
  assessments,
  draft: { file, cost, region },
  onDraft,
  onUploaded,
}: {
  readonly tracker: AssessmentTracker;
  readonly assessments: readonly TrackedAssessment[];
  readonly draft: UploadDraft;
  readonly onDraft: Dispatch<SetStateAction<UploadDraft>>;
  /** The file is up. Not called once the user has left this screen: the tracker carries on alone. */
  readonly onUploaded: (assessmentId: string) => void;
}) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [problem, setProblem] = useState<{ field: "file" | "cost" | "region"; text: string } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [dragging, setDragging] = useState(false);
  /** The tracker's key of what this form is uploading: the form itself says so. */
  const [uploading, setUploading] = useState<number | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const costInput = useRef<HTMLInputElement>(null);
  const regionSelect = useRef<HTMLSelectElement>(null);
  const busy = phase !== "idle";
  const shown = useRef(false);
  const submitting = useRef(false);

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
      // What is being uploaded is no draft any more: the next form starts empty.
      if (submitting.current) onDraft(EMPTY_DRAFT);
    };
  }, [onDraft]);

  // After a refused submit, go to the field to correct (once it is enabled again).
  useEffect(() => {
    if (problem === null || busy) return;
    ({ file: fileInput, cost: costInput, region: regionSelect })[problem.field].current?.focus();
  }, [problem, busy]);

  function choose(next: File | null): void {
    onDraft((draft) => ({ ...draft, file: next }));
    setProblem((current) => (current?.field === "file" ? null : current));
  }

  function clearInput(): void {
    // So that choosing the same file again later still counts as a change.
    if (fileInput.current !== null) fileInput.current.value = "";
  }

  function remove(): void {
    clearInput();
    choose(null);
    fileInput.current?.focus();
  }

  /** A dropped file only becomes the chosen file: submit() checks it like a picked one. */
  function drop(event: DragEvent<HTMLDivElement>): void {
    setDragging(false);
    if (!carriesFiles(event.dataTransfer)) return;
    event.preventDefault();
    const files = event.dataTransfer.files;
    const dropped = files[0];
    if (busy || dropped === undefined) return;
    if (files.length > 1) {
      setProblem({ field: "file", text: "Drop one file at a time." });
      return;
    }
    clearInput();
    choose(dropped);
  }

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setProblem(null);
    setError(null);
    if (file === null) {
      setProblem({ field: "file", text: "Choose a file to upload." });
      return;
    }
    const monthlyCost = normaliseMonthlyCost(cost);
    if (monthlyCost === null) {
      setProblem({
        field: "cost",
        text: "Enter the current monthly cost as a plain number, for example 12500 or 12500.50.",
      });
      return;
    }
    if (!isRegionCode(region)) {
      setProblem({ field: "region", text: REGION_PROBLEM });
      return;
    }
    submitting.current = true;
    try {
      setPhase("checking");
      const checked = await checkFile(file);
      if (!checked.ok) {
        if (!shown.current) tracker.uploadFailedAway(null);
        setProblem({ field: "file", text: UPLOAD_GUARD_MESSAGES[checked.reason] });
        return;
      }
      setPhase("requesting");
      const assessmentId = await tracker.submit(
        {
          option: "on-prem-to-aws",
          file,
          fileName: checked.fileName,
          contentType: checked.contentType,
          input: { currentMonthlyCost: monthlyCost, region },
        },
        setUploading,
        () => setPhase("uploading"),
      );
      if (shown.current) onUploaded(assessmentId);
    } catch (caught) {
      if (shown.current) setError(caught);
      else tracker.uploadFailedAway(caught);
    } finally {
      submitting.current = false;
      setPhase("idle");
      setUploading(null);
    }
  }

  const fileProblem = problem?.field === "file" ? problem.text : null;
  const costProblem = problem?.field === "cost" ? problem.text : null;
  return (
    <div className="start">
      <header className="start-hero">
        <h1>On-Prem to AWS Migration</h1>
        <p>
          Turn your on-premises server inventory into a sized and priced AWS estate, compared with
          what you pay today.
        </p>
      </header>

      <RunningPanel option="on-prem-to-aws" assessments={assessments} except={uploading} />

      <div className="start-grid">
        <section className="lp-card start-form" aria-labelledby="upload-heading">
          <h2 id="upload-heading">New assessment</h2>
          <form onSubmit={(event) => void submit(event)} noValidate>
            <div className="form-step">
              <span className="step-number" aria-hidden="true">
                1
              </span>
              <div className="form-step-body">
                <label id="inventory-label" className="field-label" htmlFor="inventory">
                  Inventory file
                </label>
                <p id="inventory-hint" className="field-hint">
                  An RVTools export (.xlsx, up to {XLSX_LIMIT}) or a CSV inventory (up to {CSV_LIMIT}).
                </p>
                <div
                  className={dragging && !busy ? "dropzone dropzone-over" : "dropzone"}
                  onDragOver={(event) => setDragging(carriesFiles(event.dataTransfer))}
                  onDragLeave={(event) => {
                    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
                  }}
                  onDrop={drop}
                >
                  <input
                    ref={fileInput}
                    id="inventory"
                    className="visually-hidden"
                    type="file"
                    accept={`.xlsx,.csv,${XLSX_TYPE},text/csv`}
                    disabled={busy}
                    aria-labelledby="inventory-label"
                    aria-describedby="inventory-hint inventory-chosen inventory-problem"
                    aria-invalid={fileProblem !== null}
                    onChange={(event) => choose(event.target.files?.[0] ?? null)}
                  />
                  {file === null && (
                    <label className="dropzone-empty" htmlFor="inventory">
                      <span className="lp-icon-tile">
                        <UploadIcon />
                      </span>
                      <span className="dropzone-title">Drag and drop your file here</span>
                      <span className="field-hint">or</span>
                      <span className="lp-btn btn-secondary">Choose file</span>
                    </label>
                  )}
                  <div id="inventory-chosen" aria-live="polite">
                    {file !== null && (
                      <div className="chosen-file">
                        <span className="lp-icon-tile">
                          <SheetIcon />
                        </span>
                        <p className="chosen-file-text">
                          <bdi className="chosen-file-name">{file.name}</bdi>{" "}
                          <span className="field-hint">{sizeText(file.size)}</span>
                        </p>
                        <div className="chosen-file-actions">
                          {!busy && (
                            <label className="lp-btn btn-ghost" htmlFor="inventory">
                              Replace
                            </label>
                          )}
                          <button type="button" className="lp-btn btn-ghost" disabled={busy} onClick={remove}>
                            Remove
                            <span className="visually-hidden"> file</span>
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
                {fileProblem !== null && (
                  <Notice tone="error" id="inventory-problem">
                    <p>{fileProblem}</p>
                  </Notice>
                )}
              </div>
            </div>

            <div className="form-step">
              <span className="step-number" aria-hidden="true">
                2
              </span>
              <div className="form-step-body">
                <label className="field-label" htmlFor="cost">
                  Current monthly cost of this estate (USD)
                </label>
                <p id="cost-hint" className="field-hint">
                  What these servers cost you per month today. A plain number, for example 12500 or
                  12500.50.
                </p>
                <div className="money-input">
                  <span aria-hidden="true">USD</span>
                  <input
                    ref={costInput}
                    id="cost"
                    type="text"
                    inputMode="decimal"
                    autoComplete="off"
                    maxLength={15}
                    value={cost}
                    disabled={busy}
                    aria-describedby="cost-hint cost-problem"
                    aria-invalid={costProblem !== null}
                    onChange={(event) => {
                      const { value } = event.target;
                      onDraft((draft) => ({ ...draft, cost: value }));
                    }}
                  />
                </div>
                {costProblem !== null && (
                  <Notice tone="error" id="cost-problem">
                    <p>{costProblem}</p>
                  </Notice>
                )}
              </div>
            </div>

            <div className="form-step">
              <span className="step-number" aria-hidden="true">
                3
              </span>
              <div className="form-step-body">
                <RegionField
                  id="region"
                  value={region}
                  problem={problem?.field === "region" ? problem.text : null}
                  disabled={busy}
                  selectRef={regionSelect}
                  onChange={(value) => {
                    onDraft((draft) => ({ ...draft, region: value }));
                    setProblem((current) => (current?.field === "region" ? null : current));
                  }}
                />
              </div>
            </div>

            <div className="form-submit">
              <button type="submit" className="lp-btn lp-btn-primary lp-btn-lg" disabled={busy}>
                {busy && <span className="spinner" aria-hidden="true" />}
                Upload and assess
                {!busy && <ArrowRightIcon className="icon icon-sm" />}
              </button>
              <p className="form-status" role="status">
                {PHASE_TEXT[phase]}
              </p>
            </div>
            {error !== null && <ErrorNotice error={error} />}
          </form>
        </section>

        <div className="start-side">
          <section className="lp-card" aria-labelledby="contents-heading">
            <h2 id="contents-heading">What the report contains</h2>
            <ul className="side-list">
              {REPORT_CONTENTS.map((item) => (
                <li key={item.title}>
                  <span className="lp-icon-tile">{item.icon}</span>
                  <div>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </div>
                </li>
              ))}
            </ul>
          </section>
          <section className="lp-card" aria-labelledby="accepted-heading">
            <h2 id="accepted-heading">Accepted files</h2>
            <ul className="check-list">
              <li>
                <CheckIcon className="icon icon-sm" />
                <span>
                  <strong>RVTools export</strong>, .xlsx up to {XLSX_LIMIT}
                </span>
              </li>
              <li>
                <CheckIcon className="icon icon-sm" />
                <span>
                  <strong>CSV</strong>, one row per server, up to {CSV_LIMIT}
                </span>
              </li>
              <li>
                <CheckIcon className="icon icon-sm" />
                <span>Up to {MAX_SERVERS.toLocaleString("en-US")} servers in one file</span>
              </li>
              <li>
                <CheckIcon className="icon icon-sm" />
                <span>No formulas or macros: a file with either is rejected</span>
              </li>
            </ul>
            <p className="scan-note">
              <ScanIcon className="icon icon-sm" />
              Every file is scanned for malware before it is read.
            </p>
          </section>
        </div>
      </div>

      <section className="start-steps" aria-labelledby="next-heading">
        <h2 id="next-heading">What happens after you upload</h2>
        <ol>
          {STEPS.map((step) => (
            <li key={step.title} className="lp-card">
              <span className="lp-icon-tile">{step.icon}</span>
              <div>
                <h3>{step.title}</h3>
                <p>{step.text}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
