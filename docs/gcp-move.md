# Moving Google Cloud to AWS: mapping and cost

`backend/src/migrateiq/core/gcp_move.py` maps a Google Cloud estate to AWS and compares the cost. It is a pure calculation:
`plan_gcp_move(inventory, prices, sizes, target_region)` returns a `GcpMovePlan`. The input is the file of `gcp-inventory-format.md`, already read,
and the price files of the target Region (`service_prices` and `price_snapshots`). It calls neither AWS nor Google.
What it shares with Azure is in `core/estate_move.py`. Why it exists: `phase-3-plan.md`, sections 2 and 3.

The results are codes. The words for them come in stage 6. Google's figures below were read on 2026-12-28 on the page named beside them; the
paths are under `https://docs.cloud.google.com/`.

## In general

- Every resource of the file is in exactly one place: compared, or listed with the reasons why it is not. What only the bill names is counted (`counted`), and
  what could not be read is in `summary.unread`.
- **No price is never zero.** An item without an AWS price has a reason. A reason that is only about the comparison leaves the AWS price visible.
- One target Region. AWS amounts are USD a month of 730 hours at public list prices: on demand, and for servers also with a one-year Compute Savings Plan
  without upfront payment.
- Customer presentable only when both price files are real and not too old, as for Azure (rule 13 of `CLAUDE.md`).
- An AWS price below 0.2 of today's cost, an item created after the month began, and one without a cost above zero are not compared. There is a saving only when 80
  percent of the analysed cost is compared and every cost is known in USD. These are the rules of Azure.
- Where a fact is missing, the choice is the one that gives the lower cost on Google or the higher price on AWS, so a saving is never too high for that reason.

## Servers to EC2

- Sized by `core/sizing.py` on real use: the 95th percentile of 14 days, at least 10 percent, plus 25 percent. A server that gets less vCPU or memory than today has the note `made_smaller`. How many there are, with the
  rule, is beside the saving on the page and in both reports.
- Without a CPU figure or without a memory figure a server keeps its whole size (`sized_on_allocated`): one figure alone is not enough to make it smaller. Google has no memory figure without its Ops Agent.
- **Nodes of Kubernetes keep their size**, whatever they use, because containers are placed by what they reserve. A node has Google's label, or a name that begins with `gke-` or `gk3-`. The file does not show other programs that do
  the same, such as Dataproc or a Kubernetes that the customer runs: their servers are sized on use, with the note.
- **Full cores.** In T2D, H3 and H4D a vCPU is a full core (`compute/docs/cpu-platforms`, read on 2027-01-02). In most x86 types of AWS it is half of one, so each counts twice (`full_core_vcpus`). C4A, N4A and T2A have full
  cores too, but are Arm, and so does Graviton. The newest AMD types of AWS also have full cores and count like the others, so the AWS price can be too high, never too low.
- Custom machines are sized like all others. Arm stays on Graviton.
- Not priced: stopped or suspended, on sole-tenant nodes, with a GPU or TPU, of unknown size, Windows on Arm. The disks of a stopped server count.
- **Shared core.** What such a server may use all the time (`compute/docs/general-purpose-machines`): `f1-micro` 0.2 vCPU, `e2-micro` 0.25, `e2-small` and `g1-small` 0.5,
  `e2-medium` 1. It gets the cheapest type that gives this all the time (for a burstable type: its published baseline) and has at least the same memory. The CPU
  figure is not used, because what it is a share of is not documented. Note and low confidence.
- Spot: at the on-demand price, with a note. Servers of a managed group: like others, with a note. Local SSD: note, low confidence, not priced.
- Windows is priced with its licence. Without a paid Windows licence on Google (`-byol`, or none on the disks) the note says that this cost is new. Red Hat, SUSE and SQL Server licences that
  Google bills are not in the AWS price: note and low confidence. Express and licences that the customer brings: no note.
