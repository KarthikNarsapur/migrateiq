# Azure to AWS assessment: API contract

An assessment made from the Azure collector's file (`azure-inventory-format.md`). The figures follow `azure-move.md`, the reasons for this
contract are in `azure-assessment-design.md`. It uses the existing calls, with the same sign-in, tenant rules, scan, statuses and errors.

| Call | For an Azure file |
|---|---|
| `POST /assessments/upload-url` | `{"file_name", "size", "content_type": "application/json", "source": "azure"}`. At most 20 MiB. `source` with another value or content type is a 400 |
| `POST /assessments/{id}/start` | `{"target_region": "ap-south-1"}`, one of the Regions of `core/service_prices`, or `{}` when one is stored |
| `GET /assessments/{id}` | When completed, the body below |
| `GET /assessments` | The row has `kind`: `azure_estate`. `servers_total` is the number of servers |
| `GET /assessments/{id}/report/{format}` | As for an AWS account assessment. Without the report it is a 404 |

- Each kind refuses the start bodies of the others with a 400. `{}` without a stored Region is a 400.
- The Region is stored at once, also when the answer is `PENDING`. Another one replaces it only while the assessment is not queued.
- The uploaded file is deleted after reading, so another Region needs a new upload.

## Completed body

Every field is always present. **Money is a string with two decimals, or null when it is not known, never zero instead.** AWS amounts are USD
a month. `today` is last month's cost in `currency`.

```json
{
  "status": "COMPLETED",
  "assessment_id": "…",
  "kind": "azure_estate",
  "reports": true,
  "azure": {
    "label": "Production",
    "collected_at": "2026-12-22T10:00:00Z",
    "target_region": "ap-south-1",
    "complete": false,
    "month": "2026-11",
    "subscriptions": [
      {"key": "s1", "name": "Main", "unread": ["databases"], "warnings": ["month_not_final"], "cost_status": "available"}
    ],
    "counts": {"servers": 1, "scale_sets": 0, "disks": 1, "databases": 0, "storage_accounts": 1},
    "cost": [
      {"currency": "INR", "total": "9120.00", "by_service": [{"name": "Virtual Machines", "amount": "8000.00"}]}
    ],
    "move": {
      "prices_as_of": "2026-12-22",
      "azure_prices_as_of": null,
      "totals": [
        {"currency": "INR", "total": "9120.00", "compared": "8000.00", "not_compared": "1000.00", "not_analysed": "120.00",
         "compared_share": "0.88"}
      ],
      "comparison": {
        "items": 1, "today_usd": "95.00", "low_confidence_usd": "95.00",
        "aws_on_demand": "70.00", "aws_savings_plan": "52.00",
        "saving_on_demand": "25.00", "saving_savings_plan": "43.00", "no_saving": null
      },
      "aws_on_demand": "82.00",
      "aws_savings_plan": "64.00",
      "without_aws_price": 0,
      "made_smaller": 0,
      "items": [
        {
          "kind": "servers", "id": "s1/web/web-1", "region": "centralindia",
          "resources": ["s1/web/web-1"], "resources_count": 1,
          "target": "m7i.large", "count": 1, "multi_az": false,
          "currency": "INR", "today": "8000.00", "today_usd": "95.00",
          "aws_on_demand": "70.00", "aws_savings_plan": "52.00",
          "reasons": [], "notes": ["short_history"], "confidence": "low"
        }
      ],
      "items_count": 3,
      "not_compared": [{"kind": "disks", "reason": "zone_copies", "items": 1}],
      "not_analysed": [{"currency": "INR", "category": "Bandwidth", "amount": "120.00"}],
      "data": {"disks_gb": "128.00", "databases_gb": "0.00", "blobs_gb": "12.00", "total_gb": "140.00", "unknown_sizes": 0},
      "not_priced": ["snapshots_and_images"]
    },
    "move_unavailable": null
  }
}
```

- `reports` is true when both reports can be downloaded.
- `complete` is false when a subscription has something in `unread`. `cost_status` and the codes of `unread` are those of the file format, the codes
  of `warnings` those of `core/azure_inventory.py`. `month` is null when no subscription has a cost.
- `cost` has one entry for each currency, by its code. `by_service` has at most 50 rows, largest first, and then one row `Other` with the rest added up. It is an empty list without cost.
- `kind`, `reasons`, `notes`, `no_saving` and `not_priced` hold the values of the enums in `core/azure_move.py`. `confidence` is `normal` or `low`.
- An item is compared exactly when `reasons` is empty. A saving below zero means that AWS costs more. With no saving to state, both are
  null and `no_saving` has the reason.
- `compared_share` is `compared` / (`compared` + `not_compared`), from 0 to 1 with two decimals and never rounded up, or null without an analysed cost.
  A refund never makes it higher.
- `items` is sorted by `today_usd`, highest first, then `today`, then `id` and `kind`. Items without a cost come last. The answer has at most 500, the CSV at most
  5,000. `items_count` is the full number. `resources` holds at most 20, `resources_count` the full number.
- `made_smaller` is the number of items with the note `made_smaller`: servers that get a smaller size than today because of their use. Show it beside the
  saving, with the rule. A result stored before this field existed has none.
- Items with several reasons count once for each in `not_compared`. Sorted by `items`, highest first.
- `cost_not_only_disk`, `faster_than_priced`, `unpriced_replicas`, `extended_support` and `today_can_have_bursting` were added later. A stored result is
  never calculated again: one made before that has none of these codes, and can still state a saving that has paid extras of Azure in it.
- `not_analysed` has at most 50 rows for each currency, and then one row `Other` with the rest added up.

### Without any cost in the file: an estimate

When no subscription in the file has a cost, the Azure side is Microsoft's public list prices (`azure-move.md`). Then:

- `azure_prices_as_of` is the date of those prices, such as `"2026-12-28"`. It is null when `today` is a real cost. A result stored before this field
  existed does not have it, which means the same as null.
- `month` is null, `cost` is empty, and no `cost_status` is `available`, as for every file without a cost.
- Every `today`, `today_usd`, `totals` and `comparison.today_usd` is then an estimate: list prices for a month of 730 hours, in USD. It is never
  what the customer pays, and must never be called today's cost, a bill, or last month.
- `totals` has one entry, in USD, or none without any Azure price. `not_analysed` is empty.
- The reason `no_azure_price` means that we have no list price that fits the item. The reasons that come from a bill do not occur: `no_cost`,
  `created_after_the_month_began`, `count_can_differ`, `price_far_below_cost`, `cost_not_only_blobs`, `cost_not_only_disk`, `faster_than_priced`,
  `unpriced_replicas` and `extended_support`. Nor do the notes `today_has_backups`, `today_has_requests` and `today_can_have_bursting`.
- `no_saving` can be `too_few_azure_prices`: fewer than 80 percent of the items that cost money have an Azure list price that fits.
- `azure_pricing_source` (`azure-retail-prices`) is at the top of the stored document, and is checked before every answer and report. A document with only one of
  the date and the source is refused, and so is one with totals but neither a `month` nor the date.

`move` is null with a code in `move_unavailable` in these cases. Everything else is then still right:

| Code | Meaning |
|---|---|
| `prices_unavailable` | AWS prices for the target Region are too old, unreadable or missing |
| `no_resources` | The file has no server, disk, database or storage account |
| `calculation_failed` | An error on our side. It is logged |

The stored document has the same `azure`, with up to 5,000 items, and at the top `assessment_id`, `kind`, `customer_presentable`, `pricing_source`
(`azure-cost-management`), and `advice_pricing_source` (`aws-price-list`) when `move` is not null. Both sources are checked before every answer and report.
