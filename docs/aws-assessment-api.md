# AWS account assessment: API contract

An assessment made from the collector's file (`docs/aws-inventory-format.md`) instead of a server list. It shows
what the customer has, what it costs, how to pay less (`savings`) and, when asked for, what a move costs (`move`). It
has a PDF and a CSV report, see "Reports".

The three existing calls are used, with the same sign-in, tenant rules, malware scan, statuses and errors.

| Call | Change |
|---|---|
| `POST /assessments/upload-url` | `content_type` may also be `application/json`, with a `.json` file name, up to 10 MiB |
| `POST /assessments/{id}/start` | For an `application/json` upload the body is `{}` or `{"move": {...}}`, see below. For the others `current_monthly_cost` and `region` stay required. The wrong body for the file type is a 400 |
| `GET /assessments/{id}` | When completed, the body below |
| `GET /assessments` | Every row also has `kind`: `servers`, `aws_account` or `azure_estate` (`docs/azure-assessment-api.md`) |
| `GET /assessments/{id}/report/{format}` | The same as for a server list, see "Reports". Without the report it is a 404 `not_found`, whatever the status, as for an unknown assessment |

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
- **The choices are stored at once, also when the answer is `PENDING`.** A later `{}` keeps them, so a page that was
  reloaded can start again without them. A stored move cannot be removed, only replaced.
- A later `move` replaces the stored one as a whole, but only while the answer is still `PENDING`. After `QUEUED` the work
  can begin at any moment, so no call changes the choices any more. The call then still answers with the current status.
- When two calls come at once, one of the moves is stored as a whole. If a `{}` queues the assessment first, there is no
  move. The result shows what was used in `aws.move`.
- **One upload gives one move.** The uploaded file is deleted after reading, so another target needs a new upload.

## Completed body

Every field is always present. **Money is a string with two decimals, or null when it is not known, never zero
instead.** Sums are made on exact values and rounded once.

