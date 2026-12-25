# Azure to AWS: page, API and reports (stage 4)

Status: **approved by the owner on 2026-12-25**, with the API Gateway change in section 3. The exact fields are in `azure-assessment-api.md`. Why it exists: `phase-2-plan.md`.

## 1. What the customer does

1. Opens "Azure to AWS", downloads our script and checks its SHA-256, as for AWS to AWS.
2. Runs it in Azure Cloud Shell and downloads one file.
3. Chooses the AWS Region to move to, and uploads the file.
4. Sees the result on the page, and downloads it as PDF or CSV.

## 2. What stays the same

Sign-in, tenant isolation, malware scan before reading, queue, statuses, retention, history, deletion, report links of five minutes, and
the uploaded file being deleted right after reading. No new Lambda function, role, permission, bucket, table, queue or route.
No new AWS cost apart from the requests themselves.

## 3. What changes in the API

| Call | Change |
|---|---|
| `POST /assessments/upload-url` | Optional field `source`, whose only value is `azure`, and only with `application/json`. Such a file can have 20 MiB |
| `POST /assessments/{id}/start` | For an Azure file the body is `{"target_region": "ap-south-1"}`. Any other body than this or `{}` is a 400 |
| `GET /assessments/{id}` | `kind` is `azure_estate`, with the body in section 4 |
| `GET /assessments` | A row can have the kind `azure_estate` |

- Two request models of API Gateway change: `UploadRequest` gets `source` and a maximum of 20 MiB instead of 10, and `StartRequest` gets a
  third form. The Lambda keeps the limit of each file type as now, so the others do not get larger.
- `source` is stored with the assessment and decides the kind from then on. It is a choice of file format. It gives no access to anything.
- The Region is stored at once, also when the answer is `PENDING`, and can be replaced only until the assessment is queued. A later `{}`
  keeps it. `{}` without a stored Region is a 400.
- An AWS file with `source: azure`, or the other way round, ends as `INVALID` with a clear text.

## 4. Result

`azure` holds: the label, the time, the subscriptions by the names in the file, unread parts and warnings, counts, the totals for each currency
(compared, not compared, not analysed), the comparison, the items, the services that are not analysed, the data to move, and what is not priced.

- Money is a string with two decimals or null, never zero in place of "not known".
- Items: at most 500 on the page and 5,000 in the CSV, the most expensive first, with the full number stated.
- An item has its IDs in `resources`, because a group of Azure SQL databases and a PostgreSQL server can share one `id`.
- A result is stored as customer presentable only when `plan_azure_move` says so (rule 13), and that is checked again on every read, for the page
  and for both reports.
- If AWS prices are too old or missing, the assessment still completes with today's cost, and says that the comparison is not available.
- Above the result limit the item list is shortened, never the totals.

## 5. What the page and the PDF must say

In this order, so that nobody reads a saving without its limits:

1. Today's cost of last month, for each currency.
2. The comparison, only for what can be compared, with its share of the cost. Beside the saving: how much of it rests on low confidence.
   When there is no saving to state, the reason in words.
3. What is not compared and why, and what is not analysed, each with its cost.
4. The items: Azure resource, AWS target, both costs, notes in words.
5. Subscriptions read, unread parts and warnings, also that Azure hides without an error what the person may not read.
6. Data to move, and what is not in the price.

Until a real Azure bill has been checked (stage 5) the page carries the label "Preview" and says that the figures are not yet proven.

## 6. Security

- Names in the file come from the customer. They are shown as text only, and the CSV escapes cells that begin like a formula (rule 6).
- Errors give a code and a fixed text. The content of the file is never in a log.
- Tests written first: another tenant's assessment and report are a 404, each kind refuses the start body of the others, `source` with a CSV
  file, a file of 20 MiB and one byte more, a stored Region that is no longer offered, a file from the test prices.

## 7. Order of work

1. API, worker and result, with the two gateway models. The plan check needs GitHub minutes, which return on 1 January.
2. PDF and CSV.
3. Page and script download. It stays "Coming soon" until 1 and 2 are live.
