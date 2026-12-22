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
