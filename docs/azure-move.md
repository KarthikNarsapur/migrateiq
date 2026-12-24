# Moving Azure to AWS: mapping and cost

`backend/src/migrateiq/core/azure_move.py` maps an Azure estate to AWS and compares the cost. It is a pure calculation:
`plan_azure_move(inventory, prices, sizes, target_region)` returns an `AzureMovePlan`. The input is the file of
`docs/azure-inventory-format.md`, already read, and the price files of the target Region (`service_prices` and `price_snapshots`).
Nothing calls it yet. Why it exists: `docs/phase-2-plan.md`, stage 3.

## Rules

**In general**

- **No price is never zero.** An item without a price has a reason, as in `docs/aws-move.md`.
- One target Region for the whole estate. AWS amounts are USD a month of 730 hours, at public list prices: on demand, and for
  servers also with a one-year Compute Savings Plan without upfront payment. Rounded once, at the end.
- A result from the test price file is never customer presentable (rule 13 of `CLAUDE.md`).

**Servers to EC2**

- Sized by `core/sizing.py` with its own rules, on CPU and memory use when the file has them. Disks are priced apart.
- `deallocated`: listed, and in no total. Its disks count. `stopped`: Azure still bills it, so it counts as running.
- `other` (starting, stopping or not known) counts as running, with a note.
- A `running` server that had figures for less than 95 percent of the hours of the window ran part of the time. Its on-demand price is taken
  for that share, with a note, because last month's bill is also for a part. This is not done for the Savings Plan, which is paid for every hour,
  nor for a `stopped` server, which Azure bills in full, nor for a server created inside the window. With figures for fewer than 168 hours
  (`MIN_HISTORY_HOURS`) the size has a note and low confidence.
- If the price file has no Savings Plan price for one server, no total with Savings Plans is given.
- `arm64` stays on Graviton. A server with a GPU has no mapping yet. A size without a known vCPU figure has none either,
  nor has Windows on Arm. An unknown architecture counts as x64.
- A scale set is its size times its present number of servers, sized on what is allocated, with a note. With no servers now it has a reason, not a
  price of zero: last month's bill can still have a cost.
- Windows is priced with its licence. With Azure Hybrid Benefit the customer owns a licence that AWS does not accept on normal shared
  servers, so the note says that this cost is new. The licences of SQL Server, Red Hat and SUSE are not in the price: note and low confidence.
  SQL Server Developer and Express have no licence cost, so no note.
- Spot servers are compared at the on-demand price, with a note.

**Managed disks to EBS**

- gp3 with the size of the disk. IOPS above 3,000 and throughput above 125 MiB/s are added for Premium and Ultra disks, as
  provisioned in Azure. Standard disks get what gp3 includes. Above what gp3 can do: io2. Above what io2 can do: a reason.

  | | IOPS | MiB/s | GiB | IOPS for each GiB |
  |---|---|---|---|---|
  | gp3 | 80,000 | 2,000 | 65,536 | 500, and always 3,000 |
  | io2 | 256,000 | 4,000 | 65,536 | 1,000 |

  The first three columns are in AWS's public price list (`Max IOPS/volume` and similar, read 2026-12-24). The last column, and that 1 MiB/s
  needs 4 IOPS, are not, and still have to be checked. Where the throughput needs more IOPS than Azure provisioned, they are added.
- A Premium or Ultra disk without its IOPS or throughput in the file has a reason. A Standard disk that was faster than what gp3 includes has a note,
  and so has a disk with copies in several zones (`_ZRS`), because an EBS volume is in one.
- An unattached disk is priced like the others, with a note that it may not be needed.

**Databases to RDS**

- **PostgreSQL and MySQL**: the cheapest class of a current generation with at least the same vCPU and memory. A burstable class only for a
  burstable size of Azure. High availability becomes Multi-AZ. A PostgreSQL cluster of several nodes has no mapping.
  The tier "Business Critical" of MySQL is only a size with more memory, not a standby.
- A stopped PostgreSQL, MySQL or Managed Instance has a reason, like a deallocated server. Its storage counts as data to move.
- **Azure SQL Database**: RDS runs a server, not single databases. All databases and pools of one logical server become one RDS for SQL
  Server instance, with their vCores added up. A database in a pool uses what the pool has, and is not added. If its pool is not in the file, or one size or
  storage is unknown, the whole instance has a reason. 100 DTU of Basic or Standard, or 125 of Premium, count as one vCore, as Microsoft advises for its
  own move from DTU to vCore. Each vCore needs 5.1 GiB of memory, as in Azure's standard hardware.
