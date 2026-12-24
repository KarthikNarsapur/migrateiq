/**
 * The result of an AWS account assessment, as docs/aws-assessment-api.md defines it. One value that
 * breaks the contract refuses the whole result: a part left out would make a wrong total look right.
 * A field that is not known here is ignored. Texts come from the customer's file: render as text only.
 */

import { parseAdvice, type AwsAdvice } from "./awsAdvice";
import { BadValue, check, count, isUtcTimestamp, list, money, oneOf, orNull, percent, record, SHORT_TEXT, text } from "./check";

const PARTS = ["servers", "disks", "cpu", "memory", "databases", "buckets", "commitments", "load_balancers", "nat_gateways", "addresses", "snapshots", "file_systems", "traffic"] as const;
const COUNTS = ["servers", "disks", "databases", "buckets", "commitments"] as const;
/** Not in a result that was made from a file before version 3. */
const MORE_COUNTS = ["load_balancers", "nat_gateways", "addresses", "snapshots", "file_systems"] as const;
const COST_STATUSES = ["available", "not_enabled", "denied", "no_data", "error"] as const;

const MAX_REGIONS = 60;
/** 50, and the rest added up as "Other". */
const MAX_COST_ROWS = 51;
const MAX_SERVERS = 500;
const MONTH = /^[0-9]{4}-(0[1-9]|1[0-2])$/;

export type UnreadPart = (typeof PARTS)[number];
export type CountName = (typeof COUNTS)[number];
export type MoreCountName = (typeof MORE_COUNTS)[number];

/** A decimal string with two decimals. */
export interface CostRow {
  readonly name: string;
  readonly amount: string;
}

export type AwsCost =
  | { readonly status: Exclude<(typeof COST_STATUSES)[number], "available"> }
  | {
      readonly status: "available";
      /** YYYY-MM. */
      readonly month: string;
      readonly currency: "USD";
      /** Before credits, refunds and taxes. Null when the bill has no line for it. */
      readonly total: string | null;
      /** After negotiated discounts, before credits. Null when not known. */
      readonly netTotal: string | null;
      /** Null when the bill lists none. */
      readonly credits: string | null;
      readonly byService: readonly CostRow[];
      readonly byRegion: readonly CostRow[];
    };

export interface AwsServer {
  readonly id: string;
  readonly name: string | null;
  readonly region: string;
  readonly type: string;
  readonly state: string;
  readonly platform: string;
  /** Percent. Null when there is no data. */
  readonly cpuAverage: number | null;
  readonly cpuP95: number | null;
}

export interface AwsAccount extends AwsAdvice {
  readonly kind: "aws_account";
  /** Whether there are a PDF and a CSV to download. Results from before the reports do not say it. */
  readonly reports: boolean;
  readonly label: string;
  /** UTC. */
  readonly collectedAt: string;
  /** Empty when everything was read. Says nothing about the cost. */
  readonly unread: ReadonlyArray<{ readonly region: string; readonly parts: readonly UnreadPart[] }>;
  readonly counts: Readonly<Record<CountName, number> & Partial<Record<MoreCountName, number>>>;
  readonly cost: AwsCost;
  /** At most 500; counts.servers is the full number. */
  readonly servers: readonly AwsServer[];
}

function parseCost(value: unknown): AwsCost {
  const cost = record(value);
  const status = oneOf(cost.status, COST_STATUSES);
  const rows = (rowsOf: unknown): CostRow[] =>
    list(rowsOf, MAX_COST_ROWS, (row) => ({ name: text(row.name), amount: money(row.amount) }));
  const byService = rows(cost.by_service);
  const byRegion = rows(cost.by_region);
  if (status !== "available") {
    const { month, currency, total, net_total: net, credits } = cost;
    check([month, currency, total, net, credits].every((one) => one === null));
    check(byService.length === 0 && byRegion.length === 0);
    return { status };
  }
  check(typeof cost.month === "string" && MONTH.test(cost.month));
  return {
    status,
    month: cost.month,
    currency: oneOf(cost.currency, ["USD"]),
    total: orNull(cost.total, money),
    netTotal: orNull(cost.net_total, money),
    credits: orNull(cost.credits, money),
    byService,
    byRegion,
  };
}

function parse(value: unknown, reports: unknown): AwsAccount {
  const aws = record(value);
  check(isUtcTimestamp(aws.collected_at));
  const unread = list(aws.unread, MAX_REGIONS, (one) => {
    check(Array.isArray(one.parts) && one.parts.length > 0 && one.parts.length <= PARTS.length);
    return { region: text(one.region, SHORT_TEXT), parts: one.parts.map((part) => oneOf(part, PARTS)) };
  });
  check(aws.complete === (unread.length === 0));
  const found = record(aws.counts);
  const names = MORE_COUNTS.some((name) => name in found) ? [...COUNTS, ...MORE_COUNTS] : COUNTS;
  const counts = Object.fromEntries(names.map((name) => [name, count(found[name])])) as AwsAccount["counts"];
  const servers = list(aws.servers, MAX_SERVERS, (server) => ({
    id: text(server.id),
    name: orNull(server.name, text),
    region: text(server.region, SHORT_TEXT),
    type: text(server.type),
    state: text(server.state),
    platform: text(server.platform),
    cpuAverage: percent(server.cpu_average),
    cpuP95: percent(server.cpu_p95),
  }));
  check(aws.servers_shown === servers.length && servers.length <= counts.servers);
  return {
    kind: "aws_account",
    reports: reports === true,
    label: text(aws.label, SHORT_TEXT),
    collectedAt: aws.collected_at,
    unread,
    counts,
    cost: parseCost(aws.cost),
    servers,
    ...parseAdvice(aws),
  };
}

/** From `aws` and `reports` of the body. Null when the value breaks the contract. */
export function parseAwsAccount(value: unknown, reports?: unknown): AwsAccount | null {
  try {
    return parse(value, reports);
  } catch (error) {
    if (error instanceof BadValue) return null;
    throw error;
  }
}
