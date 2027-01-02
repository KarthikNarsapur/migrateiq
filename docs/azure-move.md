# Moving Azure to AWS: mapping and cost

`backend/src/migrateiq/core/azure_move.py` maps an Azure estate to AWS and compares the cost. It is a pure calculation:
`plan_azure_move(inventory, prices, sizes, target_region)` returns an `AzureMovePlan`. The input is the file of
`docs/azure-inventory-format.md`, already read, and the price files of the target Region (`service_prices` and `price_snapshots`).
`services/azure_estate.py` calls it for an assessment (`azure-assessment-api.md`). Why it exists: `docs/phase-2-plan.md`, stage 3.

## Rules

**In general**

- **No price is never zero.** An item without a price has a reason, as in `docs/aws-move.md`.
- One target Region for the whole estate. AWS amounts are USD a month of 730 hours, at public list prices: on demand, and for
  servers also with a one-year Compute Savings Plan without upfront payment. Rounded once, at the end.
- A result is customer presentable only when both price files are real and not too old now. The test price file never is (rule 13 of `CLAUDE.md`).
- **A price far below the cost is not a saving.** When the AWS price of any item is below 0.2 of today's cost in USD (`MIN_REAL_TO_LIST`), the
  item has a reason and is not compared: the cost is then for more than the price. The AWS price stays visible, as with every reason that is
  only about the comparison.
- `low_confidence_usd` says how much of the compared cost has an AWS price with low confidence.

**Servers to EC2**

- Sized by `core/sizing.py` with its own rules, on CPU and memory use when the file has both. With only one of the two a server keeps its size. Disks are priced apart.
- A server that gets less vCPU or memory than today has the note `made_smaller`. How many there are, with the rule, is beside the saving on the page and in both reports. There, one more sentence says
  that the bill does not show sizes: Azure's cost has only a category, so a server that was made smaller since last month cannot be seen.
- Nodes of Azure Kubernetes Service keep their size, because containers are placed by what they reserve. The file has no mark for them: a name that begins with `aks-` or `akswin`, or an
  image of `microsoft-aks`, counts as one. Scale sets have no figures and keep their size anyway.