```json
{
  "status": "COMPLETED",
  "assessment_id": "…",
  "kind": "aws_account",
  "reports": true,
  "aws": {
    "label": "Production",
    "collected_at": "2026-12-22T10:00:00Z",
    "complete": false,
    "unread": [{"region": "eu-north-1", "parts": ["databases"]}],
    "counts": {"servers": 1, "disks": 2, "databases": 0, "buckets": 3, "commitments": 0,
               "load_balancers": 1, "nat_gateways": 1, "addresses": 2, "snapshots": 40, "file_systems": 0},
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

- `reports` is true when both reports can be downloaded. It is false for a result made before reports existed, and
  when they could not be made. Offer the download only when it is true.
- `total` is before credits. `net_total` is after negotiated discounts and before credits, or null. `credits` is null when
  the bill lists none.
- `complete` is false when anything is in `unread`. It says nothing about cost: see `cost.status`, one of
  `available`, `not_enabled`, `denied`, `no_data`, `error`. When it is not `available`, every other field of `cost` is
  null, or an empty list.
- `by_service` and `by_region` are sorted by amount, largest first, at most 50 rows. Any others are added up in a
  last row named `Other`.
- `counts` has the five from `load_balancers` on only for an inventory file of version 3 or later. Missing means not known.
- `servers` holds at most 500, sorted by Region, then name, then id. `counts.servers` is the full number.
  CPU fields are null when there is no data.
- `kind` is absent for a server list assessment, whose body does not change.

## Savings

`aws.savings` is an object, or null with a code in `aws.savings_unavailable`:

| Code | Meaning |
|---|---|
| `prices_unavailable` | AWS prices are too old, unreadable, or missing for every Region in use |
| `no_resources` | The file has no resource with a Region |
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
- `resource.kind`: `server`, `disk`, `database`, `bucket`, `load_balancer` (its id is its name), `nat_gateway`, `address`,
  `snapshots_of_a_region` (no id), `file_system`, `account` (a Savings Plan; no Region or id) or
  `database_class` (a reservation; its id is class, engine, licence and deployment). `name` is for servers and file systems only.
- `current` and `proposed` are short names to show as they are, such as `gp3, 3000 IOPS, 128 MiB/s`.
- `upfront` is what is due at the start for all reservations of the row, or null.
- The CPU and memory fields are percentages. They are null for other kinds, and when not measured.
- `no_plan` says why no Savings Plan is in the total. It is null when there is one.
- `skipped` counts what is not judged, or only in part, by kind and reason. One resource can be there for two reasons. Its
  `resource_kind` is one of those kinds, but not `account`.
- `unmatched` is the part of the bill that we do not give to a resource. Load balancers, NAT gateways, addresses, snapshots and
  EFS stay in it, also when one of them has a suggestion, because the bill has only their sum. `rows` has the 50 largest, and `count` all. It is null with
  `list`.
- `regions_not_priced` are Regions with resources for which there is no price file.
- **Each entry of `limits`, and each of `notes`, has to be shown with the figures.** All codes are under "Codes".

These follow from the kind, and have no note:

- `smaller_size`, `newer_generation`, `graviton`: disk and network limits can be lower. For a database, check that the
  engine version supports the class. For `graviton`, test the software on ARM.
- `unattached_volume`, `disks_of_a_stopped_server`: a snapshot kept first has its own cost.
- `s3_infrequent_access`, `efs_infrequent_access`: only for data that is rarely read. Reading and moving it cost extra.
- `load_balancer_without_traffic`, `nat_gateway_without_traffic`: the saving is the hourly price only.
- `snapshots_of_deleted_disks`: they can be the only copy of that data, so each one has to be checked first.
- `savings_plan`, `reserved_database`: paid for the whole term, also when nothing uses it. They cover about 80 % of what
  runs all the time, after the other changes and existing commitments.

## Move

`aws.move` is null when no move was asked for, and `aws.move_unavailable` is then null too. Otherwise it is an object, or null
with `prices_unavailable`, `calculation_failed`, `result_too_large` (as above), `nothing_to_move` (no resources in the
source Regions) or `stored_move_not_valid` (the stored choices are no longer accepted, such as a Region that is gone).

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
  "estimate_unavailable": null,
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
            "file_systems_gb": "0.00", "total_gb": "312.50", "unknown_sizes": 0, "transfer_cost": "26.88", "transfer_status": "priced"}],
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
  `not_estimated` counts the others. **Its notes have to be shown with it.**
- `estimate` is null when those services carry less than 80 % of the real cost of all `services`: a figure for the rest would
  mislead. `estimate_unavailable` then has a code, and is null otherwise. A result made before this field existed has null
  too, also without an `estimate`. The list prices are there in any case.
- `bill` is null without a bill. `total` = every `real_today` + `not_analysed` + `staying`, up to a cent of rounding for each.
- `transfer_total` and `both_sides.cost` are paid once, not every month. `transfer_total` leaves out Regions whose
  `transfer_status` is `not_priced` or `same_region`, and is null if none has a price. `both_sides.not_priced` counts what
  the cost leaves out.
- Sizes are strings in GB of 2^30 bytes. `unknown_sizes` counts what they leave out.
- `regions_left_out`: `not_in_file`, or `no_prices` (no price file). `source_regions` are those compared.
- `blockers`: most resources first, at most 500, each with at most 20 `resources`. `commitments`: first to end first, at
  most 500. `not_analysed_rows`: the 50 largest.
- `hourly_commitment` is USD an hour and keeps all its digits.
- `not_included` is what a move also needs and nothing here prices. It has to be shown.
- `bill_warnings` can have `servers_by_payment_exceeds_lines`: AWS changed the bill during the read.

## Reports

The worker makes a PDF and a CSV when the assessment completes, from the same stored result
(`core/account_report.py`). They have the same place, names, encryption, lifetime, deletion and download link as those
of a server list (`docs/reports.md`).

- Codes become sentences, the same as on the page (`core/account_words.py`). Tests fail when a code has no
  sentence, or when the page has other words.
- An amount that is not known reads `Not known` or `Not priced`, never 0. This is also so for a size, and a one-time
  cost, of 0 in the result when something behind it was not read (`unread`) or has no size. If only a part is
  missing, the amount stays and a note says so.
- Totals say whether they are before or after negotiated discounts.
- The part of the bill that the move does not compare is named with its amount next to the estimate, as on the page.
- **Rule 13.** No report is made unless the bill is the customer's own, and the prices for savings and a move come
  from the AWS Price List.
- **When a report fails**, the assessment is still completed, with `reports: false`. This includes a full time budget
  and an error in S3. It is logged as `report_build_failed` with the type of the error only. It is not tried again,
  because the uploaded file is deleted. A new upload makes a new one.

**PDF:** summary with its warnings, suggestions, options (outside the total), what was not analysed, the move by service,
blockers, data and one-time cost, commitments, the rest of the bill, what is not included, cost by service and the
counts. A table has at most 50 rows, largest first where they have an amount, and says how many are left out. Cost by service
has them all, at most 51. The PDF
has only Western European letters: others are shown as `?`, and very long names are cut.

**CSV:** one table with a header in its first row, for the filter of a spreadsheet. It has every row of the result, up to
the limits above. A row named `More rows` says how many the result leaves out. **Filter on `Section` first:** the same money
is in several sections, so a sum over the whole column means nothing.

| Column | Content |
|---|---|
| `Section` | `Report`, `Summary`, `What to know`, `Suggestion`, `Option, not in the total`, `No Savings Plan in the total`, `Not decided`, `Cost not analysed, by reason`, `Cost not analysed, by service`, `Move by service, estimate`, `Move by service, AWS list prices`, `Cannot move as it is`, `Data to move`, `Data to move, total`, `One-time cost`, `Commitment that may not move`, `The bill and the move`, `Not compared for the move, by service`, `Also needed for the move, not in any figure`, `Single items of the move`, `Cost by service`, `Cost by Region`, `What is in the account`, `Server` |
| `Item`, `ID` | The name of the resource, service or figure, and its ID. For a blocker, up to 20 IDs |
| `Region` | Code of the Region. For the move in `Summary`, the target |
| `Kind`, `Detail` | What sort of thing or change it is, and today's and the new type |
| `Count` | How many resources the row is about |
| `Size (GB)` | GB of 2^30 bytes, or `Not known` |
| `Today`, `After`, `Saving (USD a month)` | Without thousands separators. For the move, `After` is at the target |
| `Paid once (USD)` | Not every month |
| `Confidence`, `Notes` | The reason and everything to check |

A cell that a spreadsheet could read as a formula begins with a single quote (`'`). This is also so for negative amounts, such as
credits.