- Low confidence too: ran less than 95 percent of the window, figures for less than 168 hours, sized on what is allocated, unknown system, no disk in the file.

## Disks to EBS

gp3, or io2 above the limits of gp3 or for a disk of several servers. The speed is Google's formula (`compute/docs/disks/performance`), the higher one of
reading and writing:

| Type | IOPS | MiB/s |
|---|---|---|
| `pd-standard` | 1.5 a GiB, at most 15,000 | 0.12 a GiB, at most 1,200 |
| `pd-balanced` | 3,000 + 6 a GiB, at most 80,000 | 140 + 0.28 a GiB, at most 1,200 |
| `pd-ssd` | 6,000 + 30 a GiB, at most 100,000 | 240 + 0.48 a GiB, at most 1,200 |
| `pd-extreme` | as provisioned | 256 KiB for each IOPS (`compute/docs/disks/extreme-persistent-disk`), at most 4,000 |
| `hyperdisk-extreme` | as provisioned | 250 for each 1,000 IOPS, at most 5,000 |
| `hyperdisk-balanced`, also `-high-availability` | as provisioned | as provisioned |
| `hyperdisk-throughput` | 4 for each MiB/s, at most 9,600 | as provisioned |
| `hyperdisk-ml` | 16 for each MiB/s | as provisioned |

The Hyperdisk rows are from the pages under `compute/docs/disks/hd-types/`. The base and the limits are for all disks of one type on a server together, and a small server can lower them. We do
not take that off, so the AWS price can be too high, and the note says that the speed follows from the size.

**The base alone does not make an io2.** A `pd-ssd` of 10 GiB has 6,300 IOPS by the formula, and one gp3 of that size at most 5,000. An io2 with that speed costs over a hundred times the disk at Google, for a base that
all disks of the server share. So when only the base is above the limit of gp3, the volume is gp3 at its limit, with the note `lower_performance`. When the part for each GiB is above it (`pd-ssd` above 2,666 GiB), it is io2.

Not compared: a disk with a copy in a second zone, and one in a storage pool (the pool has the cost). Not priced: an unknown type, a provisioned speed that is missing, more than 16 servers.

## Databases

- **Cloud SQL** becomes RDS for the same engine: the cheapest current class with at least the same vCPU and memory, with gp3 storage of the provisioned size. A standby becomes Multi-AZ. A burstable class
  only for a shared-core size. A replica is an instance of its own; a read pool counts each node. Not priced: stopped, and the copy (`green`) that Google makes for a change of version.
- **SQL Server**: the edition from the version text, licence included, always low confidence. An unknown edition has a reason.
- **Provisioned speed** has a cost of its own at Google and is not in the AWS price, so its price items (`IOPS`, `Throughput`) go to the rest. Above what the gp3 storage of RDS includes, the item has a note and low confidence: 12,000 IOPS and 500 MiB/s for PostgreSQL and MySQL from 400 GiB, otherwise 3,000 IOPS and 125 MiB/s (`rds_speed` in `core/estate_move.py`; the source, which still has to be checked, is in `azure-move.md`).
- Notes: Enterprise Plus; storage above the 16 TiB of RDS (low confidence); an old version, for which AWS can charge extended support (low confidence).
- **AlloyDB** becomes Aurora PostgreSQL with I/O-Optimized, because AlloyDB has no charge for I/O either (`cloud.google.com/alloydb/pricing`). One item for the cluster with its instances. A primary with a standby is
  two Aurora instances, a read pool one for each node, and the storage is what is used. `target` is the largest class. Always low confidence. A secondary cluster is not compared.
- **Spanner** and **sole-tenant nodes** are listed with their cost, without an AWS price.

## Buckets to S3

