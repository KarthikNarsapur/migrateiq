# AWS account assessment: API contract

An assessment made from the collector's file (`docs/aws-inventory-format.md`) instead of a server list. It shows
what the customer has, what it costs, how to pay less (`savings`) and, when asked for, what a move costs (`move`). There
are no PDF or CSV reports yet.

The three existing calls are used, with the same sign-in, tenant rules, malware scan, statuses and errors.

| Call | Change |
|---|---|
| `POST /assessments/upload-url` | `content_type` may also be `application/json`, with a `.json` file name, up to 10 MiB |
| `POST /assessments/{id}/start` | For an `application/json` upload the body is `{}` or `{"move": {...}}`, see below. For the others `current_monthly_cost` and `region` stay required. The wrong body for the file type is a 400 |
| `GET /assessments/{id}` | When completed, the body below |
| `GET /assessments` | Every row also has `kind`: `servers` or `aws_account` |
| `GET /assessments/{id}/report/{format}` | An AWS account assessment has no reports yet: 404 `not_found`, whatever its status, as for an unknown assessment |

## Start body

`{}` gives the inventory, the cost and the savings. To compare a move as well:

```json
{"move": {"target_region": "ap-southeast-1", "account": "same", "both_sides_days": 30, "source_regions": ["ap-south-1"]}}
```

| Field | Value |
|---|---|
| `target_region` | Required. One of the 35 Regions of `core/service_prices` |
| `account` | Required. `same` or `other` |
| `both_sides_days` | Required. A whole number, 0 to 365: how long both sides run |
| `source_regions` | Optional. 1 to 35 of the same Regions, no repeats. Left out: every Region with resources |

- An unknown field, a wrong type, a missing field, an unknown Region, or a move in the `same` account whose
  `source_regions` contain the target is a 400.
- With `account: "same"` and no `source_regions`, resources that are already in the target Region stay out of the move.
- The choices are stored with the assessment when it is queued. A later call with other choices changes nothing.
- **One upload gives one move.** The uploaded file is deleted after reading, so another target needs a new upload.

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
    "servers_shown": 1,
    "savings": {},
    "savings_unavailable": null,
    "move": null,
    "move_unavailable": null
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

## Savings

`aws.savings` is an object, or null with a code in `aws.savings_unavailable`:

| Code | Meaning |
|---|---|
| `prices_unavailable` | AWS prices are too old, unreadable, or missing for every Region in use |
| `no_resources` | The file has no server, disk, database or bucket with a Region |
| `calculation_failed` | An error on our side. It is logged |
| `result_too_large` | The result would be above the storage limit |
| `older_result` | Made before savings existed |

In every one of these cases the rest of the result is complete.

```json
{
  "basis": "bill",
  "prices_as_of": "2026-12-22",
  "today": "412.50",
  "after": "331.10",
  "saving": "81.40",
  "suggestions": [
    {
      "kind": "smaller_size",
      "resource": {"kind": "server", "region": "ap-south-1", "id": "i-…", "name": "web-1"},
      "current": "m5.xlarge",
      "proposed": "m5.large",
      "today": "144.00",
      "after": "72.00",
      "saving": "72.00",
      "confidence": "medium",
      "notes": ["memory_not_reduced"],
      "upfront": null,
      "cpu_p95": 21.0,
      "cpu_maximum": 38.5,
      "memory_maximum": null
    }
  ],
  "suggestions_count": 1,
  "options": [],
  "options_count": 0,
  "no_plan": "no_server_ran_all_month",
  "skipped": [{"resource_kind": "server", "reason": "not_enough_cpu_history", "count": 2}],
  "unmatched": {
    "total": "40.10",
    "by_reason": [{"reason": "other_service", "amount": "40.10"}],
    "rows": [{"region": "ap-south-1", "service": "Amazon Route 53", "reason": "other_service", "amount": "40.10"}],
    "count": 1
  },
  "limits": ["shared_commitments_not_visible"],
  "regions_not_priced": []
}
```

