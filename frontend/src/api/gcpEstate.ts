/**
 * The result of a Google Cloud estate, as docs/gcp-assessment-api.md defines it, in the form that
 * components/EstateResultsView.tsx reads: a project is a "subscription" there, with the cost status of its
 * billing account. One value that breaks the contract refuses the whole result. Codes stay plain strings
 * (words: components/gcpWords.ts). Texts come from the customer's file: render as text only.
 */

import type { CostRow } from "./awsAccount";
import {
  cost,
  currency,
  matching,
  MAX_COST_ROWS,
  MAX_ITEMS,
  MAX_REASON_ROWS,
  MONTH,
  parseComparison,
  parseItem,
  parseTotal,
  type AzureEstate,
  type AzureMove,
  type AzureSubscription,
} from "./azureEstate";
import { BadValue, check, code, count, countOf, date, isUtcTimestamp, list, money, orNull, record, SHORT_TEXT, text, texts } from "./check";

/** In the order of the page. */
const COUNTS = [
  "servers",
  "disks",
  "sql_instances",
  "alloydb_clusters",
  "alloydb_instances",
  "spanner_instances",
  "buckets",
  "commitments",
  "node_groups",
] as const;

const MAX_PROJECTS = 500;
const MAX_BILLING_ACCOUNTS = 100;
const MAX_COMMITMENTS = 2_000;
/** More than all codes have. */
const MAX_CODE_ROWS = 50;

/** The statuses of a bill that has a cost. */
export const WITH_COST: readonly string[] = ["available", "standard_only"];
/** The page's own code, for a project whose billing account could not be read. */
export const NO_ACCOUNT = "billing_account_not_read";

export interface GcpBill {
  readonly key: string;
  readonly costStatus: string;
  readonly warnings: readonly string[];
  /** The bill also has costs of projects that are not in the file. Null without a cost. */
  readonly otherProjects: boolean | null;
}

/** Not in the total of the month. A credit is below zero. */
export interface NotInTotal {
  readonly code: string;
  readonly amount: string;
}

/** The customer pays it until it ends, also after a move. */
export interface GcpCommitment {
  /** `project/region/name`. */
  readonly id: string;
  readonly region: string;
  readonly state: string;
  readonly category: string;
  readonly type: string;
  readonly months: number | null;
  readonly vcpus: number;
  readonly memoryGib: number;
  readonly gpus: number;
  readonly localSsdGib: number;
  readonly licences: number;
  readonly autoRenew: boolean;
  /** UTC. */
  readonly endsAt: string | null;
}

export interface GcpMove extends AzureMove {
  /** The first to end first. */
  readonly commitments: readonly GcpCommitment[];
  /** The bill has fees of commitments whose end is not in the file. */
  readonly spendBasedCommitments: boolean;
  /** What is no item and has no service, by code. Part of `notAnalysed` in the totals. */
  readonly otherCosts: ReadonlyArray<{ readonly currency: string; readonly code: string; readonly amount: string }>;
  /** What only the bill names. */
  readonly counted: ReadonlyArray<{ readonly service: string; readonly count: number }>;
}

export interface GcpEstate extends Omit<AzureEstate, "kind" | "counts" | "cost" | "move"> {
  readonly kind: "gcp_estate";
  readonly counts: Readonly<Record<(typeof COUNTS)[number], number>>;
  readonly cost: ReadonlyArray<{
    readonly currency: string;
    readonly total: string;
    readonly byService: readonly CostRow[];
    readonly notInTotal: readonly NotInTotal[];
  }>;
  /** The projects. */
  readonly subscriptions: readonly AzureSubscription[];
  /** Billing accounts that no project of the file has now. */
  readonly otherBills: readonly GcpBill[];
  /** A bill also has costs of projects that are not in the file. */
  readonly otherProjects: boolean;
  readonly move: GcpMove | null;
}

function flag(value: unknown): boolean {
  check(typeof value === "boolean");
  return value;
}

function size(value: unknown): number {
  check(typeof value === "number" && Number.isFinite(value) && value >= 0);
  return value;
}

function time(value: unknown): string {
  check(isUtcTimestamp(value));
  return value;
}

function parseBill(one: Record<string, unknown>): GcpBill {
  const costStatus = code(one.cost_status);
  const otherProjects = orNull(one.other_projects, flag);
  check(!WITH_COST.includes(costStatus) || otherProjects !== null);
  return { key: code(one.key), costStatus, warnings: texts(one.warnings), otherProjects };
}

const parseCommitment = (one: Record<string, unknown>): GcpCommitment => ({
  id: text(one.id),
  region: code(one.region),
  state: code(one.state),
  category: code(one.category),
  type: code(one.type),
  months: orNull(one.months, count),
  vcpus: count(one.vcpus),
  memoryGib: size(one.memory_gib),
  gpus: count(one.gpus),
  localSsdGib: count(one.local_ssd_gib),
  licences: count(one.licences),
  autoRenew: flag(one.auto_renew),
  endsAt: orNull(one.ends_at, time),
});

