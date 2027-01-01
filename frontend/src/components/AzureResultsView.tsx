/** The result of an Azure estate: the shared page, with the words that are only for Azure. */

import type { AppConfig } from "../config";
import type { AzureEstate } from "../api/azureEstate";
import * as codes from "./azureWords";
import { EstateResultsView, type EstateWords } from "./EstateResultsView";

export const PREVIEW = "The figures have not yet been checked against a real Azure bill.";

const WORDS: EstateWords = {
  code: "azure",
  cloud: "Azure",
  aListPrice: "an Azure list price",
  place: "subscription",
  storageKind: "storage_accounts",
  members: "databases and pools",
  data: [
    ["Disks", "disksGb", ["disks"]],
    ["Databases", "databasesGb", ["databases"]],
    ["Blobs", "blobsGb", ["storage_accounts"]],
  ],
  preview: PREVIEW,
  without: "Without tax, support plans and credits",
  estimate: (day) =>
    `The file has no cost, so the Azure side is Microsoft's public list prices of ${day}, for a full month of 730 hours. It is not what you pay. Discounts, reservations, savings plans, disk operations, storage requests, backups and network traffic are not in it. For a real comparison, run the script with a role that can read costs.`,
  hidden:
    "Azure does not say what the person who ran the script may not see. If something is missing here, nothing marks it. Check that the numbers look right.",
  codes,
};

export function AzureResultsView(props: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly estate: AzureEstate;
}) {
  return <EstateResultsView {...props} words={WORDS} />;
}