- `basis`: `bill` (the customer's own bill) or `list`. **With `list`, show "Estimated from AWS list prices, not your
  bill".** The total then covers only what has a list price.
- `today` is the whole month, before credits: with `bill` it is `cost.net_total`, or `cost.total` when that is null. With
  `list` it is null, like `after` and `saving`, if nothing has a list price.
- `saving` is the sum of all `suggestions`, also of those above the cap, and never more than `today`.
- **`options` are never in a total, and must not be added up**: many replace a suggestion or each other.
- Both lists are sorted by saving, largest first, and hold at most 500. The `_count` fields are the full numbers.
- `kind`: `smaller_size`, `newer_generation`, `graviton`, `gp2_to_gp3`, `unattached_volume`,
  `disks_of_a_stopped_server`, `s3_infrequent_access`, `savings_plan`, `reserved_database`.
- `resource.kind`: `server`, `disk`, `database`, `bucket`, `account` (a Savings Plan; no Region or id) or
  `database_class` (a reservation; its id is class, engine, licence and deployment). `name` is for servers only.
- `current` and `proposed` are short names to show as they are, such as `gp3, 3000 IOPS, 128 MiB/s`.
- `confidence`: `high`, `medium`, `low`. `upfront` is what is due at the start of a reservation, or null.
- The CPU and memory fields are percentages. They are null for other kinds, and when not measured.
- `no_plan` says why no Savings Plan is in the total. It is null when there is one.
- `skipped` counts resources by kind and reason. One resource can be there for two reasons.
- `unmatched` is the part of the bill that belongs to no resource. `rows` has the 50 largest, and `count` all. It is null with
  `list`.
- `regions_not_priced` are Regions with resources for which there is no price file.
- The values of `no_plan`, `skipped`, `unmatched.reason` and `limits` are in `docs/aws-cost-optimisation.md` and
  `core/aws_costs.py`. **Each limit has to be shown with the figures.**

`notes` on a suggestion or option:

| Note | Meaning |
|---|---|
| `too_small_for_the_highest_peak` | Work such as a nightly job would take longer |
| `memory_not_reduced` | Memory was not measured, or is needed |
| `half_core_vcpus` | A vCPU of the new type is half a core, not a full one |
| `needs_todays_discount` | Saves only if today's discount also applies to the new type |
| `hours_not_known` | It may not have run last month, and the cost can be that of a deleted one |
| `hours_shared` | The bill has the hours of several part-time servers together |
| `existing_plan_may_already_pay` | A Savings Plan is not used up |
| `instead_of_1_year` | Replaces the 1-year commitment. Never add the two |

These follow from the kind, and have no note:

- `smaller_size`, `newer_generation`, `graviton`: disk and network limits can be lower. For a database, check that the
  engine version supports the class. For `graviton`, test the software on ARM.
- `unattached_volume`, `disks_of_a_stopped_server`: a snapshot kept first has its own cost.
- `s3_infrequent_access`: only for data read less than once a month. Reading and moving it cost extra.
- `savings_plan`, `reserved_database`: paid for the whole term, also when nothing uses it.

## Move

`aws.move` is null when no move was asked for, and `aws.move_unavailable` is then null too. Otherwise it is an object, or null
with `prices_unavailable`, `calculation_failed`, `result_too_large` (as above) or `nothing_to_move` (no resources in the
source Regions).

```json
{
  "target_region": "ap-southeast-1",
  "account": "same",
  "source_regions": ["ap-south-1"],
  "regions_left_out": [{"region": "eu-west-1", "reason": "not_in_file"}],
  "prices_as_of": "2026-12-22",
  "list_today": "210.00",
  "list_target": "231.00",
  "estimate": {"today": "190.00", "target": "209.00", "not_estimated": 1, "notes": ["discount_may_not_move"]},
  "services": [
    {
      "service": "servers",
      "region": "ap-south-1",
      "list_today": "210.00",
      "list_target": "231.00",
      "compared": 3,
      "not_compared": 0,
      "real_today": "190.00",
      "estimated_target": "209.00",
      "estimate_notes": ["discount_may_not_move"],
      "estimate_gap": null,
      "priced_share": 1.0
    }
  ],
  "bill": {"total": "250.00", "after_discounts": true, "staying": "20.00", "not_analysed": "40.00",
           "not_analysed_rows": [{"region": "ap-south-1", "service": "AWS Lambda", "amount": "40.00"}],
           "not_analysed_count": 1},
  "not_priced": [{"service": "servers", "reason": "spot", "count": 1}],
  "item_notes": [{"service": "servers", "note": "stopped", "count": 1}],
  "blockers": [{"kind": "server_type", "region": "ap-south-1", "name": "m5.large", "detail": "RunInstances",
                "resources": ["i-…"], "resources_count": 1, "alternative": "m6i.large", "notes": []}],
  "blockers_count": 1,
  "data": [{"region": "ap-south-1", "disks_gb": "300.00", "databases_gb": "0.00", "buckets_gb": "12.50",
            "total_gb": "312.50", "unknown_sizes": 0, "transfer_cost": "26.88", "transfer_status": "priced"}],
  "transfer_total": "26.88",
  "both_sides": {"days": 30, "cost": "227.84", "not_priced": 1},
  "commitments": [{"kind": "reserved_server", "region": "ap-south-1", "description": "m5.large", "product": null,
                   "count": 2, "hourly_commitment": null, "payment": "No Upfront",
                   "ends_at": "2027-06-01T00:00:00Z", "tied_to": ["region"]}],
  "commitments_count": 1,
  "buckets_without_region": 0,
  "buckets_not_measured": 0,
  "bill_warnings": [],
  "not_included": ["snapshots_and_images"]
}
```

- `list_*` are AWS list prices a month, of the items that have a price on both sides (`compared`). They are null if there is
  none. `real_today` and `estimated_target` come from the bill.
- `estimate` adds up only the services with an `estimated_target`, so its two amounts compare the same things.
  `not_estimated` counts the others. It is null if there is none. **Its notes have to be shown with it.**
- `bill` is null without a bill. `total` = every `real_today` + `not_analysed` + `staying`, up to a cent of rounding for each.
- `transfer_total` and `both_sides.cost` are paid once, not every month. `transfer_total` leaves out Regions whose
  `transfer_status` is `not_priced` or `same_region`, and is null if none has a price. `both_sides.not_priced` counts what
  the cost leaves out.
- Sizes are strings in GB of 2^30 bytes. `unknown_sizes` counts what they leave out.
- `regions_left_out`: `not_in_file`, or `no_prices` (no price file). `source_regions` are those compared.
- `blockers`: most resources first, at most 500, each with at most 20 `resources`. `commitments`: first to end first, at
  most 500. `not_analysed_rows`: the 50 largest.
- `hourly_commitment` is USD an hour and keeps all its digits.
- `not_included` is what a move also needs and nothing here prices: `snapshots_and_images`, `network_components`,
  `data_transfer_at_the_target`, `requests`, `encryption_keys`, `changes_during_the_move`, `tools_and_downtime`,
  `licences`, and in the same Region `transfer_between_zones`, `object_copy_requests`, `shared_snapshots`,
  `encryption_again`. It has to be shown.
- The other codes and their meaning are in `docs/aws-move.md` and `core/aws_move.py`.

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

## Price sources

The cost comes from the customer's own bill (`aws-cost-explorer`). Savings and moves also use AWS list prices
(`aws-price-list`, `docs/aws-service-prices.md`). They are stored and returned only if every price file used is the real
one and not too old. Old prices never stop an assessment: only `savings` and `move` become null.

A result made before savings existed has null in all four fields except `savings_unavailable`, which is `older_result`.