## Codes

Each list is complete, in the order of its enum in `backend/src/migrateiq/core`. A test fails when they differ.

### `savings.basis` (`aws_costs.Basis`)

| Code | Meaning |
|---|---|
| `bill` | From the customer's own bill |
| `list` | Estimated from AWS list prices |

### `savings.limits` (`aws_costs.Limit`)

| Code | Meaning |
|---|---|
| `estimated_from_list_prices` | There is no bill |
| `shared_commitments_not_visible` | Commitments of other accounts are not in the file |
| `discounts_not_in_the_costs` | The bill has discounts apart, so the costs are before discounts |
| `bill_changed_while_it_was_read` | AWS changed the bill during the read. Parts may not fit together |
| `how_servers_were_paid_for_is_not_known` | The bill has no list of payments, so this is a guess from the price |
| `commitments_not_read_so_none_is_suggested_and_savings_may_be_too_high` | In at least one Region |
| `monthly_totals_do_not_show_the_hours_of_use` | The hours of the day are not known |
| `hours_of_part_time_servers_of_one_type_are_shared_out` | Their hours are split in proportion |
| `a_new_resource_may_have_replaced_a_deleted_one` | It may have got the cost of the old one |
| `savings_assume_the_new_type_gets_the_same_discount` | As today's type |
| `some_servers_have_no_cost_in_the_bill` | They are new since the billed month. Their cost and savings are not in the figures |
| `some_disks_or_databases_have_no_full_month_in_the_bill` | They existed for less than 80 % of the billed month, or the bill has far too little for the disks there now. `today` does not have their full cost |
| `a_savings_plan_up_to_2_percent_unused_counts_as_used_up` | An existing plan is nearly used up |

