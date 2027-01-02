# Google Cloud to AWS assessment: API contract

An assessment made from the Google Cloud collector's file (`gcp-inventory-format.md`). The figures follow `gcp-move.md`. It works like the Azure one
(`azure-assessment-api.md`): the same calls, sign-in, tenant rules, scan, statuses and errors. **What differs from Azure is marked "New".**

| Call | For a Google Cloud file |
|---|---|
| `POST /assessments/upload-url` | `{"file_name", "size", "content_type": "application/json", "source": "gcp"}`. At most 20 MiB. `source` with another content type, or with a value that is not `azure` or `gcp`, is a 400 |
| `POST /assessments/{id}/start` | `{"target_region": "ap-south-1"}`, one of the Regions of `core/service_prices`, or `{}` when one is stored |
| `GET /assessments/{id}` | When completed, the body below |
| `GET /assessments` | The row has `kind`: `gcp_estate`. `servers_total` is the number of servers |
| `GET /assessments/{id}/report/{format}` | `pdf` or `csv`. Without the report it is a 404 |

- Each kind refuses the start bodies of the others with a 400. `{}` without a stored Region is a 400.
- The Region is stored at once, also when the answer is `PENDING`. Another one replaces it only while the assessment is not queued.
- The uploaded file is deleted after reading, so another Region needs a new upload.
- A file of another kind, such as an Azure file sent as `gcp`, ends as `{"status": "INVALID", "errors": ["file:…"]}`. The codes are those of `core/gcp_inventory.py`.

## Completed body

Every field is always present. **Money is a string with two decimals, or null when it is not known, never zero instead.** AWS amounts are USD
a month. `today` is last month's cost in `currency`. All words are codes, except the names that come from the file.

