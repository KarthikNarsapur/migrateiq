import type { Ref } from "react";
import { REGION_GROUPS } from "../regions";
import { Notice } from "./Notice";

export const REGION_PROBLEM = "Choose the AWS Region whose prices to use.";

/** The words for the Region that an Azure or Google Cloud estate moves to. */
export const ESTATE_REGION = {
  label: "AWS Region to move to",
  hint: "Prices differ between Regions. We delete your file after reading it, so another Region later needs a new upload.",
  /** For connected subscriptions: nobody uploaded a file. */
  connectedHint: "Prices differ between Regions. For another Region later, read the subscriptions again.",
  problem: "Choose the AWS Region to move to.",
};

/**
 * The AWS Region to price for, as a native select: keyboard, screen readers and phones know it.
 * Nothing is preselected, because the prices depend on it and nobody should get a default unseen.
 */
export function RegionField({
  id,
  label = "AWS Region for prices",
  hint = "Prices differ between Regions. The estimate uses the On-Demand prices of the one you choose.",
  value,
  problem,
  disabled = false,
  selectRef,
  onChange,
}: {
  readonly id: string;
  readonly label?: string;
  readonly hint?: string;
  /** "" while nothing is chosen. */
  readonly value: string;
  readonly problem: string | null;
  readonly disabled?: boolean;
  readonly selectRef?: Ref<HTMLSelectElement>;
  readonly onChange: (region: string) => void;
}) {
  return (
    <>
      <label className="field-label" htmlFor={id}>
        {label}
      </label>
      <p id={`${id}-hint`} className="field-hint">
        {hint}
      </p>
      <select
        ref={selectRef}
        id={id}
        className="region-select"
        required
        value={value}
        disabled={disabled}
        aria-describedby={`${id}-hint ${id}-problem`}
        aria-invalid={problem !== null}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="" disabled>
          Choose a region
        </option>
        {REGION_GROUPS.map((group) => (
          <optgroup key={group.label} label={group.label}>
            {group.regions.map(({ code, name }) => (
              <option key={code} value={code}>
                {name}, {code}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      {problem !== null && (
        <Notice tone="error" id={`${id}-problem`}>
          <p>{problem}</p>
        </Notice>
      )}
    </>
  );
}
