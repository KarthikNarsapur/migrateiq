/** The optional move to compare in an AWS account assessment (docs/aws-assessment-api.md). */

import { useEffect } from "react";
import type { StartInput } from "../api/assessments";
import { isRegionCode, REGION_GROUPS } from "../regions";
import { Notice } from "./Notice";
import { RegionField } from "./RegionField";

const MAX_DAYS = 365;

/** What is filled in. Kept as typed, also while no move is wanted. */
export interface MoveDraft {
  readonly wanted: boolean;
  /** "" while none is chosen. */
  readonly target: string;
  readonly account: "same" | "other";
  readonly days: string;
  /** Only the Regions in `sources` move. Otherwise all do. */
  readonly some: boolean;
  readonly sources: readonly string[];
}

export const NO_MOVE: MoveDraft = { wanted: false, target: "", account: "same", days: "30", some: false, sources: [] };

export interface MoveProblem {
  readonly field: "target" | "days" | "sources";
  readonly text: string;
}

/** What to start the assessment with, or what to correct first. */
export function readMove(draft: MoveDraft): StartInput | MoveProblem {
  const { wanted, target, account, some, sources } = draft;
  if (!wanted) return "aws_account";
  if (!isRegionCode(target)) return { field: "target", text: "Choose the AWS Region to move to." };
  const typed = draft.days.trim();
  const days = /^[0-9]{1,3}$/.test(typed) ? Number(typed) : NaN;
  if (!(days <= MAX_DAYS)) return { field: "days", text: `Enter a whole number of days, from 0 to ${MAX_DAYS}.` };
  if (some && sources.length === 0) return { field: "sources", text: "Choose at least one Region that moves." };
  if (some && account === "same" && sources.includes(target)) {
    return {
      field: "sources",
      text: `In the same account, ${target} cannot move to itself. Clear it here, or choose another target.`,
    };
  }
  return { move: { target_region: target, account, both_sides_days: days, ...(some && { source_regions: sources }) } };
}

function Choice({
  type,
  name,
  id,
  checked,
  disabled,
  invalid = false,
  onChange,
  children,
}: {
  readonly type: "radio" | "checkbox";
  readonly name: string;
  readonly id?: string;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly invalid?: boolean;
  readonly onChange: (checked: boolean) => void;
  readonly children: string;
}) {
  return (
    <label className="choice">
      <input
        type={type}
        name={name}
        id={id}
        checked={checked}
        disabled={disabled}
        aria-invalid={invalid || undefined}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>{children}</span>
    </label>
  );
}

export function MoveFields({
  id,
  draft,
  problem,
  disabled = false,
  connected = false,
  onChange,
}: {
  readonly id: string;
  readonly draft: MoveDraft;
  /** A new object for each refused submit: the focus goes to its field. */
  readonly problem: MoveProblem | null;
  readonly disabled?: boolean;
  /** For an account that will be read, not for a file. */
  readonly connected?: boolean;
  readonly onChange: (draft: MoveDraft) => void;
}) {
  const { wanted, target, account, days, some, sources } = draft;
  useEffect(() => {
    if (problem !== null) document.getElementById(`${id}-${problem.field}`)?.focus();
  }, [id, problem]);
  const change = (next: Partial<MoveDraft>): void => onChange({ ...draft, ...next });
  const textOf = (field: MoveProblem["field"]): string | null => (problem?.field === field ? problem.text : null);
  const daysProblem = textOf("days");
  const sourcesProblem = textOf("sources");
  return (
    <fieldset className="move-fields">
      <legend className="field-label">Compare a move (optional)</legend>
      <p className="field-hint">
        See what the same things cost in another AWS Region or account, and what stands in the way.{" "}
        {connected
          ? "Each reading compares one target."
          : "We delete your file after reading it, so to compare another target you upload a file again."}
      </p>
      <Choice type="checkbox" name={`${id}-wanted`} checked={wanted} disabled={disabled} onChange={(on) => change({ wanted: on })}>
        Compare a move as well
      </Choice>
      {wanted && (
        <>
          {connected && (
            <Notice>
              <p>
                Keep this tab open until your account has been read. If you close it or sign out before that, your
                results come without the move.
              </p>
            </Notice>
          )}
          <div className="move-field">
            <RegionField
              id={`${id}-target`}
              label="Region to move to"
              hint="We compare the prices there with those of your Regions today."
              value={target}
              problem={textOf("target")}
              disabled={disabled}
              onChange={(value) => change({ target: value })}
            />
          </div>

          <fieldset className="move-field">
            <legend className="field-label">AWS account to move to</legend>
            <Choice
              type="radio"
              name={`${id}-account`}
              checked={account === "same"}
              disabled={disabled}
              onChange={() => change({ account: "same" })}
            >
              The same account
            </Choice>
            <Choice
              type="radio"
              name={`${id}-account`}
              checked={account === "other"}
              disabled={disabled}
              onChange={() => change({ account: "other" })}
            >
              Another account
            </Choice>
          </fieldset>

          <div className="move-field">
            <label className="field-label" htmlFor={`${id}-days`}>
              Days that both sides run
            </label>
            <p id={`${id}-days-hint`} className="field-hint">
              During a move you pay for the old and the new side together. From 0 to {MAX_DAYS} days.
            </p>
            <input
              id={`${id}-days`}
              className="days-input"
              type="text"
              inputMode="numeric"
              autoComplete="off"
              maxLength={5}
              value={days}
              disabled={disabled}
              aria-invalid={daysProblem !== null}
              aria-describedby={`${id}-days-hint ${id}-days-problem`}
              onChange={(event) => change({ days: event.target.value })}
            />
            {daysProblem !== null && (
              <Notice tone="error" id={`${id}-days-problem`}>
                <p>{daysProblem}</p>
              </Notice>
            )}
          </div>

          <fieldset className="move-field" aria-describedby={`${id}-sources-problem`}>
            <legend className="field-label">Regions that move</legend>
            <Choice type="radio" name={`${id}-some`} checked={!some} disabled={disabled} onChange={() => change({ some: false })}>
              {connected ? "All Regions with resources" : "All Regions in the file"}
            </Choice>
            <Choice type="radio" name={`${id}-some`} checked={some} disabled={disabled} onChange={() => change({ some: true })}>
              Only some Regions
            </Choice>
            {some && (
              <div className="region-choices">
                {REGION_GROUPS.flatMap((group) => group.regions).map(({ code, name }, index) => (
                  <Choice
                    key={code}
                    type="checkbox"
                    name={`${id}-source`}
                    // The first one takes the focus when none is chosen.
                    {...(index === 0 && { id: `${id}-sources` })}
                    checked={sources.includes(code)}
                    disabled={disabled}
                    invalid={sourcesProblem !== null}
                    onChange={(on) => change({ sources: on ? [...sources, code] : sources.filter((one) => one !== code) })}
                  >
                    {`${name}, ${code}`}
                  </Choice>
                ))}
              </div>
            )}
            {sourcesProblem !== null && (
              <Notice tone="error" id={`${id}-sources-problem`}>
                <p>{sourcesProblem}</p>
              </Notice>
            )}
          </fieldset>
        </>
      )}
    </fieldset>
  );
}
