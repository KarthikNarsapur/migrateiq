# Assessment flow

How an inventory file becomes an assessment, what each Lambda does and needs, and what is still
open. The code is in `backend/src/migrateiq/handlers/`, `services/`, `core/` and `common/`.

## Endpoints

| Handler | Route | Purpose |
|---------|-------|---------|
| `upload_url` | `POST /assessments/upload-url` | Create an assessment and return a 5 minute pre-signed POST form. |
| `assessment_start` | `POST /assessments/{assessment_id}/start` | Validate, check the scan tag, queue the work and return 202 (see Asynchronous processing). |
| `assessment_worker` | SQS event source mapping | Read the scanned version, size it and store the result. |
| `assessment_get` | `GET /assessments/{assessment_id}` | Return the status and, when allowed, the result. |
| `assessment_list` | `GET /assessments` | Return the tenant's assessments of the last 7 days (see Listing recent assessments). |
| `report_url` | `GET /assessments/{assessment_id}/report/{pdf\|csv}` | Return a 5 minute pre-signed GET for the PDF or CSV report (see `docs/reports.md`). |
| `assessment_delete` | `DELETE /assessments/{assessment_id}` | Delete the assessment's item and the objects it names (see Deleting an assessment). |
| `connections` | `POST /connections`, `GET /connections`, `DELETE /connections/{connection_id}`, `POST /connections/{connection_id}/test`, `POST /connections/{connection_id}/assessments` | The records of connected AWS accounts, and the requests to test one or to read the account (see `docs/aws-connect-design.md`). |
| `account_reader` | Two SQS event source mappings | Test a connection, or read a connected account and store the inventory as if it was uploaded. |

All the API handlers take the tenant only from the Cognito **ID token** claim `custom:tenant_id` through
`common.auth`. Access tokens do not carry custom attributes, so the API Gateway authorizer must be
a Cognito user pool authorizer used with ID tokens, and the frontend must send the ID token.

## States

```
UPLOAD_PENDING --scan not clean, bad object metadata--> REJECTED   (generic message)
UPLOAD_PENDING --parse errors, result too large------> INVALID    (error codes only)
UPLOAD_PENDING --parsed, sized, costed----------------> COMPLETED
```

Every move is `TenantRepository.transition_status(expected=UPLOAD_PENDING, ...)`. A retry or a
concurrent call that loses the race gets `False` and answers from whatever is stored. There is no
PROCESSING state, so two overlapping calls may both do the work. Only one result counts.

Clients see `PENDING` for `UPLOAD_PENDING`.

An assessment of a connected AWS account starts one step earlier:

```
READING --inventory written--------------------------> UPLOAD_PENDING
READING --access refused, too large, not read--------> FAILED     (fixed code, `AccessProblem`)
READING --60 minutes, counted again from the start---> EXPIRED
```

While it is `READING`, start and get answer 202 `READING` without a call to S3 (start keeps a move that comes with
it), and deleting answers 409. Its
`UPLOAD_PENDING` lasts 24 hours from the moment the file was written (`read_at`), because nobody has to wait at the
page.

## Upload

`upload_url` validates `{file_name, size, content_type}` strictly (unknown fields are rejected),
signs the form first and then writes the item, so a signing failure leaves nothing behind.

- Key: `incoming/<tenant>/<assessment_id>/<uuid4>`. The file name never reaches the key.
- Conditions are exact: bucket, key, `Content-Type`, `x-amz-server-side-encryption=aws:kms`, the
  KMS key **ARN** (the bucket policy compares the ARN, not an alias), and
  `content-length-range [1, declared size]`. No `starts-with`.
- Limits are per type: CSV 5 MiB, xlsx 10 MiB and AWS inventory `.json` 10 MiB and Azure or Google Cloud inventory `.json` 20 MiB, the same
  constants the parsers use. What differs for the `.json` files is in `docs/aws-assessment-api.md`, `docs/azure-assessment-api.md` and
  `docs/gcp-assessment-api.md`.

**Limit.** A tenant gets 30 forms a day (UTC), then 429 `limit_reached`. Each form takes one
numbered slot with a create that fails if the slot exists (`services/limits.py`), so parallel
calls cannot go over it. Past the limit a call costs one read and no write. The function may not
delete items, so a slot is not given back if the write after it fails.

**A form can be used more than once.** Until it expires, S3 takes the same form again and again,
and keeps, scans and charges for each copy. This is not closed:

- AWS documents `If-None-Match` for `PutObject`, `CompleteMultipartUpload` and `CopyObject`. We
  found nothing that says it works for the browser form (POST), and it was not tried on a real
  bucket. A bucket rule that demands it would also stop our own writes and the scanner's.
- A check in the worker saves nothing: the scan starts when the copy arrives, and the boundary
  allows no `s3:DeleteObjectVersion`. The result is safe without it, because the worker reads
  exactly the version whose scan tag it checked.
- A pre-signed PUT with a signed `If-None-Match: *` and a signed length would probably allow one
  upload for each link. It changes the site, the CORS rule and the way the size is limited, and
  must be tried on a real bucket first.

