/** What runs, and what waits for the user, at the top of the pages that start an assessment. */

import { useEffect, useRef } from "react";
import { AlertIcon, ClockIcon } from "../landing/icons";
import { RouteLink } from "../shell/RouteLink";
import { runningText, waitingText } from "../tracker/progress";
import type { OptionId, TrackedAssessment } from "../tracker/tracker";

function Item({ assessment }: { readonly assessment: TrackedAssessment }) {
  const { assessmentId, fileName, phase, running } = assessment;
  const name = <bdi>{fileName ?? "Assessment"}</bdi>;
  return (
    <li>
      {running ? (
        <span className="spinner" aria-hidden="true" />
      ) : phase === "needs_cost" ? (
        <ClockIcon />
      ) : (
        <AlertIcon />
      )}
      <div className="running-text">
        <p className="running-name">{name}</p>
        <p>{running ? runningText(assessment) : waitingText(assessment)}</p>
      </div>
      {assessmentId !== null && (
        <RouteLink to={{ name: "assessment", assessmentId }} className="lp-btn btn-secondary">
          Open<span className="visually-hidden"> {name}</span>
        </RouteLink>
      )}
    </li>
  );
}

export function RunningPanel({
  option,
  assessments,
  except = null,
}: {
  readonly option: OptionId;
  readonly assessments: readonly TrackedAssessment[];
  /** The key of one that the page itself already reports on. */
  readonly except?: number | null;
}) {
  const mine = assessments.filter((a) => a.option === option && a.tracked && a.final === null && a.key !== except);
  const groups = [
    { id: "running", title: "Running now", items: mine.filter((a) => a.running) },
    { id: "waiting", title: "Waiting for you", items: mine.filter((a) => !a.running) },
  ].filter(({ items }) => items.length > 0);
  // The link with the focus. React reports no blur for an element that it takes away itself.
  const panel = useRef<HTMLDivElement>(null);
  const focused = useRef<string | null>(null);
  // It moved to the other list, as a new element. If it is gone, the shell takes care of the focus.
  useEffect(() => {
    if (focused.current === null || document.activeElement !== document.body) return;
    const links = [...(panel.current?.querySelectorAll("a") ?? [])];
    links.find((link) => link.getAttribute("href") === focused.current)?.focus();
  });
  if (groups.length === 0) return null;
  return (
    <div
      ref={panel}
      className="lp-card running-panel"
      onFocus={(event) => (focused.current = event.target.getAttribute("href"))}
      onBlur={(event) => {
        // Still the active element: only the window lost the focus.
        if (document.activeElement !== event.target) focused.current = null;
      }}
    >
      {groups.map(({ id, title, items }) => (
        <section key={id} aria-labelledby={`${id}-heading`}>
          <h2 id={`${id}-heading`}>{title}</h2>
          <ul>
            {items.map((assessment) => (
              <Item key={assessment.key} assessment={assessment} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
