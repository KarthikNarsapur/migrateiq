/**
 * Savings and the move in the result of an AWS account (docs/aws-assessment-api.md). The codes stay
 * plain strings: the page has a neutral sentence for one it does not know (components/awsWords.ts).
 */

import { check, count, isUtcTimestamp, list, money, oneOf, orNull, percent, record, SHORT_TEXT, text } from "./check";

/** The rows of a long list. The `_count` beside it is the full number. */
const MAX_ROWS = 500;
const MAX_CODES = 50;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
const HOURLY = /^[0-9]{1,15}(\.[0-9]{1,30})?$/;

/** Money is a decimal string with two decimals. Null when it is not known, never zero instead. */
type Money = string | null;

export interface Suggestion {
  readonly kind: string;
  readonly resource: {
    readonly kind: string;
    readonly region: string | null;
    readonly id: string | null;
    readonly name: string | null;
  };
  readonly current: string;
  readonly proposed: string;
  readonly today: Money;
  readonly after: Money;
  readonly saving: Money;
  readonly confidence: string;
  readonly notes: readonly string[];
  readonly upfront: Money;
  readonly cpuP95: number | null;
  readonly cpuMaximum: number | null;
  readonly memoryMaximum: number | null;
}

export interface BillRow {
  readonly region: string;
  readonly service: string;
  /** Null where the list has one reason for all. */
  readonly reason: string | null;
  readonly amount: Money;
}

export interface Savings {
  readonly basis: "bill" | "list";
  /** YYYY-MM-DD. */
  readonly pricesAsOf: string;
  readonly today: Money;
  readonly after: Money;
  readonly saving: Money;
  readonly suggestions: readonly Suggestion[];
  readonly suggestionsCount: number;
  /** Never in a total, and not to be added up. */
  readonly options: readonly Suggestion[];
  readonly optionsCount: number;
  readonly noPlan: string | null;
  readonly skipped: ReadonlyArray<{ readonly resourceKind: string; readonly reason: string; readonly count: number }>;
  readonly unmatched: {
    readonly total: Money;
    readonly byReason: ReadonlyArray<{ readonly reason: string; readonly amount: Money }>;
    readonly rows: readonly BillRow[];
    readonly count: number;
  } | null;
  readonly limits: readonly string[];
  readonly regionsNotPriced: readonly string[];
}

export interface MoveService {
  readonly service: string;
  readonly region: string;
  readonly listToday: Money;
  readonly listTarget: Money;
  readonly compared: number;
  readonly notCompared: number;
  readonly realToday: Money;
  readonly estimatedTarget: Money;
  readonly estimateNotes: readonly string[];
  readonly estimateGap: string | null;
}

export interface Blocker {
  readonly kind: string;
  readonly region: string;
  readonly name: string;
  /** Empty for disks and buckets. */
  readonly detail: string;
  readonly resources: readonly string[];
  readonly resourcesCount: number;
  readonly alternative: string | null;
  readonly notes: readonly string[];
}

export interface Move {
  readonly targetRegion: string;
  readonly account: "same" | "other";
  readonly sourceRegions: readonly string[];
  readonly regionsLeftOut: ReadonlyArray<{ readonly region: string; readonly reason: string }>;
  readonly pricesAsOf: string;
  readonly listToday: Money;
  readonly listTarget: Money;
  /** A code. Null when there is an estimate, or when the reason is not given. */
  readonly estimateUnavailable: string | null;
  readonly estimate: {
    readonly today: Money;
    readonly target: Money;
    readonly notEstimated: number;
    readonly notes: readonly string[];
  } | null;
  readonly services: readonly MoveService[];
  readonly bill: {
    readonly total: Money;
    readonly afterDiscounts: boolean;
    readonly staying: Money;
    readonly notAnalysed: Money;
    readonly rows: readonly BillRow[];
    readonly count: number;
  } | null;
  readonly notPriced: ReadonlyArray<{ readonly service: string; readonly reason: string; readonly count: number }>;
  readonly itemNotes: ReadonlyArray<{ readonly service: string; readonly note: string; readonly count: number }>;
  readonly blockers: readonly Blocker[];
  readonly blockersCount: number;
  readonly data: ReadonlyArray<{
    readonly region: string;
    readonly disksGb: string;
    readonly databasesGb: string;
    readonly bucketsGb: string;
    /** Null for a file or a result from before they were read. */
    readonly fileSystemsGb: string | null;
    readonly totalGb: string;
    readonly unknownSizes: number;
    readonly transferCost: Money;
    readonly transferStatus: string;
  }>;
  /** Paid once, like bothSides.cost. */
  readonly transferTotal: Money;
  readonly bothSides: { readonly days: number; readonly cost: Money; readonly notPriced: number };
  readonly commitments: ReadonlyArray<{
    readonly kind: string;
    readonly region: string | null;
    readonly description: string;
    readonly product: string | null;
    readonly count: number | null;
    /** USD an hour, with all its digits. */
    readonly hourly: string | null;
    readonly payment: string;
    readonly endsAt: string | null;
    readonly tiedTo: readonly string[];
  }>;
  readonly commitmentsCount: number;
  readonly bucketsWithoutRegion: number;
  readonly bucketsNotMeasured: number;
  readonly billWarnings: readonly string[];
  readonly notIncluded: readonly string[];
}