### `savings.unmatched`: `reason` (`aws_costs.Reason`)

| Code | Meaning |
|---|---|
| `other_service` | Cost shown, savings not analysed |
| `unknown_usage` | A kind of usage that is not analysed, such as requests |
| `checked_only_for_what_is_not_used` | Load balancers, NAT gateways, addresses, snapshots and EFS. Not for a file before version 3 |
| `data_transfer_to_the_internet` | |
| `data_transfer_to_other_regions` | |
| `data_transfer_between_zones` | |
| `commitment_fee` | The unused part of a commitment |
| `no_resource` | Deleted, stopped or restarted since, or in a Region that was not read |
| `cannot_split` | The resources differ, and the file cannot tell them apart |

### `savings.suggestions` and `savings.options`: `kind` (`aws_optimise.Kind`)

| Code | Meaning |
|---|---|
| `smaller_size` | A smaller server or database |
| `newer_generation` | A newer, cheaper type with at least the same vCPU and memory |
| `graviton` | A type with an ARM processor |
| `gp2_to_gp3` | A `gp3` disk with the same IOPS and throughput |
| `unattached_volume` | A disk attached to nothing |
| `disks_of_a_stopped_server` | The server is stopped and its disks still cost |
| `s3_infrequent_access` | S3 Standard to Standard-IA |
| `load_balancer_without_traffic` | Zero bytes in 14 days |
| `nat_gateway_without_traffic` | Zero bytes in 14 days, with at least 168 hours of data |
| `unattached_address` | An Elastic IP address attached to nothing |
| `address_of_a_stopped_server` | An Elastic IP address on a stopped server. Always an option |
| `snapshots_of_deleted_disks` | Older than 90 days, and the disk is gone. Always an option |
| `efs_infrequent_access` | EFS Standard to Infrequent Access. Always an option |
| `savings_plan` | A Compute Savings Plan for servers |
| `reserved_database` | Reserved Instances for databases |

### `confidence` (`aws_optimise.Confidence`)

| Code | Meaning |
|---|---|
| `high` | Little can change it |
| `medium` | Based on two weeks of use and monthly totals |
| `low` | An option, or little is known |

### `savings.skipped`: `reason` (`aws_optimise.SkipReason`)

| Code | Meaning |
|---|---|
| `not_priced_or_not_in_the_bill` | Its cost is not known |
| `no_list_price` | We have no price for it |
| `a_commitment_may_already_pay` | So no saving is claimed |
| `spot` | A Spot server |
| `scheduled_or_capacity_block` | Bought for a fixed time |
| `dedicated_hardware` | Dedicated tenancy or host |
| `special_hardware` | Such as GPUs or local disks. No other type is suggested |
| `not_enough_traffic_history` | A load balancer or NAT gateway younger than 14 days, or with too little data |
| `not_enough_cpu_history` | Less than a week. A newer type of the same size can still be suggested |
| `hours_it_ran_last_month_not_known` | Changes are options outside the total |
| `not_shown_to_run_all_the_time_so_no_reservation` | A database, or a class of databases |
| `no_reservation_is_sold` | AWS sells none for this class of databases, or we have no price |
| `a_reservation_would_not_be_cheaper` | For this class of databases |

