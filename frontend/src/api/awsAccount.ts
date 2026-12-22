/**
 * The result of an AWS account assessment, as docs/aws-assessment-api.md defines it. One value that
 * breaks the contract refuses the whole result: a part left out would make a wrong total look right.
 * A field that is not known here is ignored. Texts come from the customer's file: render as text only.
 */

import { isRecord, isUtcTimestamp } from "./check";

const PARTS = ["servers", "disks", "cpu", "memory", "databases", "buckets", "commitments"] as const;
const COUNTS = ["servers", "disks", "databases", "buckets", "commitments"] as const;
const COST_STATUSES = ["available", "not_enabled", "denied", "no_data", "error"] as const;

const MAX_REGIONS = 60;
/** 50, and the rest added up as "Other". */
const MAX_COST_ROWS = 51;
const MAX_SERVERS = 500;
/** Generous: the backend limits texts to 64 and 256 before it normalises them, which can lengthen them. */
const SHORT_TEXT = 256;
const LONG_TEXT = 1024;
const MONEY = /^-?[0-9]{1,15}\.[0-9]{2}$/;
const MONTH = /^[0-9]{4}-(0[1-9]|1[0-2])$/;

export type UnreadPart = (typeof PARTS)[number];
export type CountName = (typeof COUNTS)[number];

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

export interface AwsAccount {
  readonly kind: "aws_account";
  readonly label: string;
  /** UTC. */
  readonly collectedAt: string;
  /** Empty when everything was read. Says nothing about the cost. */
  readonly unread: ReadonlyArray<{ readonly region: string; readonly parts: readonly UnreadPart[] }>;
  readonly counts: Readonly<Record<CountName, number>>;
  readonly cost: AwsCost;
  /** At most 500; counts.servers is the full number. */
  readonly servers: readonly AwsServer[];
}

class BadValue extends Error {}

function check(ok: boolean): asserts ok {
  if (!ok) throw new BadValue();
}

function record(value: unknown): Record<string, unknown> {
  check(isRecord(value));
  return value;
}

function list<T>(value: unknown, max: number, item: (value: Record<string, unknown>) => T): T[] {
  check(Array.isArray(value) && value.length <= max);
  return value.map((one) => item(record(one)));
}

function text(value: unknown, max = LONG_TEXT): string {
  // Counted in code points, as the backend does.
  check(typeof value === "string" && value !== "" && [...value].length <= max);
  return value;
}

function oneOf<T extends string>(value: unknown, allowed: readonly T[]): T {
  const found = allowed.find((one) => one === value);
  check(found !== undefined);
  return found;
}

function money(value: unknown): string {
  check(typeof value === "string" && MONEY.test(value));
  return value;
}

function count(value: unknown): number {
  check(typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
  return value;
}

function percent(value: unknown): number | null {
  check(value === null || (typeof value === "number" && value >= 0 && value <= 100));
  return value;
}

const orNull = <T>(value: unknown, parse: (value: unknown) => T): T | null => (value === null ? null : parse(value));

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

function parse(value: unknown): AwsAccount {
  const aws = record(value);
  check(isUtcTimestamp(aws.collected_at));
  const unread = list(aws.unread, MAX_REGIONS, (one) => {
    check(Array.isArray(one.parts) && one.parts.length > 0 && one.parts.length <= PARTS.length);
    return { region: text(one.region, SHORT_TEXT), parts: one.parts.map((part) => oneOf(part, PARTS)) };
  });
  check(aws.complete === (unread.length === 0));
  const found = record(aws.counts);
  const counts = Object.fromEntries(COUNTS.map((name) => [name, count(found[name])])) as Record<CountName, number>;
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
    label: text(aws.label, SHORT_TEXT),
    collectedAt: aws.collected_at,
    unread,
    counts,
    cost: parseCost(aws.cost),
    servers,
  };
}

/** Null when the value breaks the contract. */
export function parseAwsAccount(value: unknown): AwsAccount | null {
  try {
    return parse(value);
  } catch (error) {
    if (error instanceof BadValue) return null;
    throw error;
  }
}
