import { useState, type DragEvent, type ReactNode, type RefObject } from "react";
import { SheetIcon, UploadIcon } from "../landing/icons";
import { carriesFiles } from "../shell/fileDrag";
import { Notice } from "./Notice";

const MIB = 1024 * 1024;

function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} bytes`;
  return bytes < MIB ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / MIB).toFixed(1)} MiB`;
}

/** A labelled file input with a drop zone. It only chooses the file: the form checks it. */
export function FileField({
  label,
  hint,
  accept,
  file,
  problem,
  disabled,
  inputRef,
  onChoose,
  onProblem,
}: {
  readonly label: ReactNode;
  readonly hint: ReactNode;
  readonly accept: string;
  readonly file: File | null;
  readonly problem: string | null;
  readonly disabled: boolean;
  readonly inputRef: RefObject<HTMLInputElement | null>;
  readonly onChoose: (file: File | null) => void;
  readonly onProblem: (text: string) => void;
}) {
  const [dragging, setDragging] = useState(false);

  function clearInput(): void {
    // So that choosing the same file again later still counts as a change.
    if (inputRef.current !== null) inputRef.current.value = "";
  }

  function remove(): void {
    clearInput();
    onChoose(null);
    inputRef.current?.focus();
  }

  /** A dropped file only becomes the chosen file: submitting checks it like a picked one. */
  function drop(event: DragEvent<HTMLDivElement>): void {
    setDragging(false);
    if (!carriesFiles(event.dataTransfer)) return;
    event.preventDefault();
    const files = event.dataTransfer.files;
    const dropped = files[0];
    if (disabled || dropped === undefined) return;
    if (files.length > 1) {
      onProblem("Drop one file at a time.");
      return;
    }
    clearInput();
    onChoose(dropped);
  }

  return (
    <>
      <label id="inventory-label" className="field-label" htmlFor="inventory">
        {label}
      </label>
      <p id="inventory-hint" className="field-hint">
        {hint}
      </p>
      <div
        className={dragging && !disabled ? "dropzone dropzone-over" : "dropzone"}
        onDragOver={(event) => setDragging(carriesFiles(event.dataTransfer))}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={drop}
      >
        <input
          ref={inputRef}
          id="inventory"
          className="visually-hidden"
          type="file"
          accept={accept}
          disabled={disabled}
          aria-labelledby="inventory-label"
          aria-describedby="inventory-hint inventory-chosen inventory-problem"
          aria-invalid={problem !== null}
          onChange={(event) => onChoose(event.target.files?.[0] ?? null)}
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
                {!disabled && (
                  <label className="lp-btn btn-ghost" htmlFor="inventory">
                    Replace
                  </label>
                )}
                <button type="button" className="lp-btn btn-ghost" disabled={disabled} onClick={remove}>
                  Remove
                  <span className="visually-hidden"> file</span>
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
      {problem !== null && (
        <Notice tone="error" id="inventory-problem">
          <p>{problem}</p>
        </Notice>
      )}
    </>
  );
}
