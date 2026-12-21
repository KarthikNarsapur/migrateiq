# Sizing and TCO rules

These rules are implemented in `backend/src/migrateiq/core/sizing.py` and
`backend/src/migrateiq/core/tco.py`. The tests in `backend/tests/test_sizing.py` and
`backend/tests/test_tco.py` check every row of the tables below.

## Pricing source

Sizing and TCO read prices through the `PricingProvider` interface. Two sources exist:

| Source | Used for | Customer facing |
|--------|----------|-----------------|
| `fixture` | Unit tests and development. Synthetic numbers, not AWS prices. | Never |
| `aws-price-list` | The real AWS Price List provider (not yet written). | Yes |

`TcoResult.customer_presentable` is true only for `aws-price-list`. Any other source, including
an unknown one, is not presentable (CLAUDE.md rule 13).

## Required capacity

For each of vCPU and memory:

    required = min(allocated, allocated x max(utilisation, floor) x headroom)

| Setting | Default | Meaning |
|---------|---------|---------|
| headroom | 1.25 | Safety margin over the measured figure. Allowed 1.0 to 3.0. |
| utilisation floor | 10% | Utilisation below this is treated as this. |

- Utilisation is read as a peak or 95th percentile figure, not an average.
- A server is never sized above what is allocated to it.
- Where utilisation is missing, the requirement is the allocated capacity. The server is flagged
  `sized_on_allocated_capacity`, its confidence is `low`, and the notes say which measurement is
  missing. A server with only one measurement missing is flagged too, and uses allocated capacity
  for that dimension only.
- RVTools `vInfo` has no utilisation columns. The parser reads CPU and memory utilisation from
  the `vCPU` and `vMemory` tabs (`docs/assessment-flow.md`, Inventory formats), but those are
  **one point-in-time sample**, not a peak or 95th percentile, and are marked
  `utilisation_source = rvtools_snapshot`. **Snapshot guard:** until these rules weigh snapshot
  figures explicitly, such a server is sized on allocated capacity exactly as if it had no
  utilisation (same flag, notes and `low` confidence); the figures stay on the server for
  display only (`_without_snapshot_utilisation` in `sizing.py`). Use the CSV template to supply
  peak utilisation that drives right-sizing.

## Family

The ratio is required memory in GB divided by required vCPU.

| Ratio | Family |
|-------|--------|
| 3.0 or less | Compute optimised |
| above 3.0, up to 6.0 | General purpose |
| above 6.0, up to 12.0 | Memory optimised |
| above 12.0 | High memory |

Burstable instances are tried first for development and test servers whose known CPU utilisation
is 20% or less. Servers with unknown CPU utilisation are never sized as burstable.

Within a family the cheapest instance that covers both requirements is chosen. Ties go to the
lowest instance name. If the family has nothing large enough, the next family in the order
compute, general purpose, memory, high memory is tried, and the result notes `family_fallback`.
If no instance is large enough the server is `no_fit` and the notes say
`exceeds_largest_instance`.

## Architecture and operating system

- x86 only by default. With `prefer_graviton` set, Arm instances are allowed for recognised Linux
  only. Windows and unrecognised operating systems stay on x86.
- Windows is priced licence included.
- Red Hat and SUSE licence premiums and SQL Server licences are not priced. The result carries
  `os_licence_not_priced` or `sql_licence_not_priced`.
- An unrecognised operating system is priced as Linux and carries `os_unrecognised`.
- A server whose fitting instances have no price for its operating system is `unpriced`.

## Storage

Storage is the provisioned size at the gp3 rate per GB-month. Disk utilisation is not collected.

## Hours

A month is 730 hours.

## TCO

- Current cost is entered by the customer in USD. It must be a plain decimal string, an integer or
  a `Decimal`. Floats, negative values, values above 100,000,000 and anything non-numeric are
  rejected.
- AWS On-Demand = compute at the On-Demand rate + storage.
- AWS one-year Savings Plan = compute at the one-year compute Savings Plan rate + storage. The
  Savings Plan does not discount storage. AWS does not publish Savings Plan rates in the Price
  List API, so the snapshot has none. If ANY priced server has no rate, the TCO carries no Savings
  Plan figure at all (the fields are null and `savings_plan_available` is false, with the reason
  in `savings_plan_unavailable_reason`); an on-demand number is never shown as a Savings Plan one.
  `servers_without_sp_rate` still counts the servers without a rate. Results stored before this
  change are suppressed on read when that count is above zero.
- Totals are summed unrounded, then rounded half up to cents once.
- Savings = current - AWS, from the rounded figures. A negative value means AWS costs more.
  Percentages and annual figures are derived from the rounded figures and are `None` when the
  current cost is zero.
- Servers that could not be sized or priced are left out of the totals and counted. Then
  `is_complete` is false.
- `servers_sized_on_allocated` and `low_confidence_share_pct` show how much of the AWS figure
  rests on servers sized from allocated capacity.

## Input limits (inventory parsing)

| Limit | Value |
|-------|-------|
| CSV file size | 5 MiB |
| xlsx file size | 10 MiB |
| Data rows | 5,000 |
| Rows scanned, including blank | 10,000 |
| CSV columns | 32 |
| xlsx columns | 160 |
| Cell length | 256 characters |
| Cells visited (deterministic work bound) | 1,000,000 |
| xlsx archive members | 100 |
| xlsx uncompressed size | 64 MiB |
| xlsx compression ratio per member | 100:1 |
| Errors reported per file | 200 |

The limits are constants at the top of `core/inventory.py` and `core/_xlsx_safety.py`.

xlsx notes:

- Any formula, in any column of any worksheet, rejects the whole file before a cell is read. The
  check looks for the `<f>` element (with or without a namespace prefix) in the worksheet XML.
  The header cells and the leading `= + - @` rule are further layers behind it.
- Only the columns from the first to the last one the parser uses are read, as plain values. A
  row whose data is all outside that span is treated as blank and skipped.
- The work bound counts the full header width of every row, not just the columns read, because
  openpyxl parses every cell's XML anyway.