### `savings.suggestions` and `savings.options`: `notes` (`aws_optimise.SuggestionNote`)

| Code | Meaning |
|---|---|
| `too_small_for_the_highest_peak` | Work such as a nightly job would take longer |
| `memory_not_reduced` | Memory was not measured, or is needed |
| `half_core_vcpus` | A vCPU of the new type is half a core, not a full one |
| `needs_todays_discount` | Saves only if today's discount also applies to the new type |
| `hours_not_known` | The file does not show how long it ran, so its cost here can be too high |
| `hours_shared` | The bill has the hours of several part-time servers together |
| `existing_plan_may_already_pay` | A Savings Plan is not used up |
| `an_existing_plan_may_move_to_another_server` | With the new type the plan may pay for other servers, and the discounts differ, so the total can fall less |
| `instead_of_1_year` | Replaces the 1-year commitment. Never add the two |
| `a_new_server_may_use_the_plan` | A server without a cost in the bill may use the plan first, and what it costs is not known |
| `a_server_with_a_commitment_may_use_the_plan` | The commitment may cover it only in part, and what the rest costs is not known |
| `at_list_price_because_the_bill_has_no_full_month` | Disks, load balancers, NAT gateways and addresses. All or a part of the amounts is AWS's list price for a month, not from the bill, and is not in `savings.today` |
| `its_public_addresses_are_freed_too` | Their saving is not in the figure |
| `at_most` | The saving is a limit, not an estimate |
| `aws_only_estimates_its_traffic` | Classic load balancers |
| `at_list_price_because_the_bill_has_an_unexpected_price` | The bill is too far from the list price to use. Not in `savings.today` |

### `savings.no_plan` (`aws_optimise.NoPlan`)

| Code | Meaning |
|---|---|
| `commitments_not_read` | In at least one Region |
| `an_existing_plan_is_not_used_up` | A second one would be a mistake |
| `no_server_with_on_demand_cost` | That we can price |
| `no_server_ran_all_month` | A plan is paid for every hour |
| `existing_commitments_cover_unknown_hours` | The bill does not say in which hours the rest is on demand |
| `a_server_that_is_not_in_the_bill_may_use_the_plan` | The plan is in `options` |
| `a_server_that_a_commitment_may_cover_may_use_the_plan` | It may be covered only in part, and its price on demand is not known. The plan is in `options` |
| `a_plan_would_not_be_cheaper` | It costs as much as today, or more |

### `move.services`, `move.not_priced` and `move.item_notes`: `service` (`aws_move.Service`)

| Code | Meaning |
|---|---|
| `servers` | EC2 |
| `disks` | EBS |
| `databases` | RDS and Aurora |
| `buckets` | S3 |
| `load_balancers` | From the bill, by usage type. So are all below |
| `nat_gateways` | |
| `addresses` | Public IPv4 |
| `snapshots` | EBS |
| `file_systems` | EFS |
| `data_transfer` | To the internet and between zones |

### `move.not_priced`: `reason` (`aws_move.Reason`)

| Code | Meaning |
|---|---|
| `today_not_priced` | No usable price in the source Region |
| `target_not_priced` | No usable price at the target. It may well be sold there |
| `not_offered` | Not in the price list of the target Region: see `blockers` |
| `spot` | A Spot server |
| `other_lifecycle` | Bought for a fixed time |
| `tenancy` | Dedicated tenancy or host |
| `serverless` | Aurora Serverless |
| `size_unknown` | The file does not say how large it is |
| `not_measured` | A bucket with no size and no object count. It may be empty |
| `cluster_not_in_file` | The database is priced with a cluster that is not in the file |

### `move.item_notes`: `note` (`aws_move.Note`)

