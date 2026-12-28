/**
 * The sidebar menu: the four migration options and the entries under each.
 *
 * An entry with `route: null` does not exist yet: it is shown as text with "Coming soon" and leads
 * nowhere. To turn one on, add its route in router.ts, give the entry that route and list the route
 * name in the option's `routes`.
 */

import type { ReactNode } from "react";
import { AwsToAwsIcon, AzureToAwsIcon, GcpToAwsIcon, MigrateIcon } from "../landing/icons";
import type { Route } from "../router";
import type { OptionId } from "../tracker/tracker";

export interface NavEntry {
  readonly label: string;
  /** Where the entry leads; null while it is not available. */
  readonly route: Route | null;
}

export interface NavOption {
  readonly id: OptionId;
  readonly label: string;
  readonly icon: ReactNode;
  /** The option's own page. */
  readonly overview: Route;
  /** Whose servers it is for, for an option that is not available yet (PlannedScreen.tsx). */
  readonly plannedSource?: string;
  readonly entries: readonly NavEntry[];
  /** Every route that belongs to this option, its overview included. An assessment has its own option. */
  readonly routes: ReadonlyArray<Route["name"]>;
}

const COMING_SOON: readonly NavEntry[] = [
  { label: "New assessment", route: null },
  { label: "History", route: null },
];

export const NAV_OPTIONS: readonly NavOption[] = [
  {
    id: "on-prem-to-aws",
    label: "On-Prem to AWS",
    icon: <MigrateIcon />,
    overview: { name: "overview" },
    entries: [
      { label: "New assessment", route: { name: "upload" } },
      { label: "History", route: { name: "history" } },
    ],
    routes: ["overview", "upload", "history"],
  },
  {
    id: "aws-to-aws",
    label: "AWS to AWS",
    icon: <AwsToAwsIcon />,
    overview: { name: "aws-to-aws" },
    entries: [
      { label: "New assessment", route: { name: "aws-to-aws" } },
      { label: "History", route: { name: "aws-history" } },
    ],
    routes: ["aws-to-aws", "aws-history", "aws-connect"],
  },
  {
    id: "azure-to-aws",
    label: "Azure to AWS",
    icon: <AzureToAwsIcon />,
    overview: { name: "azure-to-aws" },
    entries: [
      { label: "New assessment", route: { name: "azure-to-aws" } },
      { label: "History", route: { name: "azure-history" } },
    ],
    routes: ["azure-to-aws", "azure-history", "azure-connect"],
  },
  {
    id: "gcp-to-aws",
    label: "GCP to AWS",
    icon: <GcpToAwsIcon />,
    overview: { name: "gcp-to-aws" },
    plannedSource: "existing Google Cloud",
    entries: COMING_SOON,
    routes: ["gcp-to-aws"],
  },
];