- In the AMD sizes of the F family from v6 on, and in HB, HC and HX, a vCPU is a full core (Microsoft's pages of these sizes, read on 2027-01-02). On AWS it is mostly half of one, so each counts twice. Older sizes, such as Dv2, can
  have full cores too. Microsoft's current pages do not say it, so they count once: to be checked.
- `deallocated`: listed, and in no total. Its disks count. `stopped`: Azure still bills it, so it counts as running.
- `other` (starting, stopping or not known) counts as running, with a note.
- A `running` server that had figures for less than 95 percent of the hours of the window ran part of the time. It has a note and low confidence, and
  is priced for the full month. The window is not the month of the bill, so its share would give a false saving. Not known of a `stopped`
  server, nor of one created inside the window.
- With figures for fewer than 168 hours (`MIN_HISTORY_HOURS`) the size has a note and low confidence.
- A server that no disk names in `attached_to` has a note and low confidence: its root disk is not in the file, so it is not priced.
- If the price file has no Savings Plan price for one server, no total with Savings Plans is given.
- `arm64` stays on Graviton. A server with a GPU has no mapping yet. A size without a known vCPU figure has none either,
  nor has Windows on Arm. An unknown architecture counts as x64.
- A scale set is its size times its present number of servers, sized on what is allocated, with a note. It is not compared
  (`count_can_differ`), because last month it can have had more or fewer. With no servers now it has no price, not a price of zero.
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
- A Premium or Ultra disk without its IOPS or throughput in the file has a reason. A Standard disk that was faster than what gp3 includes has a note.
- A disk with copies in several zones (`_ZRS`) is not compared, because EBS keeps its copies in one zone.
- A disk attached to several servers becomes io2, never gp3, with a note, since gp3 cannot be attached to more than one. It needs its IOPS in the file.
- An unattached disk is priced like the others, with a note that it may not be needed.

**Databases to RDS**

- **PostgreSQL and MySQL**: the cheapest class of a current generation with at least the same vCPU and memory. A burstable class only for a
  burstable size of Azure. High availability becomes Multi-AZ. A PostgreSQL cluster of several nodes has no mapping.
  The tier "Business Critical" of MySQL is only a size with more memory, not a standby.
- A stopped PostgreSQL, MySQL or Managed Instance has a reason, like a deallocated server. Its storage counts as data to move.
- **Azure SQL Database**: RDS runs a server, not single databases. All databases and pools of one logical server become one RDS for SQL
  Server instance, with their vCores added up. A database in a pool uses what the pool has, and is not added. If its pool is not in the file, or one size or
  storage is unknown, the whole instance has a reason. 100 DTU of Basic or Standard, or 125 of Premium, count as one vCore, as Microsoft advises for its
  own move from DTU to vCore. A database with a cost of 0 in the bill has a known cost: the server is compared
  when the sum is above zero.
- The memory for each vCore comes from the hardware in `sku`:

  | Service | Hardware in `sku` | GiB for each vCore |
  |---|---|---|
  | Azure SQL Database | `Gen5`, `PRMS` (premium series) | 5.1 |
  | Azure SQL Database | `MOPRMS` (premium series, memory optimised) | 10.2 |
  | Azure SQL Database | `DC` | 4.5 |
  | Managed Instance | `Gen5` | 5.1 |
  | Managed Instance | `G8IM` (premium series) | 7 |
  | Managed Instance | `G8IH` (premium series, memory optimised) | 13.6 |

  Other hardware counts as 5.1, with a note. DTUs count as 5.1. Serverless has at most 3, and counts as 5.1, which is the higher price. Managed
  Instance can have more memory for an extra charge, and stops at 560 GiB (premium series, 80 vCores); the file does not have the extra memory.
- **Managed Instance**: one RDS instance each, by the same rules.
- SQL Server is Standard Edition with its licence. Azure gives Enterprise features in every tier, so the note asks to check them. Every
  SQL Server mapping has low confidence. Business Critical, Premium and zone redundancy become Multi-AZ for the
  whole instance. More paid replicas than one are not in the price: note. SQL Server 2022 Standard uses at most 128 GiB for its data and 24 cores. Above
  128 GiB there is a note, and 48 vCores always need more than that.
- More than 30 databases on one instance have a note. RDS has a limit for each class, which could not be checked here.
- `BasePrice` (Azure Hybrid Benefit) has the note that the licence is a new cost, as for Windows.
- Storage is what is provisioned or the maximum size, on gp3. For Azure SQL this can be far above what is used, so it has a note. At least 20 GiB are priced. Above
  16 TiB, the largest size in AWS's price list, there is a note and low confidence.
- A dedicated SQL pool (data warehouse) has no mapping.

**Blob storage to S3**

| Azure | S3 | |
|---|---|---|
| Hot, Premium, Untiered | Standard | Premium is not compared: S3 Standard is slower to answer. Untiered is an account of the first version |
| Cool | Standard-IA | |
| Cold | Glacier Instant Retrieval | |
| Archive | Glacier Flexible Retrieval | Both need hours to read |

- Price tiers count all accounts together, and each account gets its share. Requests and retrieval are not priced. An account with copies in a
  second region (GRS and similar) is not compared, because the AWS price has no second copy. An unknown tier, or sizes that could not be read, have a reason.
- Page blobs (`Standard`, `P4` to `P60`) are mostly disks of servers: a reason. An account without blobs has one too, not a price of zero.
- **Azure's category `Storage` also has files, queues, tables and requests**, and the file cannot split them. Every account has a note, and is compared
  only when S3 costs at least 0.8 of today's cost (`MIN_BLOB_TO_COST`, needs USD). Otherwise other things are in the cost. For an account of blobs alone,
  S3 divided by Azure's list price (first price step, read from Microsoft's retail price API on 2026-12-24) is:

  | Regions | Hot LRS / ZRS | Cool LRS / ZRS | Cold LRS / ZRS | Archive LRS | Untiered LRS / ZRS |
  |---|---|---|---|---|---|
  | Central India, ap-south-1 | 1.25 / 1.00 | 1.25 / 1.00 | 1.11 / 1.00 | 2.25 | 0.95 / 0.76 |
  | West Europe, eu-west-1 | 1.17 / 0.96 | 1.25 / 0.95 | 0.89 / 0.80 | 2.00 | 0.96 / 0.77 |
  | East US, us-east-1 | 1.11 / 0.88 | 0.82 / 0.66 | 1.11 / 1.00 | 3.64 | 0.96 / 0.77 |

  So 0.8 leaves out a few honest accounts, such as Cool ZRS in East US. That is the safe side. The other side stays open: where S3 costs more than
  Azure, above all for Archive, up to that much of other cost can still be hidden.