export interface AwsAdvice {
  readonly savings: Savings | null;
  /** Why there are no savings. Null when there are. */
  readonly savingsUnavailable: string | null;
  readonly move: Move | null;
  /** Null as well when no move was asked for. */
  readonly moveUnavailable: string | null;
}

const code = (value: unknown): string => text(value, SHORT_TEXT);
const cost = (value: unknown): Money => orNull(value, money);

function texts(value: unknown, max = MAX_CODES): string[] {
  check(Array.isArray(value) && value.length <= max);
  return value.map((one) => text(one));
}

function date(value: unknown): string {
  check(typeof value === "string" && DATE.test(value) && isUtcTimestamp(`${value}T00:00:00Z`));
  return value;
}

/** The number of all rows, of which `shown` are in the list. */
function countOf(value: unknown, shown: readonly unknown[]): number {
  const all = count(value);
  check(all >= shown.length);
  return all;
}

function suggestions(value: unknown): Suggestion[] {
  return list(value, MAX_ROWS, (one) => {
    const resource = record(one.resource);
    return {
      kind: code(one.kind),
      resource: {
        kind: code(resource.kind),
        region: orNull(resource.region, code),
        id: orNull(resource.id, text),
        name: orNull(resource.name, text),
      },
      current: text(one.current),
      proposed: text(one.proposed),
      today: cost(one.today),
      after: cost(one.after),
      saving: cost(one.saving),
      confidence: code(one.confidence),
      notes: texts(one.notes),
      upfront: cost(one.upfront),
      cpuP95: percent(one.cpu_p95),
      cpuMaximum: percent(one.cpu_maximum),
      memoryMaximum: percent(one.memory_maximum),
    };
  });
}

function billRows(value: unknown, withReason: boolean): BillRow[] {
  return list(value, MAX_ROWS, (row) => ({
    region: code(row.region),
    service: text(row.service),
    reason: withReason ? code(row.reason) : null,
    amount: cost(row.amount),
  }));
}

function parseSavings(value: unknown): Savings {
  const savings = record(value);
  const main = suggestions(savings.suggestions);
  const options = suggestions(savings.options);
  return {
    basis: oneOf(savings.basis, ["bill", "list"]),
    pricesAsOf: date(savings.prices_as_of),
    today: cost(savings.today),
    after: cost(savings.after),
    saving: cost(savings.saving),
    suggestions: main,
    suggestionsCount: countOf(savings.suggestions_count, main),
    options,
    optionsCount: countOf(savings.options_count, options),
    noPlan: orNull(savings.no_plan, code),
    skipped: list(savings.skipped, MAX_ROWS, (one) => ({
      resourceKind: code(one.resource_kind),
      reason: code(one.reason),
      count: count(one.count),
    })),
    unmatched: orNull(savings.unmatched, (one) => {
      const unmatched = record(one);
      const rows = billRows(unmatched.rows, true);
      return {
        total: cost(unmatched.total),
        byReason: list(unmatched.by_reason, MAX_CODES, (row) => ({ reason: code(row.reason), amount: cost(row.amount) })),
        rows,
        count: countOf(unmatched.count, rows),
      };
    }),
    limits: texts(savings.limits),
    regionsNotPriced: texts(savings.regions_not_priced),
  };
}

