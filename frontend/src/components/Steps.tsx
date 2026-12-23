/** The parts of a page that explains steps to do in AWS. */

import { Fragment, useState, type ReactNode } from "react";

export function Step({ number, title, children }: { readonly number: number; readonly title: string; readonly children: ReactNode }) {
  return (
    <li className="form-step">
      <span className="step-number" aria-hidden="true">
        {number}
      </span>
      <div className="form-step-body">
        <h3 className="field-label">
          <span className="visually-hidden">Step {number}: </span>
          {title}
        </h3>
        {children}
      </div>
    </li>
  );
}

/** A command, or a block of text of several lines, to copy. It can be selected too, where the browser does not allow copying. */
export function Command({
  label,
  text,
  block = false,
}: {
  readonly label: string;
  readonly text: string;
  readonly block?: boolean;
}) {
  const [said, setSaid] = useState("");
  return (
    <div className="command">
      {block ? (
        // Can be scrolled with the keyboard.
        <pre tabIndex={0} role="group" aria-label={label}>
          <code>{text}</code>
        </pre>
      ) : (
        <code>
          {/* A word such as --label breaks only when it does not fit on a line of its own. */}
          {text.split(" ").map((word, index) => (
            <Fragment key={index}>
              {index > 0 && " "}
              <span>{word}</span>
            </Fragment>
          ))}
        </code>
      )}
      <button
        type="button"
        className="lp-btn btn-secondary"
        onClick={() => {
          // Also throws where there is no clipboard at all.
          Promise.resolve()
            .then(() => navigator.clipboard.writeText(text))
            .then(
              () => setSaid("Copied"),
              () => setSaid("Not copied. Select the text and copy it."),
            );
        }}
      >
        Copy<span className="visually-hidden"> {label}</span>
      </button>
      <p className="field-hint" role="status">
        {said}
      </p>
    </div>
  );
}