- Not in the price: S3 counts an object in Standard-IA and Glacier Instant Retrieval as at least 128 KB. Many small objects in Cool or Cold cost more on
  AWS than stated here. The file has no sizes of single objects.

**Today's cost**

- It is the real cost of last month from the file, for each resource. Only a file without any cost has list prices (below). Only the meter categories of the service itself
  count: `Virtual Machines` for a server, `Storage` for a disk or a storage account, and for a database the categories of the five kinds and of
  data warehouses.
- **What Azure's cost has and the AWS price does not is not a saving.** The file has one amount for each resource and meter category, so these parts
  cannot be split off and put into "not analysed". The rules below are for a bill only. An estimate at list prices has none of these parts.

  | In the cost | What the file shows | Rule |
  |---|---|---|
  | Paid IOPS and throughput of a database | `iops` | Above what the AWS price includes (below): not compared (`faster_than_priced`), also when Azure includes that speed in the size of the storage. Up to there it is compared: what Azure charges for speed that AWS includes is a true difference |
  | Replicas of Azure SQL | `replicas` | More than one: not compared (`unpriced_replicas`) |
  | Extended support of PostgreSQL and MySQL | `engine_version` | Not compared when Azure charged it in the month of the bill (`extended_support`) |
  | Backups, operations of MySQL with automatic IOPS, paid throughput alone, more memory of a Managed Instance | Nothing | Every database has a note and low confidence |
  | Requests, files, queues and tables of a storage account | Nothing | Note and low confidence for every account. Not compared when S3 costs less than 0.8 of today's cost (above) |
  | Paid bursting of a Premium disk above 512 GiB | Nothing | Note and low confidence. Not compared when gp3 costs less than 0.65 of today's cost (`MIN_BURST_DISK_TO_COST`, needs USD) |

  The gp3 storage of RDS includes this speed (`rds_speed` in `core/estate_move.py`):

  | Engine | Storage that we price | IOPS | MiB/s |
  |---|---|---|---|
  | PostgreSQL, MySQL | From 400 GiB, where RDS spreads it over several volumes | 12,000 | 500 |
  | PostgreSQL, MySQL | Below 400 GiB | 3,000 | 125 |
  | SQL Server | Any | 3,000 | 125 |

  Source: search results of AWS's RDS user guide ("Amazon RDS DB instance storage", `CHAP_Storage`), 2027-01-01. The page itself could not be read from here, so
  it still has to be checked. The file has no throughput of a database, so only the IOPS are checked.

  Azure charges extended support by itself, from these months: PostgreSQL 11, 12 and 13 from 2026-09, 14 from 2027-02; MySQL 5.7 from 2026-10, 8.0 from
  2027-02 (`EXTENDED_SUPPORT_FROM`, Microsoft's documentation, read 2026-12-28). New versions have to be added.

  Without bursting, gp3 costs 0.67 (London, Paris) to 0.94 (Singapore, Sydney) of the list price of P30 to P80, in 16 pairs of an Azure region and the
  AWS Region near it. With only the fee for bursting, a P30 is at 0.56 to 0.67. So 0.65 finds bursting on most P30, but not a fee alone on a larger disk, and it
  also leaves out some disks with a paid higher performance tier, or with a target Region that is much cheaper. That is the safe side. What it does not find stays in the compared
  cost, with low confidence.

  **What would give the exact answer**: the script asks Cost Management for the cost by `ResourceId` and `MeterCategory`. With one more question by
  `ResourceId` and `Meter`, for databases and disks, the file could have the extras as amounts of their own, and they would go to "not analysed".
  This needs a new version of the script and the format. Not built.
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

**Without any cost in the file: an estimate at list prices**

A person without the right to read costs, or a new account, gives a file without a cost. Then the Azure side is Microsoft's public list prices. They
are used only when no subscription in the file has a cost: a bill and an estimate are never mixed, and the result, the page and the reports
always call it an estimate. The code is `core/azure_list_cost.py`.

- The prices come from the public API `prices.azure.com`, which needs no account. `scripts/build_azure_prices.py` makes one file for each public
  Azure region in `core/azure_prices/`. They have the same checks as the AWS price files, and expire after 35 days too. Then there is no estimate, and
  the alarm for refused price files goes off. Build them again together with the AWS files (`aws-service-prices.md`).
- All amounts are USD for 730 hours, on both sides. No discount, reservation or savings plan is in them.
- A resource is priced as a whole or not at all: `no_azure_price`. There is no saving when fewer than 80 percent of the items that cost
  money have a price, or when these items are less than 80 percent of the AWS prices: so one large server without a price counts too.

| Resource | Price | No price for |
|---|---|---|
| Server, scale set | Its size, with Windows unless the customer brings the licence. Licences of SQL Server, Red Hat and SUSE are in neither side | Spot |
| Disk | The next size that is offered, or its performance tier. Operations are not in it | Premium SSD v2, Ultra |
| Blobs | Tier and redundancy, with the price steps of one account. Requests are not in it | Untiered, premium and page blobs |
| PostgreSQL, MySQL | vCores of its series, or its burstable size, and storage. Twice with a standby, as Microsoft bills it | Series that the list names differently |
| Azure SQL, Managed Instance | General Purpose and Business Critical on Gen5: vCores, licence unless the customer brings it, maximum storage. The first 32 GiB of a Managed Instance are included | Serverless, Hyperscale, other hardware, General Purpose over several zones, an unknown licence |
| Azure SQL with DTUs | Price of a day for the DTUs, with the storage that is included | Elastic pools with DTUs |

What is left out makes Azure look a little cheaper than it is, so a saving is rather too low. One thing goes the other way: the price steps of
blobs start again for each account, but on S3 they count all accounts together. With many accounts above 50 TB, Azure can look up to a few percent
too dear. A customer with discounts pays less than the list
prices, and then a saving is too high. The page says so.

**Data to move**: all disks in full, the storage of databases, and all blobs, as an upper estimate for one copy. What Microsoft charges for it is
not priced here.

**Not in the price**: snapshots and backups, load balancers, public addresses and other network parts, data transfer, requests, keys, work and
downtime, both sides at the same time. They are listed as codes.

**Hours**: AWS prices are for 730 hours. The bill is for the real month, 672 to 744 hours. For a month of 31 days the AWS side is about 2 percent too low, and
for one of 30 days about 1 percent too high.

## What a real account must confirm

1. The meter categories. The names here are the `serviceName` of Microsoft's price list. A wrong name moves cost to "not analysed" and never loses it.
2. The tier names of the metric, such as `Cool` and `Untiered`.
3. That RDS prices storage from 20 GiB. AWS's price list says 5 GB. How large a database server can be (16 TiB in the price list) can also be out of date.
4. How many databases one RDS for SQL Server instance can hold for each class, that only io2 can be attached to several servers, and the 128 KB
   minimum of S3. AWS's documentation could not be read from here.
