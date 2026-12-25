import { useEffect, useRef, useState } from "react";
import type { StartInput } from "../api/assessments";
import type { AssessmentTracker, OptionId } from "../tracker/tracker";
import { checkFile, type GuardFailure, type UploadContentType } from "../upload/guard";

type Phase = "idle" | "checking" | "requesting" | "uploading";

const PHASE_TEXT: Record<Phase, string> = {
  idle: "",
  checking: "Checking the file…",
  requesting: "Preparing the upload…",
  uploading: "Uploading…",
};

/** The upload behind the forms that start an assessment. It goes on when the user leaves the form. */
export function useUpload(
  tracker: AssessmentTracker,
  /** Must keep its identity between renders: it is also called when the form goes away. */
  clearDraft: () => void,
  /** The file is up. Not called once the user has left the form: the tracker carries on alone. */
  onUploaded: (assessmentId: string) => void,
) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<unknown>(null);
  /** The tracker's key of what this form is uploading: the form itself says so. */
  const [uploading, setUploading] = useState<number | null>(null);
  const shown = useRef(false);
  const submitting = useRef(false);

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
      // What is being uploaded is no draft any more: the next form starts empty.
      if (submitting.current) clearDraft();
    };
  }, [clearDraft]);

  /** Resolves with what is wrong with the file, or null. Any other failure is in `error`. */
  async function upload(
    file: File,
    accepted: readonly UploadContentType[],
    option: OptionId,
    input: StartInput,
  ): Promise<GuardFailure | null> {
    submitting.current = true;
    try {
      setPhase("checking");
      const checked = await checkFile(file, accepted, option === "azure-to-aws" ? "azure" : "aws");
      if (!checked.ok) {
        if (!shown.current) tracker.uploadFailedAway(null);
        return checked.reason;
      }
      setPhase("requesting");
      const { fileName, contentType } = checked;
      const assessmentId = await tracker.submit({ option, file, fileName, contentType, input }, setUploading, () =>
        setPhase("uploading"),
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
    return null;
  }

  return { busy: phase !== "idle", status: PHASE_TEXT[phase], error, clearError: () => setError(null), uploading, upload };
}
