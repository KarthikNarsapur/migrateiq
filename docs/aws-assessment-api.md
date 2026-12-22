# AWS account assessment: API contract, stage 1

An assessment made from the collector's file (`docs/aws-inventory-format.md`) instead of a server list. Stage 1
shows what the customer has and what it costs. Savings advice, moves, and PDF or CSV reports come in stage 3.

The three existing calls are used, with the same sign-in, tenant rules, malware scan, statuses and errors.

| Call | Change |
|---|---|
| `POST /assessments/upload-url` | `content_type` may also be `application/json`, with a `.json` file name, up to 10 MiB |
| `POST /assessments/{id}/start` | For an `application/json` upload the body is exactly `{}`. For the others `current_monthly_cost` and `region` stay required. The wrong body for the file type is a 400 |
| `GET /assessments/{id}` | When completed, the body below |
| `GET /assessments` | Every row also has `kind`: `servers` or `aws_account` |
| `GET /assessments/{id}/report/{format}` | An AWS account assessment has no reports yet: 404 `not_found`, whatever its status, as for an unknown assessment |

## Completed body

Every field is always present. **Money is a string with two decimals, or null when it is not known, never zero
instead.** Sums are made on exact values and rounded once.

```json
{
  "status": "COMPLETED",
  "assessment_id": "…",
  "kind": "aws_account",
  "aws": {
    "label": "Production",
    "collected_at": "2026-12-22T10:00:00Z",
    "complete": false,
    "unread": [{"region": "eu-north-1", "parts": ["databases"]}],
    "counts": {"servers": 1, "disks": 2, "databases": 0, "buckets": 3, "commitments": 0},
    "cost": {
      "status": "available",
      "month": "2026-11",
      "currency": "USD",
      "total": "14.74",
      "net_total": "14.74",
      "credits": "-14.74",
      "by_service": [{"name": "Amazon Elastic Compute Cloud - Compute", "amount": "9.30"}],
      "by_region": [{"name": "ap-south-1", "amount": "12.08"}]
    },
    "servers": [{"id": "i-…", "name": "web-1", "region": "ap-south-1", "type": "t2.medium", "state": "running",
                 "platform": "Linux/UNIX", "cpu_average": 3.1, "cpu_p95": 12.0}],
    "servers_shown": 1
  }
}
```

- `total` is before credits. `net_total` is after negotiated discounts and before credits, or null. `credits` is null when
  the bill lists none.
- `complete` is false when anything is in `unread`. It says nothing about cost: see `cost.status`, one of
  `available`, `not_enabled`, `denied`, `no_data`, `error`. When it is not `available`, every other field of `cost` is
  null, or an empty list.
- `by_service` and `by_region` are sorted by amount, largest first, at most 50 rows. Any others are added up in a
  last row named `Other`.
- `servers` holds at most 500, sorted by Region, then name, then id. `counts.servers` is the full number.
  CPU fields are null when there is no data.
- `kind` is absent for a server list assessment, whose body does not change.

## Storage

The worker deletes the uploaded file once the assessment has ended (completed or invalid). The result is kept like
any other (30 days, delete button).

**When the bytes are really gone.** The bucket is versioned, and the permissions boundary does not allow deleting a
version. The delete therefore hides the file at once behind a delete marker, and the bucket lifecycle removes the
bytes: they expire at the first midnight UTC that is at least 1 day later, so 1 to 2 days after the assessment ended.
S3 does this in the background and can take longer. Until then the bytes stay encrypted, and only someone who may
read old versions in the bucket can reach them.

These files are not deleted by the worker. They expire about 7 days after the upload, and the bytes go 1 to 2 days after that:

- the assessment ended in another way (rejected, failed or expired), or was never started;
- the delete failed. That is logged as `upload_delete_failed` and does not change the assessment;
- the same upload form was used again after the assessment ended. A form is valid for 5 minutes.

The delete button also removes them, with the same 1 to 2 days for the bytes.

The cost source is the customer's own bill (`aws-cost-explorer`), so no price list is involved, and the rules on
price sources for server list assessments stay exactly as they are.
