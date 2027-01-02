/**
 * The result of an Azure estate, as docs/azure-assessment-api.md defines it. As for an AWS account, one
 * value that breaks the contract refuses the whole result. Codes stay plain strings: the page has a
 * neutral sentence for one that it does not know (components/azureWords.ts). Texts come from the
 * customer's file: render as text only.
 */

import type { CostRow } from "./awsAccount";
import { BadValue, check, code, count, countOf, date, isUtcTimestamp, list, money, orNull, record, SHORT_TEXT, text, texts } from "./check";

const COUNTS = ["servers", "scale_sets", "disks", "databases", "storage_accounts"] as const;
export type AzureCount = (typeof COUNTS)[number];

const MAX_SUBSCRIPTIONS = 100;
/** 50, and the rest added up as "Other". */
export const MAX_COST_ROWS = 51;
export const MAX_ITEMS = 500;
/** More than all kinds with all reasons. */
export const MAX_REASON_ROWS = 500;
export const MONTH = /^[0-9]{4}-(0[1-9]|1[0-2])$/;
const CURRENCY = /^[A-Z]{3}$/;
const SHARE = /^(0\.[0-9]{2}|1\.00)$/;

/** Money is a decimal string with two decimals. Null when it is not known, never zero instead. */
type Money = string | null;

export interface AzureSubscription {
  /** How the IDs of its resources start. */
  readonly key: string;
  readonly name: string;
  readonly unread: readonly string[];
  readonly warnings: readonly string[];
  readonly costStatus: string;
}

export interface AzureItem {
  readonly kind: string;
  /** `subscription/resource group/name`. */
  readonly id: string;
  readonly region: string;
  /** At most 20; resourcesCount is the full number. */
  readonly resources: readonly string[];
  readonly resourcesCount: number;
  readonly target: string | null;
  readonly count: number;
  readonly multiAz: boolean;
  readonly currency: string | null;
  /** Last month, in `currency`. An estimate when the move has azurePricesAsOf. */
  readonly today: Money;
  readonly todayUsd: Money;
  readonly awsOnDemand: Money;
  /** Null as well for what Savings Plans are not for. */
  readonly awsSavingsPlan: Money;
  /** Why it is not compared. Empty exactly when it is. */
  readonly reasons: readonly string[];
  readonly notes: readonly string[];
  readonly confidence: string;
}

/** `total` is the sum of the other three. */
export interface AzureTotal {
  readonly currency: string;
  readonly total: string;
  readonly compared: string;
  readonly notCompared: string;
  readonly notAnalysed: string;
  /** From "0.00" to "1.00" of the cost of all items, never rounded up. Null without such a cost. */
  readonly comparedShare: string | null;
}

export interface AzureMove {
  readonly pricesAsOf: string;
  /**
   * Not null when the file has no cost. Every `today` and total is then an estimate from Microsoft's
   * public list prices of this date, in USD, and never what the customer pays.
   */
  readonly azurePricesAsOf: string | null;
  readonly totals: readonly AzureTotal[];
  /** USD a month, for the compared items only. A saving below zero means that AWS costs more. */
  readonly comparison: {
    readonly items: number;
    readonly todayUsd: Money;
    /** The part of todayUsd whose AWS price has low confidence. */
    readonly lowConfidenceUsd: Money;
    readonly awsOnDemand: Money;
    readonly awsSavingsPlan: Money;
    readonly savingOnDemand: Money;
    readonly savingSavingsPlan: Money;
    /** Why there is no saving to state. Null when there is one. */
    readonly noSaving: string | null;
  };
  /** Everything that has an AWS price, compared or not. */
  readonly awsOnDemand: Money;
  readonly awsSavingsPlan: Money;
  readonly withoutAwsPrice: number;
  /** Servers with a smaller size than today. Null for a result that was stored before this field existed. */
  readonly madeSmaller: number | null;
  /** At most 500, the most expensive first; itemsCount is the full number. */
  readonly items: readonly AzureItem[];
  readonly itemsCount: number;
  /** One with several reasons counts once for each. */
  readonly notCompared: ReadonlyArray<{ readonly kind: string; readonly reason: string; readonly items: number }>;
  readonly notAnalysed: ReadonlyArray<{ readonly currency: string; readonly category: string; readonly amount: string }>;
  readonly data: {
    readonly disksGb: string;
    readonly databasesGb: string;
    readonly blobsGb: string;
    readonly totalGb: string;
    readonly unknownSizes: number;
  };
  readonly notPriced: readonly string[];
}

