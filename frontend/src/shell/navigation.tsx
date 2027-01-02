/**
 * The sidebar menu: the four migration options and the entries under each.
 */

import type { ReactNode } from "react";
import { AwsToAwsIcon, AzureToAwsIcon, GcpToAwsIcon, MigrateIcon } from "../landing/icons";
import type { Route } from "../router";
import type { OptionId } from "../tracker/tracker";

export interface NavEntry {
  readonly label: string;
  readonly route: Route;
}

export interface NavOption {
  readonly id: OptionId;
  readonly label: string;
  readonly icon: ReactNode;
  /** The option's own page. */
  readonly overview: Route;
  readonly entries: readonly NavEntry[];
  /** Every route that belongs to this option, its overview included. An assessment has its own option. */
  readonly routes: ReadonlyArray<Route["name"]>;
}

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
    entries: [
      { label: "New assessment", route: { name: "gcp-to-aws" } },
      { label: "History", route: { name: "gcp-history" } },
    ],
    routes: ["gcp-to-aws", "gcp-history"],
  },
];
