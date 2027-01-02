/** The parts of a page that explains steps to do in AWS, Azure or Google Cloud. */

import { Fragment, useState, type ReactNode } from "react";
import { ArrowRightIcon, CheckIcon, ScanIcon } from "../landing/icons";
import type { Route } from "../router";
import { RouteLink } from "../shell/RouteLink";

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

export function Points({ items }: { readonly items: readonly ReactNode[] }) {
  return (
    <ul className="check-list">
      {items.map((item, index) => (
        <li key={index}>
          <CheckIcon className="icon icon-sm" />
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}

/** The way to the page where an account or subscriptions are connected instead. */
export const ConnectCard = ({ to, link, children }: { readonly to: Route; readonly link: string; readonly children: ReactNode }) => (
  <section className="lp-card" aria-labelledby="connect-heading">
    <h2 id="connect-heading">Without a script</h2>
    <p>{children}</p>
    <div className="actions connect-link">
      <RouteLink to={to} className="lp-btn btn-secondary">
        {link}
        <ArrowRightIcon className="icon icon-sm" />
      </RouteLink>
    </div>
  </section>
);

/** What happens to the file of a script. */
export const ScanNote = () => (
  <p className="scan-note">
    <ScanIcon className="icon icon-sm" />
    Your file is scanned for malware before it is read. The uploaded file is not kept: it is usually gone
    within 2 days after the assessment has ended, and otherwise within about 9 days after the upload.
  </p>
);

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
