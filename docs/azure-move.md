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
- A server that had figures for less than 95 percent of the hours of the window ran part of the time. Its on-demand price is taken
  for that share, with a note, because last month's bill is also for a part. This is not done for the Savings Plan, which is paid for every hour.
- `arm64` stays on Graviton. A server with a GPU has no mapping yet. A size without a known vCPU figure has none either.
- A scale set is its size times its present number of servers, sized on what is allocated, with a note.
- Windows is priced with its licence. With Azure Hybrid Benefit the customer owns a licence that AWS does not accept on normal shared
  servers, so the note says that this cost is new. The licences of SQL Server, Red Hat and SUSE are not in the price: note and low confidence.
- Spot servers are compared at the on-demand price, with a note.

**Managed disks to EBS**

- gp3 with the size of the disk. IOPS above 3,000 and throughput above 125 MiB/s are added for Premium and Ultra disks, as
  provisioned in Azure. Standard disks get what gp3 includes. Above what gp3 can do: io2. Above what io2 can do: a reason.
- An unattached disk is priced like the others, with a note that it may not be needed.

**Databases to RDS**

- **PostgreSQL and MySQL**: the cheapest class of a current generation with at least the same vCPU and memory. A burstable class only for a
  burstable size of Azure. High availability becomes Multi-AZ. A PostgreSQL cluster of several nodes has no mapping.
- **Azure SQL Database**: RDS runs a server, not single databases. All databases and pools of one logical server become one RDS for SQL
  Server instance, with their vCores added up. 100 DTU of Basic or Standard, or 125 of Premium, count as one vCore, as Microsoft advises for its
  own move from DTU to vCore. Each vCore needs 5.1 GiB of memory, as in Azure's standard hardware.
- **Managed Instance**: one RDS instance each, by the same rules.
- SQL Server is Standard Edition with its licence. Azure gives Enterprise features in every tier, so the note asks to check them. Every
  SQL Server mapping has low confidence. Business Critical, Premium and zone redundancy become Multi-AZ.
- Storage is what is provisioned or the maximum size, on gp3. For Azure SQL this can be far above what is used, so it has a note.
- A dedicated SQL pool (data warehouse) has no mapping.

**Blob storage to S3**

| Azure | S3 | |
|---|---|---|
| Hot, Premium | Standard | Premium has a note: S3 Standard is slower to answer |
| Cool | Standard-IA | |
| Cold | Glacier Instant Retrieval | |
| Archive | Glacier Flexible Retrieval | Both need hours to read |

- Price tiers count all accounts together, and each account gets its share. Requests and retrieval are not priced. Copies in a second region
  (GRS and similar) are not in the AWS price: note. An unknown tier, or sizes that could not be read, have a reason.

**Today's cost**

- It is the real cost of last month from the file, for each resource, never a list price. Only the meter categories of the service itself
  count: for a server its hours and Windows licence, for a disk or a storage account its storage, for a database its hours and storage.
  Everything else, such as bandwidth, is "not analysed" and is listed with its cost.
- **Compared + not compared + not analysed = the total of the bill.** Nothing is dropped.
- USD comes from Azure's own USD figure, or from the bill if it is in USD. Otherwise there is no USD figure, and no saving is stated.
  No exchange rate is made up. Totals in different currencies are never added.
- **A comparison needs both sides.** Beside the total are: items without a mapping or price, resources created after the month began, resources
  without a cost in the file, and deallocated servers. The databases of one logical server are compared as one.
- The warnings of the file (`month_not_final` and so on) and its unread parts stay with the result.
- There is no total saving when less than 80 percent of the analysed cost can be compared (`MIN_PRICED_SHARE`), because the sum of a
  few items would look like the cost of the move.

**Data to move**: all disks in full, the storage of databases, and all blobs, as an upper estimate for one copy. What Microsoft charges for it is
not priced here.

**Not in the price**: snapshots and backups, load balancers, public addresses and other network parts, data transfer, requests, keys, work and
downtime, both sides at the same time. They are listed as codes.
