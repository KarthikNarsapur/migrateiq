/** What runs, and what waits for the user, at the top of the pages that start an assessment. */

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
  if (groups.length === 0) return null;
  return (
    <div className="lp-card running-panel">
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
