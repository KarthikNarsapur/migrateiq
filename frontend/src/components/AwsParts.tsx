/** What the results of an AWS account and of an Azure estate share. */

import { useEffect, useRef, useState, type ReactNode } from "react";
import { AlertIcon } from "../landing/icons";
import { regionText } from "../regions";
import { RESOURCE } from "./awsWords";
import { grouped } from "./format";
import { money, Pager } from "./ResultsView";

const ROWS = 20;
/** What a short list shows of its blocks at first. The number is also in screens.css. */
const SHORT = 5;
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

/** The rows of all kinds, or of the one that is chosen. */
export function FilteredTable<T>({
  id,
  label,
  columns,
  items,
  all,
  order,
  kindOf,
  row,
}: {
  /** Of the select. */
  readonly id: string;
  readonly label: string;
  readonly columns: readonly Column[];
  readonly items: readonly T[];
  readonly all: number;
  /** What the shown ones are, when `items` was cut. */
  readonly order: string;
  /** The words for the kind of one. */
  readonly kindOf: (item: T) => string;
  readonly row: (item: T) => readonly ReactNode[];
}) {
  const [chosen, setChosen] = useState("");
  const kinds = new Map<string, number>();
  for (const item of items) kinds.set(kindOf(item), (kinds.get(kindOf(item)) ?? 0) + 1);
  const visible = chosen === "" ? items : items.filter((item) => kindOf(item) === chosen);
  return (
    <>
      {kinds.size > 1 && (
        <div className="filter">
          <label className="field-label" htmlFor={id}>
            Show
          </label>
          <select id={id} className="region-select" value={chosen} onChange={(event) => setChosen(event.target.value)}>
            <option value="">All kinds ({items.length})</option>
            {[...kinds].map(([name, count]) => (
              <option key={name} value={name}>
                {name} ({count})
              </option>
            ))}
          </select>
          <p className="visually-hidden" role="status">
            {chosen !== "" && `${visible.length} of ${items.length} shown`}
          </p>
        </div>
      )}
      <Cut shown={items.length} all={all} order={order} />
      {/* Another filter starts again at the first page. */}
      <StackTable key={chosen} label={label} columns={columns} rows={visible.map(row)} short />
    </>
  );
}

export interface Column {
  readonly title: string;
  readonly num?: boolean;
  /** For sentences. */
  readonly wide?: boolean;
}

/**
 * A table that becomes one block per row where its box is narrow. The roles keep it a table for screen
 * readers then. The first cell of a row is its header. A `short` one shows its first blocks only, until
 * the user asks for all; CSS decides, so as a real table it is always whole.
 */
export function StackTable({
  label,
  columns,
  rows,
  short = false,
}: {
  readonly label: string;
  readonly columns: readonly Column[];
  readonly short?: boolean;
  readonly rows: ReadonlyArray<readonly ReactNode[]>;
}) {
  const [page, setPage] = useState(0);
  const [all, setAll] = useState(!short || rows.length <= SHORT);
  // The first row that "Show all" brought. The button with the focus is gone then.
  const next = useRef<HTMLTableRowElement>(null);
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current) next.current?.focus();
    asked.current = false;
  }, [all]);
  return (
    <div className="stack">
      <div className={all ? "stack-box" : "stack-box stack-short"}>
        <table role="table" className="data-table stack-table" aria-label={label}>
          <thead role="rowgroup">
            <tr role="row">
              {columns.map(({ title, num, wide }) => (
                <th key={title} role="columnheader" scope="col" className={num ? "num" : wide ? "col-wide" : undefined}>
                  {title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody role="rowgroup">
            {rows.slice(page * ROWS, (page + 1) * ROWS).map(([first, ...cells], index) => (
              <tr
                key={page * ROWS + index}
                role="row"
                {...(short && page === 0 && index === SHORT && { ref: next, tabIndex: -1 })}
              >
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
      {!all && (
        <button
          type="button"
          className="lp-btn btn-secondary show-all"
          onClick={() => {
            asked.current = true;
            setAll(true);
          }}
        >
          Show all ({grouped(rows.length)})<span className="visually-hidden"> of {label}</span>
        </button>
      )}
      <Pager page={page} pages={Math.ceil(rows.length / ROWS)} onPage={setPage} />
    </div>
  );
}