export interface AzureEstate {
  readonly kind: "azure_estate";
  /** Whether there are a PDF and a CSV to download. */
  readonly reports: boolean;
  readonly label: string;
  /** UTC. */
  readonly collectedAt: string;
  readonly targetRegion: string;
  /** YYYY-MM. Null when no subscription has a cost. */
  readonly month: string | null;
  readonly subscriptions: readonly AzureSubscription[];
  readonly counts: Readonly<Record<AzureCount, number>>;
  /** One for each currency. Never add them up. */
  readonly cost: ReadonlyArray<{ readonly currency: string; readonly total: string; readonly byService: readonly CostRow[] }>;
  readonly move: AzureMove | null;
  /** Why there is no comparison. Null when there is one. */
  readonly moveUnavailable: string | null;
}

export const cost = (value: unknown): Money => orNull(value, money);

export function matching(value: unknown, pattern: RegExp): string {
  check(typeof value === "string" && pattern.test(value));
  return value;
}

export const currency = (value: unknown): string => matching(value, CURRENCY);

export function parseItem(one: Record<string, unknown>): AzureItem {
  const resources = texts(one.resources);
  check(typeof one.multi_az === "boolean");
  // An amount without its currency cannot be shown.
  check(one.today === null || one.currency !== null);
  return {
    kind: code(one.kind),
    id: text(one.id),
    region: code(one.region),
    resources,
    resourcesCount: countOf(one.resources_count, resources),
    target: orNull(one.target, code),
    count: count(one.count),
    multiAz: one.multi_az,
    currency: orNull(one.currency, currency),
    today: cost(one.today),
    todayUsd: cost(one.today_usd),
    awsOnDemand: cost(one.aws_on_demand),
    awsSavingsPlan: cost(one.aws_savings_plan),
    reasons: texts(one.reasons),
    notes: texts(one.notes),
    confidence: code(one.confidence),
  };
}

export function parseComparison(value: unknown): AzureMove["comparison"] {
  const one = record(value);
  const comparison = {
    items: count(one.items),
    todayUsd: cost(one.today_usd),
    lowConfidenceUsd: cost(one.low_confidence_usd),
    awsOnDemand: cost(one.aws_on_demand),
    awsSavingsPlan: cost(one.aws_savings_plan),
    savingOnDemand: cost(one.saving_on_demand),
    savingSavingsPlan: cost(one.saving_savings_plan),
    noSaving: orNull(one.no_saving, code),
  };
  // A saving has its limits beside it, and none has its reason.
  if (comparison.noSaving === null) {
    check(comparison.savingOnDemand !== null && comparison.lowConfidenceUsd !== null && comparison.todayUsd !== null);
  } else {
    check(comparison.savingOnDemand === null && comparison.savingSavingsPlan === null);
  }
  return comparison;
}

export const parseTotal = (one: Record<string, unknown>): AzureTotal => ({
  currency: currency(one.currency),
  total: money(one.total),
  compared: money(one.compared),
  notCompared: money(one.not_compared),
  notAnalysed: money(one.not_analysed),
  comparedShare: orNull(one.compared_share, (share) => matching(share, SHARE)),
});

