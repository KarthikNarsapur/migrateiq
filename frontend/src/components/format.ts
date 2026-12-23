const PLAIN_DECIMAL = /^(-?)([0-9]+)(\.[0-9]+)?$/;

/**
 * "32701.40" as "32,701.40". Works on the digits themselves and never converts to a number, so no
 * cent can change. Anything that is not a plain decimal is returned exactly as received.
 */
export function grouped(value: string | number): string {
  const text = String(value);
  const match = PLAIN_DECIMAL.exec(text);
  if (match === null) return text;
  const [, sign = "", whole = "", fraction = ""] = match;
  return `${sign}${whole.replace(/\B(?=(?:[0-9]{3})+$)/g, ",")}${fraction}`;
}

/** The cents of an amount with two decimals, as the API sends it. */
const cents = (amount: string): bigint => BigInt(amount.replace(".", ""));

export const isAboveZero = (amount: string): boolean => cents(amount) > 0n;

/** Whether `part` is at least half of the sum of `all`, exact to the cent. Refunds do not count: they would hide a cost. */
export function isHalfOrMore(part: readonly string[], all: readonly string[]): boolean {
  const sum = (amounts: readonly string[]): bigint =>
    amounts.map(cents).reduce((total, one) => (one > 0n ? total + one : total), 0n);
  return sum(part) * 2n >= sum(all);
}

/** `to` compared with `from`, exact to the cent: "USD 19.00 more than today". */
export function comparedWithToday(from: string, to: string): string {
  const difference = cents(to) - cents(from);
  if (difference === 0n) return "The same as today";
  const size = String(difference < 0n ? -difference : difference).padStart(3, "0");
  return `USD ${grouped(`${size.slice(0, -2)}.${size.slice(-2)}`)} ${difference > 0n ? "more" : "less"} than today`;
}

/** `part` as a share of `whole`: "19.7%". Null when there is no share to show. */
export function shareOf(part: string, whole: string): string | null {
  const share = (Number(part) / Number(whole)) * 100;
  if (!(Number(whole) > 0) || !(share >= 0)) return null;
  return share > 0 && share < 0.1 ? "less than 0.1%" : `${share.toFixed(1)}%`;
}