```json
{
  "status": "COMPLETED",
  "assessment_id": "3f0c1f5e-6f0e-4a53-9f0f-2f6f4c1f7a10",
  "kind": "gcp_estate",
  "reports": true,
  "gcp": {
    "label": "Production",
    "collected_at": "2026-12-28T10:00:00Z",
    "target_region": "ap-south-1",
    "complete": false,
    "month": "2026-11",
    "projects": [
      {"key": "p1", "name": "Web shop", "billing_account": "b1", "unread": ["spanner_instances"]}
    ],
    "billing_accounts": [
      {"key": "b1", "cost_status": "available", "warnings": ["unknown_credit"], "other_projects": true}
    ],
    "counts": {
      "servers": 1, "disks": 1, "sql_instances": 0, "alloydb_clusters": 0, "alloydb_instances": 0,
      "spanner_instances": 0, "buckets": 1, "commitments": 1, "node_groups": 0
    },
    "cost": [
      {
        "currency": "INR",
        "total": "21400.00",
        "by_service": [
          {"name": "Compute Engine", "amount": "17900.00"},
          {"name": "Cloud Storage", "amount": "3000.00"},
          {"name": "Cloud Run", "amount": "500.00"}
        ],
        "not_in_total": [
          {"code": "one_time_credits", "amount": "-1000.00"},
          {"code": "tax", "amount": "3672.00"}
        ]
      }
    ],
    "move": {
      "prices_as_of": "2026-12-22",
      "gcp_prices_as_of": null,
      "totals": [
        {"currency": "INR", "total": "21400.00", "compared": "16000.00", "not_compared": "4000.00", "not_analysed": "1400.00",
         "compared_share": "0.80"}
      ],
      "comparison": {
        "items": 1, "today_usd": "188.24", "low_confidence_usd": "188.24",
        "aws_on_demand": "153.00", "aws_savings_plan": "110.00",
        "saving_on_demand": "35.24", "saving_savings_plan": "78.24", "no_saving": null
      },
      "commitments": [
        {
          "id": "p1/asia-south1/n2-three-years", "region": "asia-south1", "state": "active",
          "category": "machine", "type": "GENERAL_PURPOSE_N2", "months": 36,
          "vcpus": 4, "memory_gib": 16.0, "gpus": 0, "local_ssd_gib": 0, "licences": 0,
          "auto_renew": false, "ends_at": "2028-03-01T08:00:00Z"
        }
      ],
      "spend_based_commitments": false,
      "aws_on_demand": "164.62",
      "aws_savings_plan": "121.62",
      "without_aws_price": 0,
      "made_smaller": 0,
      "items": [
        {
          "kind": "servers", "id": "p1/asia-south1-a/web-1", "region": "asia-south1",
          "resources": ["p1/asia-south1-a/web-1"], "resources_count": 1,
          "target": "m7i.xlarge", "count": 1, "multi_az": false,
          "currency": "INR", "today": "16000.00", "today_usd": "188.24",
          "aws_on_demand": "153.00", "aws_savings_plan": "110.00",
          "reasons": [], "notes": ["commitment_fee_spread"], "confidence": "low"
        },
        {
          "kind": "buckets", "id": "p1/asia/images", "region": "asia",
          "resources": ["p1/asia/images"], "resources_count": 1,
          "target": null, "count": 1, "multi_az": false,
          "currency": "INR", "today": "3000.00", "today_usd": "35.29",
          "aws_on_demand": "2.50", "aws_savings_plan": null,
          "reasons": ["price_far_below_cost", "second_region"], "notes": [], "confidence": "normal"
        },
        {
          "kind": "disks", "id": "p1/asia-south1/data", "region": "asia-south1",
          "resources": ["p1/asia-south1/data"], "resources_count": 1,
          "target": "gp3", "count": 1, "multi_az": false,
          "currency": "INR", "today": "1000.00", "today_usd": "11.76",
          "aws_on_demand": "9.12", "aws_savings_plan": null,
          "reasons": ["zone_copies"], "notes": ["speed_from_size"], "confidence": "normal"
        }
      ],
      "items_count": 3,
      "not_compared": [
        {"kind": "buckets", "reason": "price_far_below_cost", "items": 1},
        {"kind": "buckets", "reason": "second_region", "items": 1},
        {"kind": "disks", "reason": "zone_copies", "items": 1}
      ],
      "not_analysed": [{"currency": "INR", "category": "Cloud Run", "amount": "500.00"}],
      "other_costs": [{"currency": "INR", "code": "commitment_fees_unused", "amount": "900.00"}],
      "counted": [{"service": "Cloud Run", "count": 3}],
      "data": {"disks_gb": "100.00", "databases_gb": "0.00", "buckets_gb": "100.00", "total_gb": "200.00", "unknown_sizes": 0},
      "not_priced": ["snapshots_and_images", "both_sides_at_the_same_time", "data_out_of_google"]
    },
    "move_unavailable": null
  }
}
```

### Projects and bills (New)

In Google Cloud a project has a name and resources, and a billing account has the bill. So they are two lists.

- `projects[].billing_account` is the key of its billing account, or null when it could not be read. `unread` has the parts of `gcp-inventory-format.md`.
- `complete` is false when a project has something in `unread`.
- `billing_accounts[].cost_status` is the `status` of the file: `available`, `standard_only` (a total, but no cost of single resources), `no_export`, `no_data`, `denied`,
  `not_asked`, `error`. Only the first two have a cost. `warnings`: `month_incomplete`, `month_not_final`, `unknown_credit`, `no_usd`, `late_costs_missing`, `small_costs_merged`.
- `other_projects` is true when the bill also has costs of projects that are not in this file. They are in no figure here. Null without a cost.
- `month` is null when no billing account has a cost.
- `counts` has every list of the file by its name. An item stands for an AlloyDB cluster with its instances, and a commitment is no item.

### Today's cost (New)

`cost` has one entry for each currency, by its code, and is an empty list without a bill.