function parseMove(value: unknown): AzureMove {
  const move = record(value);
  const data = record(move.data);
  const items = list(move.items, MAX_ITEMS, parseItem);
  return {
    pricesAsOf: date(move.prices_as_of),
    // Results stored before this field existed do not have it.
    azurePricesAsOf: orNull(move.azure_prices_as_of ?? null, date),
    totals: list(move.totals, MAX_SUBSCRIPTIONS, parseTotal),
    comparison: parseComparison(move.comparison),
    awsOnDemand: cost(move.aws_on_demand),
    awsSavingsPlan: cost(move.aws_savings_plan),
    withoutAwsPrice: count(move.without_aws_price),
    madeSmaller: orNull(move.made_smaller ?? null, count),
    items,
    itemsCount: countOf(move.items_count, items),
    notCompared: list(move.not_compared, MAX_REASON_ROWS, (one) => ({
      kind: code(one.kind),
      reason: code(one.reason),
      items: count(one.items),
    })),
    notAnalysed: list(move.not_analysed, MAX_SUBSCRIPTIONS * MAX_COST_ROWS, (one) => ({
      currency: currency(one.currency),
      category: text(one.category),
      amount: money(one.amount),
    })),
    data: {
      disksGb: money(data.disks_gb),
      databasesGb: money(data.databases_gb),
      blobsGb: money(data.blobs_gb),
      totalGb: money(data.total_gb),
      unknownSizes: count(data.unknown_sizes),
    },
    notPriced: texts(move.not_priced),
  };
}

/** List prices are in USD, and never stand beside a cost from the file. */
function checkEstimate({ totals, items, notAnalysed }: AzureMove, month: string | null): void {
  check(month === null && notAnalysed.length === 0);
  check(totals.every((one) => one.currency === "USD" && one.notAnalysed === "0.00"));
  check(items.every((one) => one.currency === null || one.currency === "USD"));
}

function parse(value: unknown, reports: unknown): AzureEstate {
  const azure = record(value);
  check(isUtcTimestamp(azure.collected_at));
  const subscriptions = list(azure.subscriptions, MAX_SUBSCRIPTIONS, (one) => ({
    key: code(one.key),
    name: text(one.name, SHORT_TEXT),
    unread: texts(one.unread),
    warnings: texts(one.warnings),
    costStatus: code(one.cost_status),
  }));
  check(azure.complete === subscriptions.every(({ unread }) => unread.length === 0));
  const found = record(azure.counts);
  const costs = list(azure.cost, MAX_SUBSCRIPTIONS, (one) => ({
    currency: currency(one.currency),
    total: money(one.total),
    byService: list(one.by_service, MAX_COST_ROWS, (row) => ({ name: text(row.name), amount: money(row.amount) })),
  }));
  const month = orNull(azure.month, (one) => matching(one, MONTH));
  check((month === null) === (costs.length === 0));
  const move = orNull(azure.move, parseMove);
  const moveUnavailable = orNull(azure.move_unavailable, code);
  check((move === null) !== (moveUnavailable === null));
  // Without a month there is no cost either: checked above.
  if (move !== null && move.azurePricesAsOf !== null) checkEstimate(move, month);
  // Totals come from a bill, which has a month, or are an estimate, which says so with its date.
  check(move === null || move.azurePricesAsOf !== null || month !== null || move.totals.length === 0);
  return {
    kind: "azure_estate",
    reports: reports === true,
    label: text(azure.label, SHORT_TEXT),
    collectedAt: azure.collected_at,
    targetRegion: code(azure.target_region),
    month,
    subscriptions,
    counts: Object.fromEntries(COUNTS.map((name) => [name, count(found[name])])) as AzureEstate["counts"],
    cost: costs,
    move,
    moveUnavailable,
  };
}

/** From `azure` and `reports` of the body. Null when the value breaks the contract. */
export function parseAzureEstate(value: unknown, reports?: unknown): AzureEstate | null {
  try {
    return parse(value, reports);
  } catch (error) {
    if (error instanceof BadValue) return null;
    throw error;
  }
}
