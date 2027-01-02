# Sizing and TCO rules

These rules are implemented in `backend/src/migrateiq/core/sizing.py` and
`backend/src/migrateiq/core/tco.py`. The tests in `backend/tests/test_sizing.py` and
`backend/tests/test_tco.py` check every row of the tables below.

## Pricing source

Sizing and TCO read prices through the `PricingProvider` interface. Two sources exist:

| Source | Used for | Customer facing |
|--------|----------|-----------------|
| `fixture` | Unit tests and development. Synthetic numbers, not AWS prices. | Never |
| `aws-price-list` | Real AWS Price List rates, read from the committed snapshot of the Region the user chose, `core/price_snapshots/<region>.json`. | Yes |

`TcoResult.customer_presentable` is true only for `aws-price-list`. Any other source, including
an unknown one, is not presentable (CLAUDE.md rule 13).

### One snapshot per Region

The user chooses the AWS Region when starting an assessment, and everything in it is sized and
priced from that Region's snapshot alone. There is one for each of the 35 commercial AWS Regions
(names in `core/regions.py`); GovCloud, China, Local Zones and Wavelength Zones are not covered.
`scripts/build_price_snapshot.py` builds them all from AWS's public price list, without
credentials. What it keeps, per Region:

- On-Demand, shared tenancy, Linux and Windows (licence included), no pre-installed software, and
  the single-AZ gp3 price per GB-month (not the multi-AZ one, which costs twice as much).
- Families `t`, `c`, `m`, `r`, `x` and `u`. Everything it leaves out is listed in the snapshot's
  `coverage_gaps` with a reason: another family, a `*.metal-*` name, or a type that AWS marks as
  not current generation (`m1`, `m3`, `c3`, `r3`, `u-9tb1` and so on, sold only in older Regions,
  where some would be the cheapest).

Regions differ: from 213 instance types (Bahrain) to 1,078 (Oregon), and not every family is sold
everywhere. A server gets the cheapest type *of that Region*, so the same inventory can get other
instance types, not just other prices, in another Region, and a very large server can be `no_fit`
in a small one.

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
  utilisation (same `sized_on_allocated_capacity` flag and `low` confidence). Its note is
  `utilisation_snapshot_not_used` instead of the `*_utilisation_missing` notes, because the
  export did have figures. The figures stay on the server for display only
  (`_without_snapshot_utilisation` in `sizing.py`). Use the CSV template to supply
  peak utilisation that drives right-sizing.

## Instance choice

The cheapest current-generation instance that covers both the required vCPU and the required
memory is chosen, across the compute, general purpose, memory optimised and high memory families.
Ties go to the lowest instance name. AWS families are about 2, 4 and 8 GiB per vCPU, so a fixed
ratio-to-family table over-costs common shapes (a 4 vCPU / 12 GiB VM on an 8 vCPU compute type
instead of a 4 vCPU / 16 GiB general purpose one: about 70% more in ap-south-1). The family the
result lands in is reported as `category`; there is no `family_fallback` note any more.

- Previous-generation families are never recommended, even when priced: `c4`, `m4`, `r3`, `r4`,
  `t2`, `x1`, `x1e` (`PREVIOUS_GENERATION_FAMILIES` in `core/sizing.py`). AWS still marks most of
  these as current; the older ones it does not are left out of the snapshots.
- Flex types (`*-flex`, for example `m7i-flex`) cannot sustain full CPU all the time. By owner
  decision (2026-12-21) they are recommended only for development and test servers.
- If no instance is large enough the server is `no_fit` and the notes say
  `exceeds_largest_instance`. The largest depends on the Region: 16,384 GiB in Mumbai, 32,768 GiB
  in N. Virginia, 1,536 GiB in Mexico.
- The high memory types with a hyphen in their name (`u-3tb1`, `u-6tb1`) are read and used like the
  `u7i` ones. They are chosen only when nothing smaller covers the server.
- Known limit. Desktop Windows (10, 11) is priced at the Windows Server rate, although AWS does not offer
  desktop Windows licences at that rate.

### Burstable

Burstable instances are candidates only for development and test servers whose known CPU
utilisation is 20% or less, and only on a type whose published baseline covers the measured load:

    allocated vCPU x max(utilisation, floor) <= instance vCPU x baseline per vCPU

| Size | nano | micro | small | medium | large | xlarge | 2xlarge |
|------|------|-------|-------|--------|-------|--------|---------|
| Baseline per vCPU (`t3`, `t3a`, `t4g`) | 5% | 10% | 20% | 20% | 30% | 40% | 40% |

Above the baseline, unlimited mode bills surplus CPU credits that the On-Demand rate does not
include, so such a type would under-cost. Burstable families without a known baseline (for
example `t8i`) are not used. Servers with unknown CPU utilisation are never sized as burstable.
A burstable result carries `burstable_for_light_non_production`.

## Architecture and operating system

- x86 only by default. With `prefer_graviton` set, Arm instances are allowed for recognised Linux
  only. Windows and unrecognised operating systems stay on x86 (the snapshot also has no Windows
  price for any Graviton type).
- Windows is priced licence included (Windows Server).
- Red Hat and SUSE licence premiums and SQL Server licences are not priced: the snapshot holds
  only `Linux` and `Windows` prices. The result carries `os_licence_not_priced` or
  `sql_licence_not_priced`, its confidence is `low`, and the TCO counts it in
  `servers_licence_not_priced`. The figure is right for bring-your-own-licence and understates
  licence-included.