What limits it now: 30 forms a day, 5 minutes each, the size in the form, removal of replaced
versions after 1 day (the shortest that S3 offers), and the alarm on the number of scans
(`docs/alarms.md`).

## Inventory formats

The parser is `core/inventory.py`; the RVTools column aliases are data in
`core/rvtools_columns.json`. Limits: CSV 5 MiB, xlsx 10 MiB (64 MiB decompressed across every
part), 5,000 servers, 10,000 scanned rows, 256 characters in any cell that is read (long `Path` or
`Annotation` cells are not read), 1,000,000 cells visited; 32 columns for the template and 160
for a vInfo layout.

| Upload | Layout | Notes |
|--------|--------|-------|
| `.xlsx` | RVTools export | Only the `vInfo` tab is read, wherever it sits and also when hidden. The other tabs of a full export (vPartition, vDisk, vNetwork, vFileInfo, ...) may be longer than vInfo: the row limit binds only vInfo. They still count towards the file size and the decompressed total. |
| `.csv` | MigrateIQ template | `name, os, vcpu, memory_gb, storage_gb, cpu_utilisation_pct, memory_utilisation_pct, environment`. |
| `.csv` | RVTools vInfo tab saved as CSV | Recognised by its `VM` column; read with the same aliases, units and skip rules as the workbook. Large estates fit better as `.xlsx` (a vInfo row is often 1 to 2 KB of text). |

CSV files are UTF-8, with or without a BOM, LF or CRLF line endings and standard quoting. The
delimiter is a comma, or a semicolon when only a semicolon makes the header row recognisable
(what Excel writes in locales with a decimal comma). In a semicolon file numbers use a decimal
comma (`4,5`) and a dot is refused, because in those locales a dot groups thousands. Grouping
separators (`16,384`, `16.384`, `16 384`) and unit suffixes are refused everywhere as
`invalid_number`, never guessed. In a vInfo CSV the vCPU column and every field the column
definition converts from MiB or MB (a `divisor` in `rvtools_columns.json`) accept whole numbers
only, as RVTools writes them, so `102,400` is a row error in either delimiter. Negative numeric
cells in a workbook, `-0.0` included, are `out_of_range`. UTF-16 ("Unicode text") and
tab-separated files are not accepted.

vInfo columns (any alias, matched ignoring case and spacing; with several aliases present the
first non-blank one in this order is used per row):

