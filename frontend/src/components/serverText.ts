/**
 * The words for the codes in a result's server rows. They are the ones of the PDF and CSV reports
 * (NOTE_TEXT and STATUS_TEXT in backend/src/migrateiq/core/report.py); a test keeps them equal.
 */

export const NOTE_TEXT: Readonly<Record<string, string>> = {
  cpu_utilisation_missing: "CPU utilisation missing: sized on allocated vCPU",
  memory_utilisation_missing: "Memory utilisation missing: sized on allocated memory",
  utilisation_snapshot_not_used:
    "Utilisation in the RVTools export is a single sample, not a peak: sized on allocated capacity",
  os_unrecognised: "Operating system not recognised: priced as Linux",
  os_licence_not_priced: "Red Hat or SUSE licence premium not included",
  sql_licence_not_priced: "SQL Server licence not included",
  database_licence_not_priced:
    "SQL Server or Oracle Database licence not included (detected from the VM name)",
  burstable_for_light_non_production: "Burstable instance: lightly used, not production",
  exceeds_largest_instance: "Larger than the largest instance in the catalogue: not sized",
  no_price_for_os: "No price for this operating system: not priced",
};

export const STATUS_TEXT: Readonly<Record<string, string>> = { sized: "Sized", no_fit: "No fit", unpriced: "Not priced" };

/** The words for a code. One that is not known here is shown as it is, never dropped. */
export function wordsFor(code: string, words: Readonly<Record<string, string>>): string {
  return Object.hasOwn(words, code) ? (words[code] ?? code) : code;
}
