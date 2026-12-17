import { useState, type FormEvent } from "react";
import type { AppConfig } from "../config";
import { requestUpload, uploadFile } from "../api/assessments";
import { checkFile, normaliseMonthlyCost, XLSX_TYPE } from "../upload/guard";
import { UPLOAD_GUARD_MESSAGES } from "../messages";
import { ErrorNotice } from "./ErrorNotice";

type Phase = "idle" | "checking" | "requesting" | "uploading";

const PHASE_TEXT: Record<Phase, string> = {
  idle: "",
  checking: "Checking the file…",
  requesting: "Preparing the upload…",
  uploading: "Uploading…",
};

export function UploadScreen({
  config,
  onUploaded,
}: {
  readonly config: AppConfig;
  readonly onUploaded: (assessmentId: string, currentMonthlyCost: string) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [cost, setCost] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [problem, setProblem] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setProblem(null);
    setError(null);
    if (file === null) {
      setProblem("Choose a file to upload.");
      return;
    }
    const monthlyCost = normaliseMonthlyCost(cost);
    if (monthlyCost === null) {
      setProblem("Enter the current monthly cost as a plain number, for example 12500 or 12500.50.");
      return;
    }
    try {
      setPhase("checking");
      const checked = await checkFile(file);
      if (!checked.ok) {
        setProblem(UPLOAD_GUARD_MESSAGES[checked.reason]);
        return;
      }
      setPhase("requesting");
      const ticket = await requestUpload(config, {
        fileName: checked.fileName,
        size: file.size,
        contentType: checked.contentType,
      });
      setPhase("uploading");
      await uploadFile(ticket, file, checked.contentType);
      onUploaded(ticket.assessmentId, monthlyCost);
    } catch (caught) {
      setError(caught);
    } finally {
      setPhase("idle");
    }
  }

  const busy = phase !== "idle";
  return (
    <section aria-labelledby="upload-heading">
      <h2 id="upload-heading">New assessment</h2>
      <p>
        Upload an RVTools export (.xlsx, up to 10 MiB) or a CSV inventory (up to 5 MiB). The file is
        scanned for malware before it is read.
      </p>
      <form onSubmit={(event) => void submit(event)} noValidate>
        <label htmlFor="inventory">Inventory file</label>
        <input
          id="inventory"
          type="file"
          accept={`.xlsx,.csv,${XLSX_TYPE},text/csv`}
          disabled={busy}
          onChange={(event) => setFile(event.target.files?.[0] ?? null)}
        />
        <label htmlFor="cost">Current monthly cost of this estate (USD)</label>
        <input
          id="cost"
          type="text"
          inputMode="decimal"
          autoComplete="off"
          maxLength={15}
          value={cost}
          disabled={busy}
          onChange={(event) => setCost(event.target.value)}
        />
        <button type="submit" disabled={busy}>
          Upload and assess
        </button>
      </form>
      {busy && (
        <p className="muted" role="status">
          {PHASE_TEXT[phase]}
        </p>
      )}
      {problem !== null && (
        <div className="notice notice-error" role="alert">
          <p>{problem}</p>
        </div>
      )}
      {error !== null && <ErrorNotice error={error} />}
    </section>
  );
}
