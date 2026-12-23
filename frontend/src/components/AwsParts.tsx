/** What the savings and the move of an AWS account share. */

import { useState, type ReactNode } from "react";
import { AlertIcon } from "../landing/icons";
import { regionText } from "../regions";
import { RESOURCE } from "./awsWords";
import { grouped } from "./format";
import { money, Pager } from "./ResultsView";

const ROWS = 20;
/** Cost Explorer's own words for a cost without a Region. */
const NO_REGION = new Map([
  ["global", "Global"],
  ["NoRegion", "No Region"],
]);
const DAY = new Intl.DateTimeFormat("en-GB", { dateStyle: "long", timeZone: "UTC" });

/** A UTC date or time as "22 December 2026". */
export const day = (value: string): string => DAY.format(new Date(value));

export const regionName = (region: string): string => NO_REGION.get(region) ?? region;

/** The code of a Region in a table. It breaks at its hyphens otherwise. */
export const RegionCell = ({ region }: { readonly region: string }) => (
  <span className="nowrap">{regionName(region)}</span>
);

export const regionList = (regions: readonly string[]): string => regions.map(regionText).join("; ");

/** An amount, or what a missing one means. Never a zero for it. */
export const usd = (amount: string | null, missing: "Not priced" | "Not known"): string =>
  amount === null ? missing : money(amount, "USD");

/** "1 server", "12 servers"; "resource" for a kind that is not known here. */
export function counted(count: number, kind: string): string {
  const [one, several] = (Object.hasOwn(RESOURCE, kind) ? RESOURCE[kind] : undefined) ?? ["resource", "resources"];
  return `${grouped(count)} ${count === 1 ? one : several}`;
}

/** A warning beside the figure it is about. The icon says it too, not only the colour. */
export function Warning({ children }: { readonly children: ReactNode }) {
  return (
    <span className="warning">
      <AlertIcon className="icon icon-sm" />
      <span>{children}</span>
    </span>
  );
}

export function Tile({
  title,
  value,
  main = false,
  children,
}: {
  readonly title: string;
  readonly value: string;
  readonly main?: boolean;
  /** Notes, each in a `dd`. */
  readonly children?: ReactNode;
}) {
  return (
    <div className={main ? "lp-card tile tile-main" : "lp-card tile"}>
      <dt>{title}</dt>
      <dd>{value}</dd>
      {children}
    </div>
  );
}

export const TileNote = ({ children }: { readonly children: ReactNode }) => <dd className="tile-note">{children}</dd>;

export function Sentences({ items }: { readonly items: readonly ReactNode[] }) {
  return (
    <ul className="sentences">
      {items.map((item, index) => (
        <li key={index}>{item}</li>
      ))}
    </ul>
  );
}

/** Says that a list was cut. Nothing while it is whole. */
export function Cut({ shown, all, order }: { readonly shown: number; readonly all: number; readonly order: string }) {
  return all > shown ? (
    <p>
      Showing the {order} {grouped(shown)} of {grouped(all)}.
    </p>
  ) : null;
}

export interface Column {
  readonly title: string;
  readonly num?: boolean;
}

/**
 * A table that becomes one block per row where its box is narrow. The roles keep it a table for screen
 * readers then. The first cell of a row is its header.
 */
export function StackTable({
  label,
  columns,
  rows,
}: {
  readonly label: string;
  readonly columns: readonly Column[];
  readonly rows: ReadonlyArray<readonly ReactNode[]>;
}) {
  const [page, setPage] = useState(0);
  return (
    <>
      <div className="stack-box">
        <table role="table" className="data-table stack-table" aria-label={label}>
          <thead role="rowgroup">
            <tr role="row">
              {columns.map(({ title, num }) => (
                <th key={title} role="columnheader" scope="col" className={num ? "num" : undefined}>
                  {title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody role="rowgroup">
            {rows.slice(page * ROWS, (page + 1) * ROWS).map(([first, ...cells], index) => (
              <tr key={page * ROWS + index} role="row">
                <th role="rowheader" scope="row">
                  {first}
                </th>
                {cells.map((cell, at) => (
                  <td key={at} role="cell" className={columns[at + 1]?.num ? "num" : undefined}>
                    <span className="cell-label" aria-hidden="true">
                      {columns[at + 1]?.title}
                    </span>
                    <div className="cell-value">{cell}</div>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager page={page} pages={Math.ceil(rows.length / ROWS)} onPage={setPage} />
    </>
  );
}