- **Managed Instance**: one RDS instance each, by the same rules.
- SQL Server is Standard Edition with its licence. Azure gives Enterprise features in every tier, so the note asks to check them. Every
  SQL Server mapping has low confidence. Business Critical, Premium and zone redundancy become Multi-AZ for the
  whole instance. More paid replicas than one are not in the price: note. SQL Server 2022 Standard uses at most 24 cores, so above 48 vCores there is a note.
- `BasePrice` (Azure Hybrid Benefit) has the note that the licence is a new cost, as for Windows.
- Storage is what is provisioned or the maximum size, on gp3. For Azure SQL this can be far above what is used, so it has a note. At least 20 GiB are priced. Above
  16 TiB, the largest size in AWS's price list, there is a note.
- A dedicated SQL pool (data warehouse) has no mapping.

**Blob storage to S3**

| Azure | S3 | |
|---|---|---|
| Hot, Premium, Untiered | Standard | Premium has a note: S3 Standard is slower to answer. Untiered is an account of the first version |
| Cool | Standard-IA | |
| Cold | Glacier Instant Retrieval | |
| Archive | Glacier Flexible Retrieval | Both need hours to read |

- Price tiers count all accounts together, and each account gets its share. Requests and retrieval are not priced. Copies in a second region
  (GRS and similar) are not in the AWS price: note. An unknown tier, or sizes that could not be read, have a reason.
- Page blobs (`Standard`, `P4` to `P60`) are mostly disks of servers: a reason. An account without blobs has one too, not a price of zero.
- **Azure's category `Storage` also has files, queues, tables and requests**, and the file cannot split them. Every account has a note. When the blobs would
  cost less than 0.2 of today's cost on S3 (`MIN_REAL_TO_LIST`, needs USD), the account is not compared: the cost is mostly from something else.

**Today's cost**

- It is the real cost of last month from the file, for each resource, never a list price. Only the meter categories of the service itself
  count: `Virtual Machines` for a server, `Storage` for a disk or a storage account, and for a database the categories of the five kinds and of
  data warehouses. That of a database also has its backups, which are not in the AWS price: note.
- `Virtual Machines Licenses` counts only for a Windows server without a paid SQL Server. The category has Windows, but also SQL Server, Red Hat and SUSE,
  which our AWS price leaves out. With them in, the saving would be too high. Windows that is paid by the hour is in `Virtual Machines`.
  Everything else, such as bandwidth, is "not analysed" and is listed with its cost.
- **Compared + not compared + not analysed = the total of the bill.** Nothing is dropped. The bill here is the list `resources`. The
  total of `lines` can differ a little (`cost_lists_differ`).
- USD comes from Azure's own USD figure, or from the bill if it is in USD. Otherwise there is no USD figure, and no saving is stated.
  No exchange rate is made up. Totals in different currencies are never added.
  The saving is one figure in USD for all subscriptions, so one subscription without USD leaves none.
- **A comparison needs both sides.** Beside the total are: items without a mapping or price, resources created after the month began, resources
  without a cost above zero in the file, and deallocated servers. The databases of one logical server are compared as one, and only when each of them
  that is billed by itself has a cost and is not new.
- The warnings of the file (`month_not_final` and so on) and its unread parts stay with the result.
- There is no total saving when less than 80 percent of the analysed cost can be compared (`MIN_PRICED_SHARE`), because the sum of a
  few items would look like the cost of the move. An item with a refund counts as zero in this share.

**Data to move**: all disks in full, the storage of databases, and all blobs, as an upper estimate for one copy. What Microsoft charges for it is
not priced here.

**Not in the price**: snapshots and backups, load balancers, public addresses and other network parts, data transfer, requests, keys, work and
downtime, both sides at the same time. They are listed as codes.

## What a real account must confirm

1. The meter categories. The names here are the `serviceName` of Microsoft's price list. A wrong name moves cost to "not analysed" and never loses it.
2. The tier names of the metric, such as `Cool` and `Untiered`.
3. That RDS prices storage from 20 GiB. AWS's price list says 5 GB. How large a database server can be (16 TiB in the price list) can also be out of date.