Standard, and the older Regional, Multi-Regional and Durable Reduced Availability, become S3 Standard; Nearline becomes Standard-IA; Coldline and Archive become Glacier Instant Retrieval, because Google's Archive
also answers in milliseconds (`storage/docs/storage-classes`). For Archive a note names the cheaper classes that need hours. All stored bytes count, also old versions, deleted
objects that are still kept, and unfinished uploads. The price tiers count all buckets together. A note says that S3 bills
an object in Standard-IA and Glacier Instant Retrieval as at least 128 KB. Buckets in two or more regions are not compared.

## The cost of today

Only from the customer's bill of last month, after all discounts that belong to the price. **Compared cost and rest are always the whole bill**, credits and tax included; a test
checks it for random estates. The rest is in three visible parts: items that are not compared, `not_analysed` by service, and `other_costs` by code.

- **Which price items count.** Only those that the AWS price is for, found by service ID and by words of the name. The words were checked with 92,579 names in Google's public list
  (`cloud.google.com/skus/sku-groups`). For a server: vCPU, memory, and the Windows licence when AWS's price has it. For a disk: capacity, IOPS, throughput. For a database: vCPU,
  memory, storage, SQL Server licence. For a bucket: storage. Backups, network, requests, GPUs, Local SSD, provisioned speed of databases, extended support, other licences, and every name that we do not
  know go to the rest. So an unknown name can make Google look cheaper, never dearer.
- **Last month's cost and today's size must belong together** (`changed_since_the_bill`). The file has no quantity for a cost, so the names of the price items show what was billed: the series of a server and whether it is custom, the type of
  a disk, for Cloud SQL the copies, Enterprise Plus, shared core and in the older names the vCPU, and the class of a bucket. If more than 5 percent of the billed use, before credits, is for something else than the item is now, it is not compared.
  A bucket whose AWS price is below half its cost is not compared either, because both clouds charge about the same for a GB: it held more last month.
- **What the names do not show**, such as another size of the same series, is said in one sentence beside the saving (`SIZE_TODAY` in `core/estate_report.py`). Disks can only grow, which makes the AWS price higher and not lower.
- **One-time credits** (`PROMOTION`) are not taken off, and are a line of their own. **Tax**, corrections of earlier months, adjustments and rounding are too.
- **USD** only from Google's own rate in the file. Without it there is no saving. The same holds when only a billing account with commitment fees that are not assigned has no USD: their share of the cost is then not known.
- **The first five days of a month.** Google adds the sustained use discount at the end of the billing cycle. If the file was made then (`month_not_final`) and the bill has no such credit, servers of the series that get it are not
  compared (`discount_not_final`).
- **Fees that belong to no item** (`commitment_fees_not_assigned`) count as not compared in `compared_share` and in the rule of 80 percent.
- **Two bills.** An item that is in the bills of two billing accounts, and one whose bill does not have the whole month, is not compared.

### Commitments

A server that a commitment covers looks free, and its fee is elsewhere.

- **Which fees.** Only those of resource-based commitments are spread. The kind follows the rule of `gcp-inventory-format.md`; of the table in `docs/cuds-migration` the code has the four IDs of
  Compute Engine, because all other products are found by their service. Fees of spend-based commitments, fees without a project (which nobody used, `docs/cuds-attribution`) and fees without a price item stay in
  `commitment_fees_not_assigned`.
- **How much was used** is not in the file. So a fee is worth `fee / (1 - discount)` at list price, and it is used up to the commitment credits of the same project and the same family (general,
  compute-optimised, memory-optimised, Z4, servers with GPUs, Local SSD, licence). The rest is `commitment_fees_unused`. The discount is the largest that Google names, which gives the lowest cost of today:

  | Family | 1 year | 3 years | Page |
  |---|---|---|---|
  | General | 37 % | 55 % | `general-purpose`; `storage-optimized` for Z3; lower for C4A, N4A, H3 and H4D |
  | Compute-optimised, C2 only | 37 % | 60 % | `compute-optimized` |
  | Memory-optimised: M1, M2, M3, M4 | 41 % | 70 % | `memory-optimized` |
  | Z4M, Z4D | 32 % | 56 % | `storage-optimized` |
  | GPU, TPU, and servers with GPUs such as A2 and G4 | 65 % | 65 % | `compute/docs/instances/signing-up-committed-use-discounts` |
  | Local SSD | 55 % | 55 % | the same |
  | Licences | 79 % | 79 % | the same |

  The first four rows are computed from the prices in the tables of `cloud.google.com/products/compute/pricing/<page>` (Iowa), one-year and three-year price against the default price. The sentence "up to 37 %" and "up to
  55 %" on the main price page is too low for C2, M1, M3, M4 and Z4.
