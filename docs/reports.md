# Reports (T1-4)

A completed assessment has two customer reports: a PDF and a CSV, each with the readiness
findings, the sizing of every server and the TCO comparison. The code is
`backend/src/migrateiq/core/report.py` (pure), the worker step in `services/processing.py`, and
the download in `services/reports.py` behind `handlers/report_url.py`.

## Endpoint

`GET /assessments/{assessment_id}/report/{report_format}`, `report_format` exactly `pdf` or `csv`.
Cognito ID-token authorizer like every other route; the tenant comes only from the token.

| Status | When | Body |
|--------|------|------|
| 200 | Report exists | `{"assessment_id", "format", "url", "expires_in": 300}` |
| 400 | Bad `assessment_id` or format | generic `validation_error` |
| 403 | No tenant claim | generic `forbidden` |
| 404 | Unknown assessment, another tenant's, or one past its TTL (`expires_at` at or before now); all indistinguishable, no S3 call | generic `not_found` |
| 409 | The assessment is not `COMPLETED` (still waiting, or `REJECTED`, `INVALID`, `FAILED`, `EXPIRED`), or it is completed but has no key for that report (logged as `report_not_available`). An AWS account assessment without the report is a 404 instead (`docs/aws-assessment-api.md`) | generic `conflict` |
| 410 | `COMPLETED` and `completed_at` plus `RETENTION_DAYS` has passed (decided from the item, no S3 call); or, inside retention, the report object is missing | `result_expired` |
| 503 | The result is not customer presentable (rule 13); no S3 call is made | `service_unavailable` |
| 500 | A `COMPLETED` item without a readable `completed_at` (no S3 call), a report key outside this assessment's prefix (logged as `tenant_isolation_violation`), unexpected object metadata, any other S3 error | generic `internal_error` |

Every error carries only a fixed code, a fixed message and the correlation ID.

The URL is a pre-signed S3 `GetObject` (rule 9): one object key, `X-Amz-Expires=300`, and signed
response overrides that fix `Content-Type` (`application/pdf` or `text/csv; charset=utf-8`),
`Content-Disposition: attachment; filename="migrateiq-assessment-<id>.<format>"` and
`Cache-Control: no-store`. The file name is built from the validated UUID, never from customer
text. The URL carries the function's temporary session token, so it is never logged. A client
fetches the JSON with its ID token and then navigates to the URL; the browser downloads the file
straight from S3 over TLS (the bucket denies non-TLS and TLS below 1.2).

## Decisions

**Generate in the worker, not on download.** The worker builds both reports right after the TCO,
in the same attempt that writes the result, and stores them next to it as
`results/<tenant>/<assessment_id>/<attempt>.{json,pdf,csv}`. The conditional transition to
`COMPLETED` records `report_pdf_key` and `report_csv_key` together with `result_key`, so the
attempt that wins owns all three objects, and a losing attempt leaves orphans exactly like the
result object (same prefix, same lifecycle).

- Security: the API-facing function only reads one item and signs a GET. It has no
  `s3:PutObject`, no `kms:GenerateDataKey` on the data key and never parses the stored result.
  Rendering untrusted strings happens in the worker, away from the request path.
- Reliability: generation runs under the worker's 240 second budget and the queue's retries and
  dead-letter handling. A crash leaves the item `QUEUED` and redelivery repeats it. A download
  has no rendering to time out under the API's 29 second limit.
- Cost and performance: rendered once per assessment, not on every download. A 5,000-server PDF
  is about 2.2 MB (the CSV about 1 MB). Building both takes about 0.5 seconds for typical
  names and about 4 seconds for the worst case (5,000 rows of 256-character names and operating
  systems) on a developer machine; tests bound the worst cases. In the PDF, server names wrap to
  two lines and operating systems to three, and what is left is cut with "..."; the CSV has up to
  256 characters of each. Wrapping measures each character a fixed number of times.

The cost: assessments completed before this change have no report keys. None exist in a
deployment (nothing can complete there until the AWS Price List snapshot is in place), so a
presentable `COMPLETED` item without a report key answers 409 `conflict` with a
`report_not_available` warning in the log, and the report is not built on demand.

