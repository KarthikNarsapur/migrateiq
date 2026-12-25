/** Checks shared by the parsers of the API's answers. */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const UTC_SECONDS = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/;

/** An exact UTC timestamp of a date that exists (no 30 February). */
export function isUtcTimestamp(value: unknown): value is string {
  if (typeof value !== "string" || !UTC_SECONDS.test(value)) return false;
  const time = Date.parse(value);
  return !Number.isNaN(time) && new Date(time).toISOString() === value.replace("Z", ".000Z");
}

/** Generous: the backend limits texts to 64 and 256 before it normalises them, which can lengthen them. */
export const SHORT_TEXT = 256;
const LONG_TEXT = 1024;
/** More codes than any list of them has. */
export const MAX_CODES = 50;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
const MONEY = /^-?[0-9]{1,15}\.[0-9]{2}$/;

/** Thrown by the helpers below for a value that breaks the contract. */
export class BadValue extends Error {}

export function check(ok: boolean): asserts ok {
  if (!ok) throw new BadValue();
}

export function record(value: unknown): Record<string, unknown> {
  check(isRecord(value));
  return value;
}

export function list<T>(value: unknown, max: number, item: (value: Record<string, unknown>) => T): T[] {
  check(Array.isArray(value) && value.length <= max);
  return value.map((one) => item(record(one)));
}

export function text(value: unknown, max = LONG_TEXT): string {
  // Counted in code points, as the backend does.
  check(typeof value === "string" && value !== "" && [...value].length <= max);
  return value;
}

export function oneOf<T extends string>(value: unknown, allowed: readonly T[]): T {
  const found = allowed.find((one) => one === value);
  check(found !== undefined);
  return found;
}

export function money(value: unknown): string {
  check(typeof value === "string" && MONEY.test(value));
  return value;
}

export function count(value: unknown): number {
  check(typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
  return value;
}

export function percent(value: unknown): number | null {
  check(value === null || (typeof value === "number" && value >= 0 && value <= 100));
  return value;
}

export const orNull = <T>(value: unknown, parse: (value: unknown) => T): T | null => (value === null ? null : parse(value));

/** A word of the service. The page gives a neutral text for one that it does not know. */
export const code = (value: unknown): string => text(value, SHORT_TEXT);

export function texts(value: unknown, max = MAX_CODES): string[] {
  check(Array.isArray(value) && value.length <= max);
  return value.map((one) => text(one));
}

export function date(value: unknown): string {
  check(typeof value === "string" && DATE.test(value) && isUtcTimestamp(`${value}T00:00:00Z`));
  return value;
}

/** The number of all rows, of which `shown` are in the list. */
export function countOf(value: unknown, shown: readonly unknown[]): number {
  const all = count(value);
  check(all >= shown.length);
  return all;
}