- **Extended memory** of N1, N2 and N2D custom machines has the commitment price of other memory, on a default price more than twice as high: 71 to 72 percent off for one year, 80 for three. A credit for it
  therefore counts with 0.44 of its amount.
- With several fees the one with the largest discount counts as used first. A name without a term counts as three years. When the real discount is smaller, a part of a fee that was used shows as unused.
- **Who gets it.** The used part goes to all lines with commitment credits, in proportion to them. The share of a deleted server, or of a price item that is not compared, goes to the rest. Note and low
  confidence.
- **A credit without its fee.** If the fees explain less than 80 percent of the credits, or the credit is that of an older spend-based commitment, the item is not compared
  (`commitment_fee_missing`).
- **After a move** the customer still pays running commitments. `commitments` lists them, the first to end first. `spend_based_commitments` says that the bill has others, whose end is not in the file.

### Discounts on a line of their own

One page of Google (`compute/docs/sustained-use-discounts`) says that the sustained use discount is one line for all projects. If the bill has such a line, it is taken off the servers that can have it
(N1, N2, N2D, C2, M1, M2, f1, g1), in proportion to their cost. Any other lasting discount is taken off everything in its project or account. A line with a cost of its own, such as that of a deleted server, is never such a line. Never below zero. Note and low confidence. A commitment credit on
such a line makes the servers of its project not compared.

## Without a usable bill

A bill with the note `late_costs_missing` or `small_costs_merged` is compared, with a warning: today's cost can then only be too low, so the saving is not too high.

`has_usable_bill` is false without a bill (`no_bill`), without single resources in it (`bill_without_resources`) or without a whole month (`bill_incomplete`). Then there are sizes and AWS prices, and no
saving. This is where the estimate at Google's list prices comes in (stage 4), as `list_prices` in `azure_move.py`: only for a file for which `has_usable_bill` is false, so it is never mixed with a bill.
`estimated` is always false until then.

## Not verified

- On a real bill: the form of a commitment fee and of its credit, whether each disk and each AlloyDB instance has its own cost, and where the sustained use discount is. An AlloyDB instance without a cost
  of its own makes the cluster not compared.
- That fees of spend-based commitments of other products are never billed under the service ID of Compute Engine. One with a name that says nothing would be spread, but at most up to the commitment credits.
- The exact discount of each commitment, and the discounts in other regions than Iowa.
- What the CPU metric of a shared-core server is a share of. That AlloyDB has the memory of the Compute Engine type with the same name.
- On AWS, whose documentation could not be reached: 16 servers for one io2 volume, which versions of MySQL (up to 8.0) and PostgreSQL (up to 13) cost extended support, and the limits of IOPS that
  `azure-move.md` lists.
- The 128 KB minimum of S3. The file has no number of objects, so it is not in the price. The speed that gp3 storage of RDS includes.
- Whether an item changed its size inside one series. That would need the quantity of each cost (`usage.amount_in_pricing_units` of the billing export) in the file.
- Not priced at all: `not_priced` in the result, with both sides at the same time and the transfer out of Google.

## Limits

17.4 MiB with 5,000 servers and 15,000 disks, and a full file of 20 MiB, take about 2 seconds. A test fails above 15.