**Bad report data fails fast.** A `ReportDataError` while building the reports is deterministic
for that result, so a retry would fail the same way. The worker logs `report_build_failed` with
a fixed reason slug (no names or figures), marks the assessment `FAILED` (`failed_reason`
`report_data`) on the first delivery and writes nothing. This is for server list assessments
only: an AWS account assessment completes without its reports, and the reason is the type of the
error (`docs/aws-assessment-api.md`, "Reports"). The worker's deadline is checked
between building the PDF and the CSV.

**Savings Plan figures.** When any priced server has no Savings Plan rate the CSV and PDF show
"Not available" for every Savings Plan row and column and give the reason (AWS publishes Savings
Plan rates outside the Price List API; they are not included), alongside the count of servers
without a rate. Stored results from earlier runs are treated the same way when that count is
above zero.

**Totals add up.** The TCO totals are the sum of the per-server On-Demand lines as stored and
shown (each rounded half up to cents), so the sizing table's column adds up to the total to the
cent. The result's `tco` also carries `servers_licence_not_priced` (Red Hat, SUSE or SQL Server
licence premium not in the figure) and `servers_os_unrecognised` (priced as Linux); those servers
have `low` confidence and make `low_confidence` true. Both counts are rows of the summary table
(blank for results stored before they existed), the readiness findings count each note, and
the disclaimer names Red Hat, SUSE, SQL Server and Oracle Database licences.
Sizing rules: `docs/sizing-rules.md`.

**Pilot estimate defaults (owner approved 2026-12-21).** The result document carries the blocks
below; both reports show them, and so does the results page. `core/estimate.py` builds them from
the sizing report (pure), and a result stored before they existed has none of the keys, so those
sections are simply left out of the reports and the page.

- *Powered-off and suspended servers* (`power_state` `off` or `suspended`, read from the RVTools
  `Powerstate` column; CSV and unknown count as on) are in none of the totals or counts of the
  estimate. Each stored server has `power_state` and `included`; the reports and the page list
  the excluded ones in their own table (name, power state, vCPU, memory, storage, and what the
  server would cost per month, On-Demand, if migrated). `tco` carries `servers_excluded`,
  `servers_excluded_unpriced` and `excluded_would_add_monthly` (the "would add" total, a sum of
  rounded lines). The sizing table, the readiness findings and the "could not be sized" list
  cover servers in the total only, and an excluded server never makes a total incomplete.
- *Per-service summary* (`service_summary`): monthly On-Demand cost for Amazon EC2 (compute) and
  Amazon EBS (gp3 storage) with the number of servers each applies to. A server's line is
  compute plus storage rounded half up to cents (as before); its EBS part is the storage rounded
  to cents and its EC2 part is the line minus that, so the service totals are sums of
  already-rounded parts and add to `tco.aws_on_demand_monthly` to the cent. A test checks this
  on random estates against an oracle that reads only the stored per-server strings.