function parseMove(value: unknown): GcpMove {
  const move = record(value);
  const data = record(move.data);
  const items = list(move.items, MAX_ITEMS, parseItem);
  // Always null until there are list prices of Google (docs/gcp-assessment-api.md): nothing could show where a date is from.
  check(move.gcp_prices_as_of === null);
  return {
    pricesAsOf: date(move.prices_as_of),
    azurePricesAsOf: null,
    totals: list(move.totals, MAX_BILLING_ACCOUNTS, parseTotal),
    comparison: parseComparison(move.comparison),
    commitments: list(move.commitments, MAX_COMMITMENTS, parseCommitment),
    spendBasedCommitments: flag(move.spend_based_commitments),
    awsOnDemand: cost(move.aws_on_demand),
    awsSavingsPlan: cost(move.aws_savings_plan),
    withoutAwsPrice: count(move.without_aws_price),
    madeSmaller: count(move.made_smaller),
    items,
    itemsCount: countOf(move.items_count, items),
    notCompared: list(move.not_compared, MAX_REASON_ROWS, (one) => ({
      kind: code(one.kind),
      reason: code(one.reason),
      items: count(one.items),
    })),
    notAnalysed: list(move.not_analysed, MAX_BILLING_ACCOUNTS * MAX_COST_ROWS, (one) => ({
      currency: currency(one.currency),
      category: text(one.category),
      amount: money(one.amount),
    })),
    otherCosts: list(move.other_costs, MAX_BILLING_ACCOUNTS * MAX_CODE_ROWS, (one) => ({
      currency: currency(one.currency),
      code: code(one.code),
      amount: money(one.amount),
    })),
    counted: list(move.counted, MAX_COST_ROWS, (one) => ({ service: text(one.service), count: count(one.count) })),
    data: {
      disksGb: money(data.disks_gb),
      databasesGb: money(data.databases_gb),
      blobsGb: money(data.buckets_gb),
      totalGb: money(data.total_gb),
      unknownSizes: count(data.unknown_sizes),
    },
    notPriced: texts(move.not_priced),
  };
}

/** Without a bill there is no month, and nothing may look like a cost of today or a saving. */
function checkWithoutBill({ totals, items, comparison, notAnalysed, otherCosts }: GcpMove): void {
  check(totals.length === 0 && notAnalysed.length === 0 && otherCosts.length === 0);
  check(items.every((one) => one.today === null && one.todayUsd === null));
  check(comparison.noSaving !== null && comparison.items === 0);
}

/**
 * The lowest share that one currency of a saving must reach. The service asks for 80 percent of all currencies
 * together, in USD (`compare` in core/estate_move.py), so at least one has about as much. Not exactly: the rows of
 * a bill can have different rates to USD.
 */
const MIN_LARGEST_SHARE = 0.75;

/** A saving needs compared items with both costs, and a bill that has the cost of single resources. */
function checkSaving({ totals, comparison, awsOnDemand }: GcpMove, costs: GcpEstate["cost"], bills: readonly GcpBill[]): void {
  check(comparison.items > 0 && comparison.awsOnDemand !== null && awsOnDemand !== null);
  check(bills.some(({ costStatus }) => costStatus === "available"));
  const currencies = (rows: ReadonlyArray<{ readonly currency: string }>): string => rows.map((one) => one.currency).sort().join();
  check(totals.length > 0 && currencies(totals) === currencies(costs));
  check(totals.some(({ comparedShare }) => comparedShare !== null && Number(comparedShare) >= MIN_LARGEST_SHARE));
}

function parse(body: Record<string, unknown>): GcpEstate {
  // Rule 13: the service refuses such a result itself. The contract does not say that it sends the field.
  check(body.customer_presentable === undefined || body.customer_presentable === true);
  const gcp = record(body.gcp);
  const all = list(gcp.billing_accounts, MAX_BILLING_ACCOUNTS, parseBill);
  const bills = new Map(all.map((bill) => [bill.key, bill]));
  check(bills.size === all.length);
  const used = new Set<string>();
  const subscriptions = list(gcp.projects, MAX_PROJECTS, (one): AzureSubscription => {
    const account = orNull(one.billing_account, code);
    const bill = account === null ? null : bills.get(account);
    check(bill !== undefined);
    if (bill !== null) used.add(bill.key);
    return {
      key: code(one.key),
      name: text(one.name, SHORT_TEXT),
      unread: texts(one.unread),
      warnings: bill?.warnings ?? [],
      costStatus: bill?.costStatus ?? NO_ACCOUNT,
    };
  });
  check(gcp.complete === subscriptions.every(({ unread }) => unread.length === 0));
  const found = record(gcp.counts);
  const costs = list(gcp.cost, MAX_BILLING_ACCOUNTS, (one) => ({
    currency: currency(one.currency),
    total: money(one.total),
    byService: list(one.by_service, MAX_COST_ROWS, (row) => ({ name: text(row.name), amount: money(row.amount) })),
    notInTotal: list(one.not_in_total, MAX_CODE_ROWS, (row) => ({ code: code(row.code), amount: money(row.amount) })),
  }));
  const month = orNull(gcp.month, (one) => matching(one, MONTH));
  check((month === null) === (costs.length === 0));
  check(month !== null || !all.some(({ costStatus }) => WITH_COST.includes(costStatus)));
  const move = orNull(gcp.move, parseMove);
  const moveUnavailable = orNull(gcp.move_unavailable, code);
  check((move === null) !== (moveUnavailable === null));
  if (move !== null && month === null) checkWithoutBill(move);
  if (move !== null && move.comparison.noSaving === null) checkSaving(move, costs, all);
  return {
    kind: "gcp_estate",
    reports: body.reports === true,
    label: text(gcp.label, SHORT_TEXT),
    collectedAt: time(gcp.collected_at),
    targetRegion: code(gcp.target_region),
    month,
    subscriptions,
    otherBills: all.filter(({ key }) => !used.has(key)),
    otherProjects: all.some((bill) => bill.otherProjects === true),
    counts: Object.fromEntries(COUNTS.map((name) => [name, count(found[name])])) as GcpEstate["counts"],
    cost: costs,
    move,
    moveUnavailable,
  };
}

/** From the whole completed body. Null when it breaks the contract. */
export function parseGcpEstate(body: Record<string, unknown>): GcpEstate | null {
  try {
    return parse(body);
  } catch (error) {
    if (error instanceof BadValue) return null;
    throw error;
  }
}
