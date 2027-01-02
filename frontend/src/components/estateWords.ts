/** What makes a saving look better than it can be, for every cloud. The same as in core/estate_report.py. */

import { grouped } from "./format";

/** A bill cannot show this. Only beside a saving from a bill. */
export const SIZE_TODAY =
  "The bill does not show every size, so we compare last month's cost with what you have today. If you made something smaller or emptied it since then, the saving looks too high.";

export const MADE_SMALLER =
  " a smaller size on AWS than today, which lowers the AWS price. The size is for the use that a server stayed below for 95 percent of the last 14 days, plus 25 percent. Short peaks are not in it, so test the size before you move.";

/** `count` is null for a result that was stored before it was counted. */
export function sizeNotes(count: number | null, savingFromBill: boolean): string[] {
  return [
    ...(count === null || count === 0
      ? []
      : [`${grouped(count)} ${count === 1 ? "server gets" : "servers get"}${MADE_SMALLER}`]),
    ...(savingFromBill ? [SIZE_TODAY] : []),
  ];
}
