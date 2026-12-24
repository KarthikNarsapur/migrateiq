# Moving AWS to another Region or account

`backend/src/migrateiq/core/aws_move.py` compares what a customer runs today with the same things at the
target. It is a pure calculation: `plan_move(inventory, prices, choices)` returns a `MovePlan`. `services/aws_advice.py`
calls it, and `docs/aws-assessment-api.md` has the result. Why it exists: `docs/phase-1-plan.md`, section 5.

- `inventory`: the file of `docs/aws-inventory-format.md`, already read.
- `prices`: the price files (`docs/aws-service-prices.md`) of the target and of every source Region with something in it.
- `choices`: the source Regions, the target Region, same or other account, and the days of running both sides.

## Rules

**Prices**

- **No price is never zero.** An item without a price has a reason. Zero is used only when there is nothing to pay:
  a stopped server, a deleted disk, an empty bucket, or a server that is priced with its cluster.
- Totals compare only items with a price on both sides. The others are counted beside the total.
- List prices are on demand, for a month of 730 hours. Amounts are rounded once, at the end, so a total can differ by
  a cent from the sum of its lines.
- S3 tiers count all storage of a Region together, and each bucket gets its share. At the target, the buckets
  of all source Regions count together. Buckets that are already there are not counted, which can make the
  target a little too high.
- A Multi-AZ cluster is priced once, on the cluster. Aurora has its servers on the instances and its storage on the
  cluster.

**The real bill**

- AWS gives the real cost per service, not per resource. The estimate at the target is the real cost times the ratio
  of the two list prices, for each service and source Region. **It is always an estimate.** It assumes the
  same discounts at the target. If a server or database commitment stays behind, or was not read, the estimate carries a
  note, and a page must show the two together.
- There is no estimate when too little has both prices, when something without a price has no known size, or when the
  real cost is far from the list prices of the same things. The reason is given. When all servers are stopped, that is the
  reason (`STOPPED`): they have a price of zero on both sides, and no ratio.
- **The estimate for the whole move** adds up the services that have one. It is given only if these carry at least
  `MIN_PRICED_SHARE` of the real cost of all services compared. Otherwise there is a reason (`no_estimate`), because the
  sum of a few small services would look like the cost of the move.
- **Load balancers, NAT gateways, addresses, snapshots, EFS and data transfer** are priced from the bill, not from the list of
  resources: the billed usage at the list prices of both Regions, for each usage type. They need a file of version 3.
  - A usage type that can be several kinds, such as the hours of a load balancer, gets the highest price of the kinds that are in the
    file, and a note (`DEAREST_KIND`). It is not a limit: AWS can sell a dearer kind that we do not know (`docs/aws-service-prices.md`).
  - If the bill is not between 0.2 and 1.25 of our list price, the usage has no price, and its service gets no estimate. What was free
    is left out: it has no part in the ratio.
  - Data transfer to other Regions has no price. It is not analysed.
- Of the rest, only usage that we price is carried over: server hours, disk size and performance, database hours and storage, and
  S3 storage. All other cost, also inside EC2, RDS and S3, is listed as not analysed.
- Real cost + not analysed + Regions that stay = the total of the bill. Nothing is dropped.
- Net cost (after discounts) is used if every line has it. Credits, refunds and taxes are apart.

**Blockers**

- "Not offered" means: the source Region has it, the target Region's price list does not, and our price file does
  not name a problem with it. A price that we left out (two prices, or a licence billed apart) is "not
  priced", and is not a blocker. The price list is our only source. AWS can list a type that is sold out, or sell it in only
  some zones.
- The alternative has at least the same vCPU and memory, the same architecture, and a price for the same operating
  system, or engine and deployment. The smallest one wins, then the cheapest. It is never burstable or "flex" unless today's type is, and never
  without a local disk if today's type has one. GPU, storage-optimised and Mac types get no
  alternative. Processor generation, network speed and disk speed are not
  compared, so it can be an older and slower type.
- **The engine version is not checked.** The price list does not say which versions a class runs, so every database
  alternative has a note. An old version may need an upgrade first.
- Disk types and storage classes get no alternative.

**Data and one-time cost**

- Every disk in full, each database once, all S3 data and all EFS files. Snapshots are not counted. It is an upper estimate for one copy, except for the items in
  `unknown_sizes`. Read replicas are counted again, because the file does not show them.
