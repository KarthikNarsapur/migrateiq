# AWS cost optimisation: how it is calculated

The approved rules are in `docs/phase-1-plan.md`, sections 3 and 4. The code is pure calculation and nothing calls
it yet:

- `core/aws_costs.py`: `compute_costs(inventory, prices)` gives the monthly cost of each resource. Amounts are exact.
- `core/aws_optimise.py`: `find_savings(inventory, costs, prices)` gives the suggestions, rounded to cents.

`prices` maps each Region to its file from `load_service_prices`. If `customer_presentable` is false, the result must
not be shown (`CLAUDE.md`, rule 13).

## Cost of each resource

**With a bill** (the last full month, after the customer's discounts when every line has that amount):

- Each line belongs to a Region, a service and a usage type. The names are in tables at the top of `aws_costs.py`.
- It is shared over the resources that match it now: disks and buckets by size, extra IOPS and throughput by amount,
  databases by hours and, for different engines in one class, by list price.
- Server hours are first split by operating system and by how they were paid for. A server that has run since before the
  month gets the whole month. Hours left over go to servers started during or after it, at most one month each.
- What is left is **unmatched**, with a reason: another service, an unknown usage type, a commitment fee, no resource
  (deleted, stopped or restarted), or cannot be split. Resources and unmatched parts add up to the bill exactly.

**Without a bill:** list prices, 730 hours a month, marked as estimated. Every confidence is one level lower.

`None` means "not priced" or "not in the bill", never zero. Credits have their own field and are never taken off.

## Suggestions

| Suggestion | In the main total | Confidence |
|---|---|---|
| Smaller server or database, or a newer, cheaper type | Yes, one for each resource | Medium |
| `gp2` to `gp3` | Yes | High |
| Volume attached to nothing | Yes | Medium |
| Compute Savings Plan, 1 year, no upfront | Yes, one for the account | Medium |
| Compute Savings Plan, 3 years, no upfront | No, instead of the 1-year one | Low |
| Graviton | No, instead of the main suggestion | Low |
| Disks of a stopped server | No: we do not know why it is stopped | Low |
| S3 Standard to Standard-IA | No: we do not know how often it is read | Low |

- The saving is **what the customer pays, times the ratio of two list prices**, so their discount stays in.
- A server that did not run all month, or whose highest peak would not fit in the new size, has low confidence.
- `gp3` gets the IOPS and throughput that the `gp2` volume can reach, bursts included: at least 3,000 IOPS, and 128 MiB/s
  up to 170 GiB or 250 MiB/s above.
- Servers and databases that are not judged are listed in `skipped` with a reason.

**Commitments**

- Only on-demand hours can be saved. After a change, hours that a reservation covered are counted as bought on demand
  again. Savings Plan hours follow the server only if all visible plans are Compute plans.
- A plan or reservation that the bill does not show as used is assumed to pay for on-demand hours from now on.
- The bill does not say how a database was paid for. If it cost less than 98 % of the list price, or if there is a
  reservation for its family or a database plan, no saving is claimed.
- Without a bill, any commitment that may apply, or commitments that could not be read, stop the saving.
- The Savings Plan is worked out on what the other suggestions in the total leave over, only for servers that ran all
  month, and only where its rate is below what the customer pays.

## Constants

| Constant | Value | Why |
|---|---|---|
| `MIN_HISTORY_HOURS` | 168 | One full week: working days and a weekend |
| `CPU_TARGET_PCT` | 70 % | The 95th percentile of the hourly peaks must stay below this after the change |
| `MEMORY_TARGET_PCT` | 80 % | Of the highest use, because running out of memory stops programs |
| `MIN_SIZE_SHARE` | 25 % | At most two sizes down on two weeks of data |
| `MIN_SAVING_SHARE` | 5 % | Less is not worth a restart |
| `COMMITMENT_SHARE` | 80 % | A commitment cannot be undone. This leaves room for the options and later changes |
| `MIN_GENERATION` | 5 | AWS still calls `m4` and `t2` current, so its flag is not enough. Both must agree |
| `MIN_BUCKET_BYTES`, `MIN_OBJECT_BYTES` | 100 GiB, 128 KiB | Standard-IA bills at least 128 KiB for each object |
| `NEARLY` | 98 % | Differences below 2 % between two sources are rounding |

A burstable type (`t3`) is suggested only for a server that is burstable already, and only if its average CPU use stays
below the baseline, because CPU credits cost extra. Such a server also keeps its number of vCPUs: its CPU may have been
held down, so its use says too little.

## Known limits

- Only plain `c`, `m`, `r` and `t` types are judged. Types with local disks, more network, GPUs or `flex` are not.
- A new type can be from another processor maker (`m5` to `m6a`). Network and disk speed limits are not compared.
- Suggestions do not check Auto Scaling groups, or which database class an engine version supports. The text says so
  for databases.
- An unattached volume's saving does not take off the cost of a snapshot kept first.
- Not included: Reserved Instance advice, Aurora Serverless, RDS storage advice, extra IOPS of RDS `gp3`, backups,
  snapshots and S3 requests. Their cost is in the unmatched part.
- Commitments shared from another account are not visible. A plan that also pays for Lambda, Fargate or other accounts
  looks partly unused here, so the savings shown are too low.
- A server in a Local Zone is not told apart from one in the Region.

## To check with a real account

No real Cost Explorer file has been seen yet. Until then a wrong name makes a cost unmatched, not wrong.

1. The service names, usage types and Region prefixes in the tables of `aws_costs.py`.
2. The purchase types (`On Demand Instances`, `Savings Plans`, `Spot Instances`, `... Reserved Instances`), and that the
   operation has the same form as the server's `UsageOperation`.
3. The unit of `EBS:VolumeP-Throughput.gp3`: GiB/s-month is assumed, from the price list.
4. The hours of `Savings Plans` rows: that the negation records do not add hours or cost.
5. That `HeavyUsage` holds only the unused part of a reservation in amortized costs.
6. That the total for one known server, disk, database and bucket is close to its real cost.