- *Storage in use* is shown beside the provisioned size (`storage_in_use_gb`, from RVTools "In
  Use MiB" where the export has it) as information only. Pricing is unchanged.
- *Licences not included* (`licences_not_included.by_kind`): servers in the total flagged as not
  priced for Red Hat, SUSE, SQL Server, Oracle Database or an unrecognised operating system
  (priced as Linux). A server can appear under more than one kind.
- *Region* (`pricing_region`: `code`, `name`): the AWS Region whose prices were used, for example
  "Asia Pacific (Mumbai), ap-south-1". Both reports show it as the first row above the totals
  ("AWS Region of the prices").
- *Assumptions* (`assumptions`: `id`, `text`, `value`): power state, storage basis, licence model
  (BYOL), pricing basis (On-Demand, base rates, region, snapshot date), headroom, utilisation
  floor, RVTools utilisation not used, and the current cost taken as USD. Headroom and floor are
  read from `SizingOptions` and the snapshot date from the price snapshot, never copied.
- The CSV is the export: the new sections are rows in the same file, with the same cell
  neutralisation. There is no XLSX export.

**Figures.** Amounts are validated as `Decimal`: finite, magnitude below 10^15, no finer than
10^-20, at most 40 characters of plain digits (an `E` exponent is allowed because
`Decimal.normalize()` writes 10 as `1E+1`). Capacities (vCPU, GiB) are rounded half-up to two
decimals, because the worker stores them unrounded (for example `1.19999988` vCPU, or
`3.80859375` GiB from 3,900 MiB). Money and percentages keep the precision the TCO gave them.
Money is never accepted as a float.

**No dependency.** The PDF is written by a small PDF 1.4 writer in `core/report.py` with the
built-in Helvetica fonts (no embedded fonts, no images, no compression). That covers text tables
and pagination, which is all the report needs, and avoids a compiled or large dependency
(rule 12). Limit: only characters in Windows-1252 can be shown; anything else is printed as `?`.
Non-Latin server names therefore appear as question marks in the PDF; the CSV keeps them
(UTF-8 with a byte order mark).

**Escaping (rule 6).** Every CSV cell, headers and labels included, goes through
`neutralise_cell`: a cell whose first character is `= + - @`, tab or carriage return, or whose
first character after any whitespace or invisible characters (spaces, no-break and em spaces,
newlines, vertical tab, zero-width space, byte order mark) is one of those, gets a leading single
quote. Leading combining marks are skipped the same way. The full-width forms `＝ ＋ － ＠`, the
minus sign U+2212 and the small plus and hyphen-minus U+FE62 and U+FE63 count as triggers too.
Numbers are not exempt, so a negative saving reads `'-120.00 USD`. The parser already rejects
formula-like cells on the way in; this is the second layer. Other control characters and the
bidirectional controls (U+200E, U+200F, U+202A to U+202E, U+2066 to U+2069) become `?`, in the
CSV and in the PDF.

**PDF strings cannot inject operators.** All text reaches a content stream only through
`_pdf_literal`, which writes printable ASCII only: `(`, `)` and `\` are escaped with a backslash
and every other byte outside 0x20 to 0x7E, including line breaks, is an octal escape. Text is
first mapped to Windows-1252, with control, format, private-use and unassigned characters and
anything unmappable replaced by `?`. Each text run is one line of the form
`BT /F1 <size> Tf <x> <y> Td (<text>) Tj ET`; the tests parse every content stream with an
independent tokenizer and fail on any other shape. Each stream's `/Length` excludes the end of
line before `endstream`.

**Refusal (rule 13), three times.**
1. The worker builds reports only when `TcoResult.customer_presentable` is true and the source is
   `aws-price-list`.
2. `core.report` refuses (raises `ReportRefusedError`, produces nothing) unless the document's
   `tco.customer_presentable` is exactly `True` and `tco.pricing_source` exactly
   `aws-price-list`. This is checked before anything else is read.
3. The download refuses with 503 unless the item's stored flags are exactly the same, before any
   S3 call.

**Retention.** Reports live in the reports bucket under `results/`, next to the result, so
they share its lifecycle: the storage module expires `results/` objects after `RETENTION_DAYS`
plus a 7-day margin (37 days by default, pending CloudThat confirmation) and their noncurrent
versions a day later. `report_url` checks, in order and before any S3 call: an item past
`expires_at` is a 404 like an unknown one; a non-`COMPLETED` item is a 409; a `COMPLETED` item past
`completed_at` plus `RETENTION_DAYS` is a 410. Only then come the presentable check (503) and the
report key. Age decides rather than S3 because, once the lifecycle has removed the delete marker,
`HeadObject` answers `AccessDenied` (no `s3:ListBucket`), which must stay a 500. The helpers are
shared with `assessment_get` (`past_ttl`, `past_retention` in `services/models.py`).

**Separators.** A spreadsheet can also open the file with `;` or a tab between the columns. It then ignores our quotes, and the part of a cell after
a `;`, a tab or a line break becomes a cell of its own. So a formula sign there gets a `'` in front too: `a;=1+1` becomes `a;'=1+1`. A name without
such a sign right after a separator stays as it is. Other separators, such as a space or `|`, must be chosen by hand and are not covered.

**Where the figures come from.** A user can change a file before the upload and forward the report. So every report of an uploaded file says beside the
main figure that MigrateIQ did not check the file, and calls no cost of it real. Only when MigrateIQ read the account through a connection (the
assessment has a `connection_id`, which no request can set) it says that instead.

## Azure to AWS assessments

`core/azure_report.py` builds the PDF and the CSV from the stored document of `docs/azure-assessment-api.md`, with the writer and
the escaping described above. `core/azure_words.py` has the sentence for each code. The layout is in
`core/estate_report.py`, for estates of other clouds too. A code from a newer document gets a general
sentence, never an error.

- **Refusal (rule 13):** nothing is built unless `kind` is `azure_estate`, `customer_presentable` is exactly `True`, `pricing_source` is
  `azure-cost-management` and, when `move` is not null, `advice_pricing_source` is `aws-price-list`.
- **Estimate:** a file without any cost can have Azure's list prices instead (`azure_prices_as_of`, and then `azure_pricing_source` must be
  `azure-retail-prices`). One without the other, or totals with neither a `month` nor the date, are refused. Both files say first that this is an estimate and not what the customer pays, and call the amounts list prices.
- **Order of the PDF:** the note that this is a preview, today's cost for each currency, the comparison with its limits, what is not compared
  and why, what is not analysed, the items, what was read from Azure, the data to move, what is not priced, and the cost by service.
- **Amounts:** null reads "Not known" or "Not priced", never zero. Currencies are never added up. A saving below zero reads
  "AWS costs USD ... more". Size 0 of something that was not read is "Not known".
- **Long lists:** the PDF shows 50 rows of items, reasons and subscriptions, and says how many it leaves out. Subscriptions with an
  unread part or a warning come first. The CSV has every row of the document, one line for each, with the section in the first column.
- **Size:** 5,000 items and 100 subscriptions take less than a second and about 6 MiB of memory on a developer machine.

## IAM

| Function | Needs |
|----------|-------|
| `assessment_worker` | Nothing new: `s3:PutObject` on `results/*` and `kms:GenerateDataKey` through S3 were already granted for the result. |
| `assessment_get` | Narrowed: `kms:GenerateDataKey` on the table key was removed, because the function only calls `GetItem`. |
| `report_url` (new) | `dynamodb:GetItem` (LeadingKeys `TENANT#*`), `kms:Decrypt` and `kms:DescribeKey` on the table key through DynamoDB (no `GenerateDataKey`: it only reads), `s3:GetObject` on `results/*` of the reports bucket (the signer's authority for the pre-signed GET, and what `HeadObject` checks), `kms:Decrypt` on the data key through S3 (the download decrypts as the signer), its own log group, X-Ray writes. |

The permissions boundary already allows `s3:GetObject` on `migrateiq-*` objects and the data key
through S3. The apply role creates functions, roles, log groups and API Gateway resources by the
`migrateiq-dev-*` name pattern, so the new function, role, log group, the two API resources, the
method, integration and the CORS preflight need no bootstrap change.

## Known limits

- Non-Windows-1252 characters show as `?` in the PDF.
- The PDF has no embedded fonts, so it is not PDF/A.
- Orphaned report objects from losing attempts expire with the `results/` lifecycle (retention
  plus margin), not sooner.
- No per-tenant rate limit on download links (plan section 7).

## Google Cloud to AWS assessments

`core/gcp_report.py` builds the PDF and the CSV from the stored document of `docs/gcp-assessment-api.md`, with the layout that Azure uses
(`core/estate_report.py`). `core/gcp_words.py` has the sentence for each code; `tests/test_gcp_report.py` fails if a code of the mapping or of
the file has none.

- **Refusal (rule 13):** nothing is built unless `kind` is `gcp_estate`, `customer_presentable` is exactly `True`, `pricing_source` is
  `gcp-billing-export` and, when `move` is not null, `advice_pricing_source` is `aws-price-list`. Totals without a `month` are refused, and so
  is every estimate at list prices, because there is no source for one yet.
- **Today's cost:** the total in the customer's currency is without tax and without one-time credits. Both are shown below it with their
  amounts. The comparison is in USD.
- **Beside the saving:** the running commitments with their end dates, because the customer pays them also after a move.
- **Preview:** the first part says that the figures have not been checked against a real bill.
- **Only in the bill:** services that the file only counts, such as Cloud Run. They are not compared.
- **Data to move:** the size, and that Google waives its charge for sending the data out only on request, for a customer who leaves.
