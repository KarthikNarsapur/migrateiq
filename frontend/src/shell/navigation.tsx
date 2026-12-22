/** The sidebar menu. Add an area by adding an item here; only areas that exist are listed. */

import type { ReactNode } from "react";
import { MigrateIcon } from "../landing/icons";
import type { Route } from "../router";

export interface NavItem {
  readonly id: string;
  readonly label: string;
  readonly icon: ReactNode;
  /** Where the item leads. */
  readonly route: Route;
  /** Every route that belongs to this area; the item is marked current on all of them. */
  readonly routes: ReadonlyArray<Route["name"]>;
}

export const NAV_ITEMS: readonly NavItem[] = [
  {
    id: "on-prem-to-aws",
    label: "On-Prem to AWS Migration",
    icon: <MigrateIcon />,
    route: { name: "upload" },
    routes: ["upload", "assessment"],
  },
];
