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
| 404 | Unknown assessment, or another tenant's (indistinguishable) | generic `not_found` |
| 409 | The assessment is not `COMPLETED` (still waiting, or `REJECTED`, `INVALID`, `FAILED`, `EXPIRED`) | generic `conflict` |
| 410 | The report object was removed by the bucket lifecycle | `result_expired` |
| 503 | The result is not customer presentable (rule 13); no S3 call is made | `service_unavailable` |
| 500 | A report key outside this assessment's prefix (logged as `tenant_isolation_violation`), a missing key, unexpected object metadata, any other S3 error | generic `internal_error` |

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
  is about 2.2 MB (the CSV about 1 MB) and both take about 0.4 seconds on a developer machine.

The cost: assessments completed before this change have no report keys. None exist in a
deployment (nothing can complete there until the AWS Price List snapshot is in place), so a
presentable `COMPLETED` item without a report key is treated as a fault (500), not as "build it
now".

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
quote. The full-width forms `＝ ＋ － ＠` count as well. Numbers are not exempt, so a negative
saving reads `'-120.00 USD`. The parser already rejects formula-like cells on the way in; this is
the second layer. Other control characters in a cell become `?`.

**PDF strings cannot inject operators.** All text reaches a content stream only through
`_pdf_literal`, which writes printable ASCII only: `(`, `)` and `\` are escaped with a backslash
and every other byte outside 0x20 to 0x7E, including line breaks, is an octal escape. Text is
first mapped to Windows-1252, with control, format, private-use and unassigned characters and
anything unmappable replaced by `?`. Each text run is one line of the form
`BT /F1 <size> Tf <x> <y> Td (<text>) Tj ET`; the tests parse every content stream with an
independent tokenizer and fail on any other shape.

**Refusal (rule 13), three times.**
1. The worker builds reports only when `TcoResult.customer_presentable` is true and the source is
   `aws-price-list`.
2. `core.report` refuses (raises `ReportRefusedError`, produces nothing) unless the document's
   `tco.customer_presentable` is exactly `True` and `tco.pricing_source` exactly
   `aws-price-list`. This is checked before anything else is read.
3. The download refuses with 503 unless the item's stored flags are exactly the same, before any
   S3 call.

**Retention.** Reports live in the reports bucket under `results/`, so they share the result's
lifecycle (90 days in the storage module) and expire with it. A download after that is a 410,
like `assessment_get`. Retention for `results/` is still the open business decision recorded
in `docs/assessment-flow.md`.

## IAM

| Function | Needs |
|----------|-------|
| `assessment_worker` | Nothing new: `s3:PutObject` on `results/*` and `kms:GenerateDataKey` through S3 were already granted for the result. |
| `report_url` (new) | `dynamodb:GetItem` (LeadingKeys `TENANT#*`), table key through DynamoDB, `s3:GetObject` on `results/*` of the reports bucket (the signer's authority for the pre-signed GET, and what `HeadObject` checks), `kms:Decrypt` on the data key through S3 (the download decrypts as the signer), its own log group, X-Ray writes. |

The permissions boundary already allows `s3:GetObject` on `migrateiq-*` objects and the data key
through S3. The apply role creates functions, roles, log groups and API Gateway resources by the
`migrateiq-dev-*` name pattern, so the new function, role, log group, the two API resources, the
method, integration and the CORS preflight need no bootstrap change.

## Known limits

- Non-Windows-1252 characters show as `?` in the PDF.
- The PDF has no embedded fonts, so it is not PDF/A.
- Orphaned report objects from losing attempts need the same lifecycle work as orphaned results.
- No per-tenant rate limit on download links (plan section 7).