function parseMove(value: unknown): Move {
  const move = record(value);
  const bothSides = record(move.both_sides);
  const blockers = list(move.blockers, MAX_ROWS, (one) => {
    const resources = texts(one.resources);
    check(typeof one.detail === "string");
    return {
      kind: code(one.kind),
      region: code(one.region),
      name: text(one.name),
      detail: one.detail === "" ? "" : text(one.detail),
      resources,
      resourcesCount: countOf(one.resources_count, resources),
      alternative: orNull(one.alternative, text),
      notes: texts(one.notes),
    };
  });
  const commitments = list(move.commitments, MAX_ROWS, (one) => {
    const hourly = one.hourly_commitment;
    check(hourly === null || (typeof hourly === "string" && HOURLY.test(hourly)));
    check(one.ends_at === null || isUtcTimestamp(one.ends_at));
    return {
      kind: code(one.kind),
      region: orNull(one.region, code),
      description: text(one.description),
      product: orNull(one.product, text),
      count: orNull(one.count, count),
      hourly,
      payment: text(one.payment),
      endsAt: one.ends_at,
      tiedTo: texts(one.tied_to),
    };
  });
  return {
    targetRegion: code(move.target_region),
    account: oneOf(move.account, ["same", "other"]),
    sourceRegions: texts(move.source_regions, MAX_ROWS),
    regionsLeftOut: list(move.regions_left_out, MAX_ROWS, (one) => ({ region: code(one.region), reason: code(one.reason) })),
    pricesAsOf: date(move.prices_as_of),
    listToday: cost(move.list_today),
    listTarget: cost(move.list_target),
    // A result from before the reason existed does not send it.
    estimateUnavailable: orNull(move.estimate_unavailable ?? null, code),
    estimate: orNull(move.estimate, (one) => {
      const estimate = record(one);
      return {
        today: cost(estimate.today),
        target: cost(estimate.target),
        notEstimated: count(estimate.not_estimated),
        notes: texts(estimate.notes),
      };
    }),
    services: list(move.services, MAX_ROWS, (one) => ({
      service: code(one.service),
      region: code(one.region),
      listToday: cost(one.list_today),
      listTarget: cost(one.list_target),
      compared: count(one.compared),
      notCompared: count(one.not_compared),
      realToday: cost(one.real_today),
      estimatedTarget: cost(one.estimated_target),
      estimateNotes: texts(one.estimate_notes),
      estimateGap: orNull(one.estimate_gap, code),
    })),
    bill: orNull(move.bill, (one) => {
      const bill = record(one);
      const rows = billRows(bill.not_analysed_rows, false);
      check(typeof bill.after_discounts === "boolean");
      return {
        total: cost(bill.total),
        afterDiscounts: bill.after_discounts,
        staying: cost(bill.staying),
        notAnalysed: cost(bill.not_analysed),
        rows,
        count: countOf(bill.not_analysed_count, rows),
      };
    }),
    notPriced: list(move.not_priced, MAX_ROWS, (one) => ({
      service: code(one.service),
      reason: code(one.reason),
      count: count(one.count),
    })),
    itemNotes: list(move.item_notes, MAX_ROWS, (one) => ({
      service: code(one.service),
      note: code(one.note),
      count: count(one.count),
    })),
    blockers,
    blockersCount: countOf(move.blockers_count, blockers),
    data: list(move.data, MAX_ROWS, (one) => ({
      region: code(one.region),
      disksGb: money(one.disks_gb),
      databasesGb: money(one.databases_gb),
      bucketsGb: money(one.buckets_gb),
      fileSystemsGb: orNull(one.file_systems_gb ?? null, money),
      totalGb: money(one.total_gb),
      unknownSizes: count(one.unknown_sizes),
      transferCost: cost(one.transfer_cost),
      transferStatus: code(one.transfer_status),
    })),
    transferTotal: cost(move.transfer_total),
    bothSides: { days: count(bothSides.days), cost: cost(bothSides.cost), notPriced: count(bothSides.not_priced) },
    commitments,
    commitmentsCount: countOf(move.commitments_count, commitments),
    bucketsWithoutRegion: count(move.buckets_without_region),
    bucketsNotMeasured: count(move.buckets_not_measured),
    billWarnings: texts(move.bill_warnings),
    notIncluded: texts(move.not_included),
  };
}

const FIELDS = ["savings", "savings_unavailable", "move", "move_unavailable"] as const;

/** The last four fields of `aws`. Throws BadValue. */
export function parseAdvice(aws: Record<string, unknown>): AwsAdvice {
  // The service before savings existed does not send them at all. The new one says older_result.
  if (FIELDS.every((name) => aws[name] === undefined)) {
    return { savings: null, savingsUnavailable: "older_result", move: null, moveUnavailable: null };
  }
  const advice = {
    savings: orNull(aws.savings, parseSavings),
    savingsUnavailable: orNull(aws.savings_unavailable, code),
    move: orNull(aws.move, parseMove),
    moveUnavailable: orNull(aws.move_unavailable, code),
  };
  check((advice.savings === null) !== (advice.savingsUnavailable === null));
  check(advice.move === null || advice.moveUnavailable === null);
  return advice;
}