| Code | Meaning |
|---|---|
| `stopped` | Nothing to pay for the server itself |
| `deleted` | Nothing to pay |
| `empty` | An empty bucket |
| `priced_with_cluster` | The price is on the cluster |
| `requests_not_included` | The price has no disk requests |
| `performance_not_included` | The price has no extra IOPS or throughput |
| `cluster_not_in_file` | Aurora: the storage is in no price |
| `dearest_kind` | The bill does not say which kind it is. The highest price of those it can be is taken |

### `move.blockers`: `kind` (`aws_move.BlockerKind`)

| Code | Meaning |
|---|---|
| `server_type` | `detail` is the operating system code |
| `database_class` | `detail` is the engine and deployment |
| `disk_type` | EBS |
| `database_storage` | `detail` is the engine and deployment |
| `storage_class` | S3 |

### `move.blockers`: `notes` (`aws_move.BlockerNote`)

| Code | Meaning |
|---|---|
| `engine_version_not_checked` | The alternative may need a newer engine version |

### `estimate.notes` and `estimate_notes` (`aws_move.EstimateNote`)

| Code | Meaning |
|---|---|
| `discount_may_not_move` | A commitment stays behind, so the estimate can be too low |
| `unknown_discount_may_not_move` | The real cost is clearly below list price, and the file does not explain it |
| `commitments_unread` | There may be a commitment that stays behind |

### `estimate_gap` (`aws_move.EstimateGap`)

| Code | Meaning |
|---|---|
| `no_bill` | There is no bill |
| `part_unread` | This service could not be read in full |
| `no_real_cost` | The bill has no cost for it |
| `nothing_to_compare` | Nothing of it is there now, or nothing that costs something has a price on both sides |
| `all_stopped` | All of it is stopped now, so there is nothing to pay on either side and no ratio of prices |
| `size_unknown` | Something without a price can be of any size |
| `share_too_small` | Too little of it has a price on both sides |
| `bill_far_from_list` | The real cost is far from the list prices of the same things |

### `estimate_unavailable` (`aws_move.NoEstimate`)

| Code | Meaning |
|---|---|
| `no_bill` | There is no bill |
| `no_real_cost` | The bill has no cost for the services compared |
| `share_too_small` | The services with an estimate carry less than 80 % of the real cost |

### `transfer_status` (`aws_move.TransferStatus`)

| Code | Meaning |
|---|---|
| `priced` | `transfer_cost` is there |
| `not_priced` | We have no price, or no size |
| `same_region` | No charge for transfer between Regions |

### `tied_to` (`aws_move.TiedTo`)

| Code | Meaning |
|---|---|
| `region` | It does not follow to another Region |
| `account` | It stays with the old account, unless sharing is on in the organisation |

### `move.not_included` (`aws_move.NotIncluded`)

| Code | Meaning |
|---|---|
| `snapshots_and_images` | Also backups, and the temporary copies a move makes |
| `network_components` | Load balancers, NAT gateways, public IP addresses, VPN and Direct Connect |
| `data_transfer_at_the_target` | To the internet, between zones and to other Regions |
| `requests` | S3 and disk requests, retrieval from archive classes and early deletion |
| `encryption_keys` | And copying data that is encrypted with them |
| `changes_during_the_move` | They are transferred again |
| `tools_and_downtime` | Also testing and people's time |
| `licences` | And AWS Marketplace subscriptions, which can be tied to an account |
| `backups_and_temporary_copies` | Instead of `snapshots_and_images` when the bill has a cost for snapshots |
| `other_network_components` | Instead of `network_components` when the bill has a cost for one of the first three |
| `transfer_to_other_regions` | Instead of `data_transfer_at_the_target` when the bill has a cost for the other two |
| `transfer_between_zones` | Same Region only: when servers or databases copy data directly |
| `object_copy_requests` | Same Region only: S3 requests for the new account |
| `shared_snapshots` | Same Region only: and their storage while both exist |
| `encryption_again` | Same Region only: with a key of the new account |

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