- RVTools reports only the guest OS, so a SQL Server or Oracle Database VM looks like plain
  Windows or Linux. The VM name is checked token by token (case-insensitive):
  - a token containing `sql` (`MSSQL`, `SQL01`, `SQLPROD01`, `PRODSQL01`, `WEBSQL`, `SQLSRV`)
    marks SQL Server, unless it names a free engine (`sqlite`, `mysql`, `postgresql`, `pgsql`,
    `nosql`, also inside a longer token such as `prodmysql01`);
  - a token starting `oracle` or `oradb` marks Oracle Database. Where it may just be the Oracle
    Linux OS (the guest OS is Oracle Linux, the token starts `oraclelinux`, or the next token is
    `linux`) another token must be a database marker: `rac`, `db`, `db` plus digits, `oradb...`,
    `database`, `dbs...`, or `ora` plus digits. So `PROD-ORACLE-RAC-01` on Oracle Linux and
    `oracle-linux-db-01` are flagged; `oraclelinux-web-01` and `oracle-linux-app-02` are not.

  A match adds `database_licence_not_priced`, `low` confidence and a count in
  `servers_licence_not_priced`. It never changes the price. Annotation and folder text would be
  a better signal but the parser does not carry them.
- An unrecognised operating system is priced as Linux, carries `os_unrecognised`, has `low`
  confidence and is counted in `servers_os_unrecognised`.
- A server whose fitting instances have no price for its operating system is `unpriced`.

## Power state

By owner decision (2026-12-21) a server whose `Powerstate` is powered off or suspended is not part
of the estimate. `Server.power_state` is `on`, `off`, `suspended` or `unknown` (RVTools
`Powerstate`: `poweredOn`, `poweredOff`, `suspended`, anything else or a missing column is
`unknown`; CSV is always `unknown`). Unknown counts as on.

An excluded server is still sized and priced (so the report can say what it would cost), but it
is left out of every total, count and per-service figure in the TCO. `servers_total` is the
whole inventory; `servers_priced`, `servers_unsized`, the confidence counts and `is_complete`
cover servers in the estimate only. The excluded count, the number that could not be priced, and
their would-be On-Demand total (sum of rounded lines) are `servers_excluded`,
`servers_excluded_unpriced` and `excluded_would_add_monthly`.

If no server is in the total (all off or suspended, or none could be priced) there is nothing to
compare: `comparison_available` is false with the reason "No running servers to compare", and
every saving, percentage and `cheaper_on_aws_*` field is null. The reports and the page say so
instead of showing a 100% saving against a 0.00 AWS figure.

## Per-service summary

`core/estimate.py` splits the monthly On-Demand figure into Amazon EC2 (compute) and Amazon EBS
(gp3 storage). Per server, EBS is the storage rounded to cents and EC2 is the server's rounded
line minus that. Sums of those parts equal the TCO On-Demand total exactly. Servers not in the
estimate and servers that could not be priced are in neither.

## Licences not included

Prices are bring-your-own-licence. Each sized server carries `licence_kinds` from the same facts
that set its notes: `rhel` and `suse` (guest OS text), `sql_server` (OS text, or a SQL name token),
`oracle_database` (name token rules above) and `unknown_os`. The reports count them for servers
in the total.

## Storage

Storage is the provisioned size, rounded up to whole GiB (EBS volumes are provisioned in whole
GiB), at the gp3 rate per GiB-month. Disk utilisation is not collected. The space in use
(`Server.storage_in_use_gb`, where the export has it) is carried through and shown beside the
provisioned size for information only; it never changes the price. The inventory carries only
the total of a VM's disks, so per-volume rounding and minimum volume sizes are not applied.

## Hours

A month is 730 hours.

## TCO

- Current cost is entered by the customer in USD (the app labels the field so, and the reports
  state the currency). It must be a plain decimal string, an integer or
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
- Each server's line (compute + storage) is rounded half up to cents, as the result and the
  reports show it, and the totals are the sum of those lines, so the per-server column adds up to
  the total to the cent.
- Savings = current - AWS, from the rounded figures. A negative value means AWS costs more.
  Percentages and annual figures are derived from the rounded figures and are `None` when the
  current cost is zero.
- Servers that could not be sized or priced are left out of the totals and counted. Then
  `is_complete` is false.
- `servers_sized_on_allocated` and `low_confidence_share_pct` show how much of the AWS figure
  rests on servers sized from allocated capacity.
- `low_confidence` is true when any server is sized on allocated capacity, or when any priced
  server has `low` confidence (a licence premium not priced, or an unrecognised operating system).
  An unsized server's licence note does not count, because it is not in the total.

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
| Tags in the styles, and different number formats in use | 600,000 and 5,000 |
| Tags in the workbook part, and in a list of parts | 200,000 and 2,000 |
| Tags in the shared strings (about 1.5 million strings) | 6,000,000 |
| Elements in one tab, and in one row or after the rows | 5,000,000 and 100,000 |
| One text, attribute or comment | 256 KiB |
| Errors reported per file | 200 |

The limits are constants at the top of `core/inventory.py`, `core/_xlsx_safety.py` and
`core/_xlsx_reader.py`. Only vInfo, vCPU and vMemory are opened. The other tabs, chart sheets,
themes, properties and defined names are never built.

xlsx notes:

- Any formula, in any column of any worksheet, rejects the whole file before a cell is read. The
  check looks for the `<f>` element (with or without a namespace prefix) in the worksheet XML.
  The header cells and the leading `= + - @` rule are further layers behind it.
- Only the columns from the first to the last one the parser uses are read, as plain values. A
  row whose data is all outside that span is treated as blank and skipped.
- The work bound counts the full header width of every row, not just the columns read, because
  openpyxl parses every cell's XML anyway.