- The transfer is priced from each source Region with its own tiers, as if all of it moves in one month.
- In the same Region there is no charge for transfer between Regions. Other costs of the copy are named and not priced.
- What a move can also need and has no price here is in `gaps`, as codes (`NotIncluded`).
- Running both sides is the target's list price for those days. `not_priced` counts what is left out.
  Data transfer is not in it, because the traffic goes to one of the two sides.

**Commitments**

- Reserved Instances and EC2 Instance Savings Plans are tied to their Region. Compute and SageMaker plans are not.
- In a move to another account, every commitment stays with the old account. In one AWS organisation it can still
  apply to the new account, if sharing is on. The file does not show this.
- We name the commitment and its end date, and give no cost for it.

## Constants

| Name | Value | Why |
|---|---|---|
| `HOURS_PER_MONTH` | 730 | Shared with the migration assessment |
| `DAYS_PER_MONTH` | 730 / 24 = 30.42 | The same month, for running both sides |
| `MIN_PRICED_SHARE` | 0.8 | The rest is taken to follow the same ratio. If that is wrong by a quarter for the missing fifth, the estimate is wrong by 5%. It is the smallest of the shares by vCPU, by GB and by list price. Also the share of the real cost that needs an estimate, for the whole move |
| `MAX_REAL_TO_LIST` | 1 / 0.8 = 1.25 | Above it, more than a fifth of the real cost comes from something else, such as servers that are gone |
| `MIN_REAL_TO_LIST` | 0.2 | Below it, no discount explains the difference (AWS's largest Savings Plan discount is 72%): most did not run last month |
| `COMMITMENT_DISCOUNT` | 0.5 | What a commitment takes off the list price, for the note about an unknown discount. Often near 30% for one year and 50% for three |
| `MAX_BOTH_SIDES_DAYS` | 365 | A limit for the input |
| `GP3_IOPS`, `GP3_MIBPS` | 3,000 and 125 | Included in every EBS gp3 volume |
| `BYTES_PER_GB` | 2^30 | AWS bills storage and transfer in this unit |

## Known limits

- Not priced: Spot, dedicated servers, images with SQL Server and similar, Aurora Serverless hours, RDS `gp3` performance
  above 3,000 IOPS or 125 MiB/s, and requests to magnetic disks and Aurora Standard. The item or its note says so.
- The inventory is of today and the bill is of last month. A server that was stopped or deleted since then is in the bill only.
- A bucket with neither a size nor an object count is unknown (`buckets_not_measured`). It can simply be empty, or
  not measured yet, or not readable. It is in no total and not in the priced share. With 0 objects it is empty; with objects but
  no size it stops the estimate. A bucket without its Region is in no total, and stops the estimate for S3.
- Commitments shared from another account of the organisation are not in the file. If the real cost of servers or
  databases is below 0.9 of the list price (`FULL_PRICE_TO_LIST`), and the commitments in the file are too small to
  explain it, the estimate carries a note that an unknown discount may not move. The cause can also be a negotiated
  price, or servers that were off. February has 0.92 of a 730-hour month, so a short month alone does not cause the note.
- The file does not name the term of a commitment, so we take that it halves the price (`COMMITMENT_DISCOUNT`): a plan
  explains as many USD as it costs, and a reservation half the list price of the size units it covers in its family. A
  plan without a Region is counted in full for each Region. So a discount can be explained that is not.
- An Aurora instance whose cluster is not in the file has a price for its hours, and a note that its storage has none.
- The price of a bucket is None if one of its storage classes has no price.
- `customer_presentable` checks the source of the prices. Their age is checked when they are loaded.

## What a real account must confirm

1. The service names and usage types in Cost Explorer, such as `EC2 - Other` with `EBS:VolumeUsage.gp3`, and whether
   Glacier Deep Archive has its own service name. A wrong name moves cost to "not analysed" and never loses it.
2. That the real cost of on-demand servers, disks and databases is close to our list price for them.
3. The storage type of Aurora I/O-Optimized (`aurora-iopt1`), and the names of Savings Plan types (`EC2Instance`).
4. The storage size that a Multi-AZ cluster reports on the cluster and on its instances.
5. That a type without a price in the target Region really cannot be started there.