- `total` is what the month really cost: use and commitment fees, after all lasting discounts. **Tax is not in it, and one-time credits are not taken off.** `by_service` adds up to it:
  at most 50 rows, largest first, and then one row `Other` with the rest added up. `Unassigned` is what the bill gives no service for.
- `not_in_total` has what the bill has besides, only when it is not zero: `one_time_credits` (normally below zero), `tax`, `earlier_month`, `adjustment`, `rounding`, `other`, always in this order.
  `total` and these are together the bill of the projects in the file.

### The move

- `prices_as_of` is the date of the AWS prices.
- `totals[].total` is the `total` of `cost` in the same currency, and always `compared` + `not_compared` + `not_analysed`.
- **New:** `not_analysed` is what is no item, by the name of Google's service, and `other_costs` the same by code: `commitment_fees_unused`, `commitment_fees_not_assigned`, `discounts_not_assigned`,
  `no_price_item`. The two lists together are `totals[].not_analysed`, apart from cents. `not_analysed` has at most 50 rows for each currency, and then `Other`.
- **New:** `commitments` are the resource-based ones that still run or will begin, the first to end first. The customer pays them until `ends_at`, also after a move, and the saving does not take that off:
  **show them beside the saving**. `months` and `ends_at` can be null. `state` is `active`, `not_yet_active` or `creating`. `category` is `machine`, `licence` or `unknown`. `spend_based_commitments` is true when the bill has fees of the other form, whose end date
  nobody can read from the file.
- **New:** `made_smaller` is the number of items with the note `made_smaller`: servers that get a smaller size than today because of their use. **Show it beside the saving**, with the rule, and beside a
  saving also that the bill does not show sizes.
- **New:** `counted` is what only the bill names, by service, with the number of resources: at most 50 rows, largest first, and then `Other`.
- `kind`, `reasons`, `notes`, `no_saving` and `not_priced` hold the values of the enums in `core/gcp_move.py`. The kinds of items are `servers`, `disks`, `sql_instances`, `alloydb_clusters`, `spanner_instances`,
  `buckets`, `node_groups`. `confidence` is `normal` or `low`.
- An item is compared exactly when `reasons` is empty. A saving below zero means that AWS costs more. With no saving to state, both are null and `no_saving` has the reason. **New** are
  `no_bill`, `bill_without_resources` and `bill_incomplete`.
- `region` of an item is its place in Google: for Spanner the configuration, such as `regional-asia-south1`, and for a bucket the location, such as `asia`.
- `compared_share` is `compared` divided by `compared` + `not_compared` + the `commitment_fees_not_assigned` of the currency, because those fees belong to items that we cannot name. Below 0.80, `no_saving` is
  `share_too_small`.
- The order and the limits of `items` (500 here, 5,000 in the CSV), `resources` (20) and `not_compared` are as for Azure.
- `data` is an upper estimate of the data to move for one copy. Google can charge for sending it out. It waives that only for a customer who leaves, on request.

`move` is null with a code in `move_unavailable` in these cases. Everything else is then still right:

| Code | Meaning |
|---|---|
| `prices_unavailable` | AWS prices for the target Region are too old, unreadable or missing |
| `no_resources` | The file has no item of any kind |
| `calculation_failed` | An error on our side. It is logged |

### Without a usable bill

There are then sizes and AWS prices, every `today` is null or not of a full month, and there is no saving. The estimate at Google's list prices is stage 4 of `phase-3-plan.md` and does not exist yet.
`gcp_prices_as_of` is its place: always null now. A stored result with a date there is refused with a 503, until there is a source of prices to check it against.

## Stored document

The same `gcp`, with up to 5,000 items, and at the top `assessment_id`, `kind`, `customer_presentable`, `pricing_source` (`gcp-billing-export`), and `advice_pricing_source` (`aws-price-list`) when
`move` is not null. Before every answer and report they are checked, as are the dates: a move without `prices_as_of`, or with totals but without the `month` of a bill, is refused with a 503.