| Field | Accepted headers | Unit |
|-------|------------------|------|
| name | `VM`, `VM Name` | |
| vcpu | `CPUs`, `Num CPUs` | count |
| memory | `Memory`, `Memory MiB`, `Memory MB` | MiB (RVTools' "MB" is base 2 too) |
| storage | `Total disk capacity MiB`, `Provisioned MiB`, `Total disk capacity MB`, `Provisioned MB` | MiB |
| os | `OS according to the configuration file`, `OS according to the VMware Tools` | |
| template (optional) | `Template` | rows flagged true are skipped |
| srm_placeholder (optional) | `SRM Placeholder` | rows flagged true are skipped |
| connection_state (optional) | `Connection state` | finds entries vCenter can no longer read |
| storage_in_use (optional) | `In Use MiB`, `In Use MB` | MiB; exposed as `storage_in_use_gb`, not costed |
| powerstate (optional) | `Powerstate` | needed for utilisation |
| vm_id, sdk_uuid (optional) | `VM ID`, `VI SDK UUID` | join keys for utilisation |

**Utilisation from an xlsx export** (display only for now: the sizing snapshot guard in
`docs/sizing-rules.md` sizes these servers on allocation). When vInfo has `Powerstate`, CPU utilisation is
`Overall / Max` (MHz) from the `vCPU` tab and memory utilisation is `Consumed / Size MiB` from the
`vMemory` tab, rounded up to 0.01; a value above 100 is capped at 100 and a negative value is
refused. Consumed is used rather than Active because
Active is a sampled working-set estimate that is often far below what the guest needs, and
undersizing memory is an outage while oversizing is only a cost. Both are **one point-in-time
sample**, not an average or a peak, so servers carry `utilisation_source = rvtools_snapshot`
(template figures are `declared`). Rows are joined by `VM ID`, qualified by `VI SDK UUID` when
both tabs have it; without a `VM ID` in both tabs, by VM name. A key that appears more than once
(on either side, templates included) gets no utilisation, and so do powered-off and suspended
VMs (their counters read zero), VMs missing from the tab and rows with an invalid value; none of
these fails the file. A missing tab, or one without the needed columns, means no utilisation.
The two tabs have the same row, column and per-tab work limits as vInfo, and breaking one
rejects the file. `ParseResult.utilisation_matched` counts the servers that received a figure. A
vInfo CSV carries no utilisation.

RVTools 4.x has `Total disk capacity MiB`, the sum of the virtual disks, which is preferred.
RVTools 3.x has only `Provisioned MB`, which also counts swap and snapshot files, so storage
from a 3.x export is somewhat high. Powered-off and suspended VMs are included. Rows are never
merged: the same name from two vCenters is two servers.

**Rows that are not servers.** These vInfo rows are left out, counted in `skipped_rows` and, by
reason, in `skipped_by_reason`, and the counts are shown with the assumptions on the results page
and in both reports (`rows_left_out`):

- templates and SRM placeholders;
- vSphere's own cluster VMs, by their exact generated names: `vCLS (n)` or `vCLS-<uuid>`;
- entries whose connection state is `inaccessible`, `orphaned` or `invalid` **and** whose CPU
  count or memory is missing or zero, or whose disk size is missing.

Any other row without a usable size is a row error and the file is refused, so a server is never
dropped silently. vInfo memory may be as low as 4 MiB, the smallest VM vSphere allows, because
small appliances are real; the CSV template keeps its 0.25 GB minimum.

Workbook safety (CLAUDE.md rule 6) is unchanged by the format: macros, external links,
embedded objects, DTDs and any formula in any worksheet reject the whole file before a cell is
read, and text starting with `= + - @`, tab or carriage return is a row error in both formats. A
sheet is read only if its part is an `.xml` part under `xl/worksheets/`, the parts the formula
scan covers (any other location is `unreadable_file`), and a worksheet tag whose name or prefix
is longer than 32 characters, or contains a non-ASCII character, is `unsafe_xml`, so neither can
hide a formula or a row from the ASCII scan patterns. A row number that is not plain digits
counts as too many rows, and a row start tag longer than 3,072 characters after its name is
`unsafe_xml`, so its `r` attribute always falls inside the scan window. Every XML part must be in
an ASCII-compatible encoding (UTF-8 in practice): a UTF-16 or UTF-32 byte order mark, or any NUL
byte, is `unsafe_xml`, because a wide encoding would hide `<f>` and `<!DOCTYPE` from the byte
scans while the XML parser still reads them. The scan patterns are bounded and stop at the next
tag, so their cost is linear in the file size. The worst case measured is about 35 seconds:
60 MiB of empty `<c/>` cells in one row, bounded by the 64 MiB decompressed cap and well inside
the 240-second worker budget. The parser also refuses to run (`unsafe_configuration`) if openpyxl would use lxml instead of defusedxml;
lxml is not in either lockfile, and the tests force `OPENPYXL_LXML=False`.

## Start

The uploads bucket denies `s3:GetObject` on any object without a clean scan tag, and a HEAD needs
the same permission, so the handler never calls HeadObject.

1. `GetObjectTagging` on the key with **no** `VersionId`. The response names the version it
   describes and carries that version's tags.
2. `NoSuchKey` (also a delete marker) or no `GuardDutyMalwareScanStatus` tag: **202 PENDING**.
3. Any value other than exactly `NO_THREATS_FOUND`: the assessment becomes **REJECTED**.
   `FAILED` and `ACCESS_DENIED` are operational faults, not detections, but are rejected as
   specified. They are logged as `assessment_rejected` with `reason=scan_not_clean`.
4. Clean: the `VersionId` must be present and must not be `null` or empty, otherwise the call is
   refused with a generic 500 and the logged event `object_version_unavailable`. The assessment
   stays `UPLOAD_PENDING`. (A bucket that is not versioned returns no version.)
5. `GetObject` with that exact `VersionId`. The response must name the same version. Then
   `ContentLength` and `ContentType` are checked on the response **before** the body is touched
   (a mismatch is REJECTED, body closed unread), and at most `limit + 1` bytes are read.
6. Parse, size, compute TCO, write the result, then the conditional transition. Sizing picks the
   cheapest current-generation type that covers the requirement and the totals are the sum of the
   per-server lines (rules in `docs/sizing-rules.md`).

A version uploaded after step 1 is never read: the read is pinned to the version the tag
describes.

`current_monthly_cost` comes in the start request body as a decimal string **in US dollars** (the
upload and resume forms label it USD and the reports state the currency), is validated with
`parse_monthly_cost`, and is never logged. A retry may carry a different cost; the conditional
transition decides which attempt's result counts.

`region` comes in the same body and is required: the code of the AWS Region whose prices are used,
for example `eu-west-1`. It must be exactly one of the Regions with a packaged price snapshot
(`available_regions` in `services/pricing_source.py`); anything else (unknown, another letter case,
spaces, a path, another type) is a 400 before any item, object or price file is read, and the value
is never built into a path before that check. It is stored on the item as `pricing_region` in the
same transition as the cost, and the first start decides both: a repeated start with another cost
or Region is not an error, changes nothing and gets the stored state. The worker reads the Region
from the item, never from the queue message. An item queued before this field existed has none and
is priced for `ap-south-1`, as it was promised; a stored value that is not an available Region ends
the assessment as `FAILED` (`stored_region`). The forms preselect no Region.

The time budget is the smaller of 25 seconds and the Lambda's remaining time minus 2 seconds. It
is checked between steps, and **inside the parse**: the parsers take an `on_progress` callback
and call it after every 200 rows (and, for xlsx, once after the archive scan). `assessment_start`
passes the deadline's check, so a slow parse stops itself part way with a `BudgetExceededError`
instead of finishing a file it no longer has time to store. Nothing is stored once the budget is
gone: the call returns 503 with `Retry-After` and the assessment stays `UPLOAD_PENDING`. An
exception raised by the callback propagates unchanged; the "never raises on bad input" rule
covers input, not a deliberate stop. Work that is not in the row loop (opening the workbook, the
archive scan) is not interruptible, but is bounded at about 2 seconds for the largest file.

### What moto can and cannot show

The tests verified that moto returns `VersionId` from `get_object_tagging` without a version
argument, returns the latest version's tags, returns `NoSuchKey` for a missing key or delete
marker, and returns no `VersionId` for a never-versioned bucket. moto does not reproduce
`"null"` for suspended versioning, strips whitespace from tag values, and does not enforce bucket
policies, so those three are tested by editing the response after the call. The bucket policy deny
is **not** exercised by any test.

## Results and orphaned objects

Each attempt that reaches the write stores a new object
`results/<tenant>/<assessment_id>/<uuid4>.json` in the reports bucket (SSE-KMS), and, for a
customer-presentable result only, the PDF and CSV reports next to it as `<uuid4>.pdf` and
`<uuid4>.csv` (`docs/reports.md`). The key is random
because a retry can carry a different cost. The DynamoDB item stores the key, and the conditional
transition decides which one counts.

**Orphans.** An attempt that loses the race, or that crashes after the write and before the
transition, leaves an object nothing references. Code never reads or deletes them, and the Lambda
role has no `s3:DeleteObject` on `results/*`. They need a lifecycle policy. Because winners and orphans share a
prefix, the options are:

- tag the winner after the transition (needs `s3:PutObjectTagging`) and expire untagged `results/`
  objects after a few days, or
- let the losing attempt delete its own object (needs `s3:DeleteObject` on `results/*`).

Neither is built.

**Retention.** Every assessment item carries `expires_at` (Unix epoch seconds, a Number), the table's
DynamoDB TTL attribute (`TTL_ATTRIBUTE` in `common/tenancy.py`, pinned to the Terraform table by
`tests/test_table_schema.py`), and the `retention_days` it was computed from. It is set at creation
and reset when the assessment finishes, so it is `completed_at` plus `RETENTION_DAYS`. The storage
module expires `results/` objects after the same retention plus a 7-day margin, and the dev stack
passes one retention value to both. `assessment_get` then answers, in this order:

A connection record (`CONNECTION#<id>`) has no `expires_at`. It holds the AWS account ID, and it stays until the
customer disconnects the account.

1. `expires_at` has passed (at or before now): **404**, exactly like an unknown assessment;
   `assessment_start` and `report_url` do the same (`past_ttl` in `services/models.py`).
   DynamoDB deletes expired items within a few days, not at once, so AWS recommends filtering
   them on read.
2. `COMPLETED` and `completed_at` plus the configured `RETENTION_DAYS` has passed: **410 Gone**,
   error code `result_expired`, logged as `result_expired` (a warning), without reading S3. This
   covers items with no `expires_at` (written before the attribute name was fixed) and a
   retention that was shortened. S3 is not asked because, once the lifecycle has also removed the
   delete marker, a read answers `AccessDenied` (the role has no `s3:ListBucket`), which stays a
   500. `report_url` applies the same check (`past_retention` in `services/models.py`).
3. Inside retention but the object is missing (`NoSuchKey`): **410**, as before.

A `COMPLETED` item without a readable `completed_at` is a generic 500 and S3 is not read.

Why 410: the result existed and was removed on purpose, so it is permanent and retrying will not
help; 404 is already used for an unknown or foreign assessment id, and those two must stay
indistinguishable; and a 5xx would raise alarms and trigger retries for something that is not a
fault. Only `NoSuchKey` on a key with the correct `results/<tenant>/<assessment_id>/` prefix counts
as expired. A key outside that prefix is still a generic 500 with `tenant_isolation_violation`, and
so are a corrupt document, a mismatched assessment id, access denied, throttling or a missing
bucket.

## Deleting an assessment (G-DATA-6)

`DELETE /assessments/{assessment_id}` (`services/deletion.py`) lets a customer delete one of
their own assessments. The tenant comes only from the ID-token claim through `common.auth`.

| Answer | When |
|--------|------|
| 200 `{"assessment_id", "deleted": true}` | The objects and then the item were deleted. |
| 400 | The id is not a canonical lower-case UUID. |
| 403 | No tenant claim. |
| 404 | Unknown id, another tenant's id, an item past its TTL, or an item a concurrent `DELETE` removed first: the same lookup under the caller's `TENANT#` partition, so the cases are indistinguishable. |
| 409 | `QUEUED` (the worker would still write results), any status while the pre-signed upload form can still be used (5 minutes plus a 1 minute margin after `created_at`: an assessment can be `REJECTED` or even `COMPLETED` inside that window, and a late upload would land under `incoming/` with nothing pointing at it), or the item changed status during the delete. Call again later. |
| 500 | A stored key that is not exactly the shape the code writes (logged as `tenant_isolation_violation`; nothing is deleted), an S3 fault (logged as `object_delete_failed` with the AWS error code only), a DynamoDB fault, an unknown status. |

**Which objects.** Only the keys stored on the item: `upload_key` in the uploads bucket, which
must be exactly `incoming/<tenant>/<assessment_id>/<uuid>`, and `result_key`, `report_pdf_key`
and `report_csv_key` in the reports bucket, which must be exactly
`results/<tenant>/<assessment_id>/<uuid>.json`, `.pdf` and `.csv`. A key containing `..` or `//`
or starting with `/` is refused outright. Every key is checked before the first delete. Nothing
from the request names a key.

**Order.** Objects first, then the item, with `TenantRepository.delete_if_status` (conditional on
the item existing in the caller's partition and still having the status that was read). If an
object delete or the item delete fails, the item stays and the same call can be repeated:
`DeleteObject` of an already deleted key succeeds. An item left after its objects were deleted
does not point at nothing silently: `assessment_get` and `report_url` answer 410 for a completed
assessment whose object is missing, and the next `DELETE` removes it. Deleting the item first
would lose the keys and orphan the objects.

**Versioned buckets.** `DeleteObject` without a version adds a delete marker. The bucket lifecycle
expires noncurrent versions after 1 day (`uploads_noncurrent_expiration_days`,
`reports_noncurrent_expiration_days`), so the data itself is gone about a day after the delete,
and the expired delete marker is removed later. No function gets `s3:DeleteObjectVersion`.

**What it does not remove.** Result objects whose key never reached the item cannot be found
without `s3:ListBucket`, which no function has; they expire with the `results/` lifecycle. They
come from attempts that crashed after writing or lost the race (see above), and from an attempt
still running when the expiry check moved the item from `QUEUED` to `EXPIRED`: the item is then
deletable while that attempt still writes its `results/` objects. A file the browser uploads after
the delete cannot happen, because every assessment is refused while its upload form is valid.
CloudWatch logs keep their own retention and hold no file content. Tenant offboarding (every
assessment of a tenant, the Cognito users) and the retention policy are not covered here.

Logged: `assessment_deleted` with the assessment id and the correlation id; no keys, file names
or content.

## Reading a result (CLAUDE.md rule 13)

`assessment_get` returns cost figures only when the stored flag `customer_presentable` is exactly
`true` **and** `pricing_source` is exactly `aws-price-list`, and the stored result document agrees.
Anything else, including a missing field, is a 503 and the result object is not read. Until the
AWS Price List provider exists, `get_pricing_provider(region)` raises 503, so `assessment_start` cannot
complete in a deployment at all. Tests inject a provider.

The completed result (`GET /assessments/{id}`) has, besides `tco` and `servers`, three optional
blocks (pilot estimate defaults, `docs/reports.md`): `service_summary` (`currency`, `servers`,
`total_monthly`, `lines[]` of `id`, `service`, `servers`, `monthly`; the lines add to
`tco.aws_on_demand_monthly`), `licences_not_included` (`by_kind[]` of `id`, `label`, `servers`)
and `assumptions` (`[]` of `id`, `text`, `value`). `tco` gains `servers_excluded`,
`servers_excluded_unpriced` and `excluded_would_add_monthly`, and each server gains `power_state`
(`on`, `off`, `suspended`, `unknown`), `included` (false for powered-off and suspended servers,
whose `on_demand_monthly` is what they would cost, not part of any total) and `storage_in_use_gb`
(information only). Results stored before this change lack these keys; clients must render
without them. The blocks are passed through from the stored result only after the same rule 13
checks as the figures, so a fixture-priced result still returns 503 with none of them.

The start response never carries cost figures. A result larger than about 4.8 MB is stored as
`INVALID` (`file:result_too_large`); a 5,000-server result is about 2 to 3 MB.

`pricing_region` (`code`, `name`) says which Region's prices were used. The page and both reports
show it next to the totals. Results stored before the Region was a choice lack it, and are shown
without that line.

## Listing recent assessments

`GET /assessments` (`services/history.py`) returns the tenant's assessments created in the last
7 days (`WINDOW_DAYS`, fixed), newest first; equal times are ordered by assessment id. It reads no
body, path or query parameter, so nothing in the request can widen the window or name a tenant.

```json
{"window_days": 7, "truncated": false, "assessments": [
  {"assessment_id": "<uuid>", "file_name": "servers.csv", "created_at": "2026-12-22T09:15:00Z",
   "status": "COMPLETED", "servers_total": 42, "kind": "servers", "connected": false}]}
```

- **Fields.** Only these, from an allowlist: no cost figures, keys, tenant or error detail.
  `file_name` is the name the customer gave the upload; clients must render it as text.
  `servers_total` is null unless the assessment is `COMPLETED` and the count is stored.
  `connected` is true when the assessment was read through a connected AWS account; `file_name` is then its label.
- **Status.** The words the other endpoints use: `READING`, `PENDING` (stored as `UPLOAD_PENDING`), `QUEUED`,
  `COMPLETED`, `REJECTED`, `INVALID`, `FAILED`, `EXPIRED`. `COMPLETED` does not promise a result:
  `assessment_get` still applies rule 13 and retention and may answer 503 or 410.
- **Left out.** Assessments created before the window (even if they finished inside it) and items
  past their TTL. An item that cannot be read (creation time, id, file name or status) is skipped
  and counted by reason in the `history_items_skipped` warning, without any content.
- **Caps.** Sort keys are random UUIDs, so DynamoDB can neither order nor select by age. At most
  10 pages of 100 items are read, and at most 200 rows returned; either cap sets `truncated` and
  logs `history_truncated`. If only the row cap is hit, the oldest rows of the window are missing.
  **If the page cap is hit, the unread items are arbitrary, so newer assessments may be missing
  too.** All the tenant's unexpired items count towards the 1,000, not only those of the last
  7 days. A tenant that reaches this needs an index by creation time (not built).
- **Errors.** 403 without a tenant claim, 503 when the time budget runs out between pages (never a
  silently partial list), otherwise a generic 500.

## IAM the Terraform change will need

Per function, scoped to this project's resources. Boundary today allows `s3:GetObject`,
`s3:PutObject` and `s3:GetObjectTagging` on `migrateiq-*` objects, `kms` use through the project
alias and DynamoDB item actions. Since the bootstrap widening (T2-2) it also allows
`s3:GetObjectVersion` and `s3:GetObjectVersionTagging` on `incoming/*` of the dev uploads bucket; the
bucket policy `NoReadUnlessClean` still denies reads without the clean tag.

| Function | DynamoDB | Uploads bucket | Reports bucket | KMS |
|----------|----------|----------------|----------------|-----|
| `upload_url` | `GetItem` (the daily limit), `PutItem` | `s3:PutObject` on `incoming/*` (the signer's authority for the form) | none | `GenerateDataKey`, `Decrypt` |
| `assessment_start` | `GetItem`, `UpdateItem` | `s3:GetObjectTagging` and `s3:GetObjectVersion` on `incoming/*`. No `s3:GetObject`. (The boundary also allows `s3:GetObjectVersionTagging` there; the function does not need it.) | `s3:PutObject` on `results/*` | `Decrypt`, `GenerateDataKey` |
| `assessment_worker` | `GetItem`, `UpdateItem` | `s3:GetObject`, `s3:GetObjectTagging`, `s3:GetObjectVersion` and `s3:DeleteObject` on `incoming/*`. The delete is only for the file of an ended AWS account assessment. | `s3:PutObject` on `results/*` | `Decrypt`, `GenerateDataKey` |
| `assessment_get` | `GetItem` | none | `s3:GetObject` on `results/*` | `Decrypt` |
| `assessment_list` | `Query` on the table (no index) | none | none | `Decrypt`, `DescribeKey` on the table key only (through DynamoDB) |
| `report_url` | `GetItem` | none | `s3:GetObject` on `results/*` (signs the download, `HeadObject`) | `Decrypt` |
| `assessment_delete` | `GetItem`, `DeleteItem` | `s3:DeleteObject` on `incoming/*` | `s3:DeleteObject` on `results/*` | `Decrypt`, `DescribeKey` on the table key only (through DynamoDB) |
| `connections` | `PutItem`, `Query`, `GetItem`, `UpdateItem`, `DeleteItem` on the table | none | none | `Decrypt`, `DescribeKey`, `GenerateDataKey` on the table key (through DynamoDB); `Decrypt`, `GenerateDataKey` on the queue key (through SQS) |
| `account_reader` (both functions) | `GetItem`, `UpdateItem` | `s3:PutObject` on `incoming/*`, no read | none | `infra/bootstrap/account_reader_role.tf` |

The permissions boundary allows `s3:DeleteObject` on exactly these two prefixes
(`DeleteAssessmentObjects` in `infra/bootstrap/boundary.tf`).

**The clean-tag deny must cover `s3:GetObjectVersion` as well as `s3:GetObject`.** A version-pinned
read is authorised as `s3:GetObjectVersion`, so a deny written only for `s3:GetObject` would not
apply to it. `s3:GetObjectTagging` must stay allowed for unscanned objects, or the handler could
never see the tag.

## Lambda settings

- **Timeout: under 29 seconds** (API Gateway's integration limit). Use 28 seconds, with the
  handler's own budget of 25 seconds inside it.
- **Memory is sized for CPU, not RAM.** Measured on a synthetic workbook of 5,000 rows by 120
  columns (9.5 MiB, 38.6 MiB uncompressed, 600,120 cells, close to the 10 MiB limit, strings
  stored inline, which is the slowest accepted format): peak memory rose by about 3 MiB over the
  interpreter baseline, because openpyxl streams.
- **Parse time is about 6 seconds for that workbook on a developer machine** (6.0 to 6.6 s,
  best of five, alternating old and new code in separate processes). Roughly: 0.3 s for the
  archive safety scan, 1.7 s for openpyxl to open the workbook, 4.6 s for openpyxl to read the
  cells. An earlier figure of about 9.5 s in an older revision of this document was measured
  while other work was running and was wrong. Timings on this machine drift a lot (later runs in
  one process can be several times slower), so compare best-of-N runs and ratios.
- **Why the parser was not made much faster.** Detecting formulas at archive level and reading
  only the columns in use were both done, and moved the total by 2 to 3 percent. openpyxl parses
  the XML of every cell, whichever cells we ask for; a clean A/B of reading all 120 columns as
  cells (5.24 s), as plain values (5.05 s) and only 8 columns (5.04 s) showed it. The remaining
  cost is inside openpyxl. A throwaway spike that reads only the needed cells with
  `defusedxml.ElementTree.iterparse` took 1.8 s for the sheet (about 3.5 times faster than
  openpyxl's 6.3 s for opening and reading), and a raw expat reader 0.65 s. Either means writing
  our own cell reader (shared strings, inline and rich text, types, date formats) instead of
  using openpyxl's. That is a decision for later, not done. `backend/benchmarks/parse_inventory.py`
  and `tests/test_parser_benchmark.py` keep the benchmark; the test only guards that our code
  adds little on top of openpyxl.
- Lambda CPU scales with memory (one full vCPU at about 1,769 MB), so start at 1,769 MB or more
  on arm64 and re-measure there. Do not size down on the strength of the memory figure.
- **A file that cannot finish within the worker's 240-second budget can never complete.** Since
  T1-3 the parse no longer runs behind API Gateway: `assessment_worker` does it from the queue with
  a 240-second budget (`WORKER_BUDGET_SECONDS`) inside its `worker_timeout_seconds` timeout (300 by
  default); see "Asynchronous processing" below. The parse stops itself at the budget instead of
  overrunning it, but a stop leaves the assessment `QUEUED`. The next delivery repeats the same
  work, and the third marks the assessment `FAILED`.
- Environment: `TABLE_NAME`, `UPLOAD_BUCKET`, `REPORTS_BUCKET`, `DATA_KMS_KEY_ARN`,
  `ALLOWED_ORIGIN` (one exact https origin). `backend/requirements-runtime.txt` is hash pinned
  and holds powertools, openpyxl, defusedxml, et-xmlfile and their two transitive dependencies
  (jmespath, typing-extensions). `requirements-dev.txt` stays separate.
- Response size: a 5,000-server `assessment_get` is about 3 MB, under Lambda's 6 MB synchronous
  response limit. The test asserts it stays under 5 MB.

## boto3 drift

boto3 is not in `requirements-runtime.txt`; the Lambda runtime supplies its own. The tests run
against the version pinned in `requirements-dev.txt`, so the deployed version can differ, and
botocore changes defaults (checksums, endpoint rules) between releases (G-SUP-1).

Every function now reports what the runtime supplied. The first stdout logger created in a process
writes one INFO record, once per cold start, with the message `runtime_versions` and three version
strings, nothing else. That first logger is whichever module-level `get_logger` call runs first on
import: often a service's logger (for example `_logger` in `services/pricing_source.py`) rather than
the handler's, so the record's `service` field may not be the handler's name. Identify the function
by the log group, not by `service`:

```json
{"message": "runtime_versions", "boto3_version": "1.x.y", "botocore_version": "1.x.y", "python_version": "3.12.z"}
```

A module that cannot be imported reads `unknown`. Loggers given an explicit stream (tests) do not
write it. To compare with the tested pin:

1. Read the pin: `grep -E '^(boto3|botocore)==' backend/requirements-dev.txt`.
2. Find the deployed values in CloudWatch Logs Insights over the function log groups
   (`/aws/lambda/migrateiq-dev-*`):

   ```
   fields @timestamp, @log, boto3_version, botocore_version, python_version
   | filter message = "runtime_versions"
   | stats latest(boto3_version) as boto3, latest(botocore_version) as botocore by @log
   ```

3. A different major or minor version than the pin is drift: run the backend tests against the
   runtime's version (install it in a scratch virtual environment) before relying on that runtime,
   or package boto3 in the Lambda package and add it to the runtime lockfile.

This makes drift visible; it does not stop it. Nothing alarms on it and the comparison is manual,
so G-SUP-1 stays open (partially addressed).

## Open gaps

- **Items written under the old TTL name.** Dev items created before the fix carry `ttl`, not
  `expires_at`, so DynamoDB never deletes them (reads answer 410 once past retention). They need a
  one-off cleanup or a backfill of `expires_at`. That is a human decision because it deletes data.
- **Retention value.** `RETENTION_DAYS` (30) and the lifecycle numbers are pending CloudThat
  confirmation. Uploads under `incoming/` expire after 7 days (see `infra/modules/storage`).
- **Rate limiting.** No per-tenant quota on creating assessments or calling start. Needs API
  Gateway usage plans and a cap on pending assessments per tenant.
- **Price snapshot refresh.** The sealed AWS Price List snapshots (T1-1, one per Region in
  `backend/src/migrateiq/core/price_snapshots/`) are refused 35 days after they were generated, and
  refreshing them is a manual script run (G-PRC-3 in `docs/ftr/gaps.md`).
- **Orphaned results** described above: they expire with the `results/` lifecycle (retention plus
  margin), not sooner, also when the assessment itself is deleted.
- **boto3 drift** (G-SUP-1): reported per cold start, compared by hand (section "boto3 drift").
- No Tracer or Metrics from Powertools; logging only (Lambda active tracing is on in
  `infra/modules/api`).

Closed and no longer listed here: the pricing provider (T1-1), asynchronous processing (T1-3,
below) and the `tenant_isolation_violation`, `object_version_unavailable` and `assessment_rejected`
alarms (metric filters and alarms in `infra/modules/alarms`, see `docs/alarms.md`).

## Asynchronous processing (T1-3)

`assessment_start` no longer parses. It validates the body, requires fresh prices for the chosen Region (503
otherwise, so nothing that could not be presented is queued), reads the scan tag with
`GetObjectTagging` (no tag: 202 `PENDING`, not queued; any value but the exact clean one:
`REJECTED`), moves the item `UPLOAD_PENDING -> QUEUED` with the cost and the Region and sends one message, then
answers 202 `{"status":"QUEUED","assessment_id":...}`. If the send fails the transition is undone
and the answer is 503. A repeat call on a `QUEUED` item returns the stored state and re-sends the
message only if it is older than 5 minutes (the first call died between the update and the send), at
most 6 times for one assessment. Starts have no limit of their own: each assessment is queued once,
and the uploads and readings of a day are limited.

`assessment_worker` handles the message: it builds `TENANT#<tenant>` keys from the validated
tenant, re-reads the item (status `QUEUED`, upload key under that tenant's prefix, stored cost and Region),
repeats the scan-tag-first, version-pinned read, parses, sizes, stores the result and makes the
conditional transition `QUEUED -> COMPLETED`. Redelivery is safe: a crash leaves the item
`QUEUED`, a lost race reports what the winner stored, and results are one object per attempt.

Before it parses a file of any kind the worker stores `attempts` and `attempt_started_at`. After two
attempts the next delivery marks the item `FAILED` without a parse. This also covers an attempt that
ended the whole worker (memory, time limit). The limit is below `maxReceiveCount`, so the last
delivery of the first message does this when nobody polls. While an attempt may still be running
(less than 300 seconds, the timeout of the worker) another message for the same item is dropped. An
attempt that raised is over at once, and missing prices do not count as one.

Statuses: `UPLOAD_PENDING`, `QUEUED`, then one of `COMPLETED`, `REJECTED`, `INVALID`, `FAILED`
(poison message, ended on its last delivery) or `EXPIRED` (waited longer than
`PENDING_MAX_AGE_MINUTES`). The worker puts a `QUEUED` item back to `UPLOAD_PENDING` when the
scan tag for the object is missing at that point, and consumes the message.

Message (JSON, at most 1,024 bytes, exact fields, no duplicates):
`{"v":1,"kind":"process"|"expire","tenant_id":"<validated tenant>","assessment_id":"<uuid>"}`. The two queues of `account_reader` carry `"read"` with an
`assessment_id` and `"test"` with a `connection_id`; each worker refuses the kinds of the other.
Malformed messages are logged with a fixed reason and dropped. `expire` messages are sent by
`upload_url` (delay up to 15 minutes) and re-send themselves until the assessment is old enough
or finished; no cross-tenant listing is needed.

Settings: `QUEUE_URL`, `RETENTION_DAYS` (default 30, a business decision still open),
`PENDING_MAX_AGE_MINUTES` (default 60) and `QUEUE_MAX_RECEIVES` (default 3, must equal the
queue's redrive `maxReceiveCount`). Items carry `expires_at` (epoch seconds, the table's TTL
attribute) and `retention_days`.

IAM for T2-3: `assessment_start` and `upload_url` need `sqs:SendMessage` on the queue ARN (and
`kms:GenerateDataKey` and `kms:Decrypt` on the queue key); `assessment_start` no longer needs
`s3:GetObjectVersion` or `s3:PutObject`. `assessment_worker` needs `sqs:ReceiveMessage`,
`sqs:DeleteMessage`, `sqs:GetQueueAttributes`, `sqs:ChangeMessageVisibility` on the queue,
`sqs:SendMessage` on the same queue (expiry re-sends), `kms:Decrypt` and
`kms:GenerateDataKey` on the queue key, the old `assessment_start` S3, DynamoDB and KMS grants,
and `functionResponseTypes = ["ReportBatchItemFailures"]` with batch size 1, a visibility timeout
of at least 6 times the function timeout, and a dead-letter queue with `maxReceiveCount` 3.
