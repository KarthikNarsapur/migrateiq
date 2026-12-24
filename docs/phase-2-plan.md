# Phase-2 plan: Azure to AWS

Status: **approved by the owner on 2026-12-24, with the recommended choices of section 7. Stage 1 is in progress.** Connecting an Azure
account (stage 6) still needs its own approval. `CLAUDE.md` wins over anything in this file.

## 1. What the customer gets

One report that shows what the Azure estate costs today, what it would cost on AWS, which AWS service and size replaces each
resource, what cannot move as it is, and how much data has to move. It uses the same page, PDF and CSV style as AWS to AWS.

Saving money while staying on Azure is not part of this phase.

## 2. How we read the Azure estate

As in Phase-1, one read-only collector writes one file, and nobody waits a day.

| Way | How | Access we get |
|---|---|---|
| **File upload** (first) | The customer runs our script in Azure Cloud Shell, downloads one file and uploads it | None |
| **Connect Azure** (later, own security design) | The customer gives our application a read-only role on the subscriptions they choose | Read-only |

| What | Source | Permission |
|---|---|---|
| Servers, disks, databases, storage accounts | Azure Resource Graph, across subscriptions and regions at once | Reader |
| CPU and free memory of servers | Azure Monitor platform metrics. Microsoft lists available memory as a platform metric of a VM, so no agent should be needed | Reader or Monitoring Reader (to confirm) |
| Cost | Cost Management Query | Cost Management Reader or Reader |

Memory matters: with it, servers can be sized on real use more often than in AWS to AWS, where memory needs an agent.

Resource Graph sends no result for something the person may not read, and gives no error. The script must therefore list the
subscriptions it read, and the report must name them, so that a missing one is noticed.

## 3. What we reuse and what is new

| Part | Reuse | New |
|---|---|---|
| Upload, malware scan, queue, history, deletion, tenant isolation | All | A third kind of assessment |
| Server sizing (`core/sizing.py`) | Yes: it needs vCPU, memory, disk, use and operating system | vCPU and memory of each Azure size. The price list does not have them, so the script reads them from Azure's list of VM sizes |
| AWS prices | All snapshots of Phase-0 and Phase-1 | - |
| Script | Its rules and tests: listed calls only, listed fields only, checksum | A script for Azure |
| Azure prices | - | Only as a fallback when the customer has no cost data |

## 4. Mapping, first wave

| Azure | AWS | Note |
|---|---|---|
| Virtual machines | EC2 | Sized on measured use. Azure Hybrid Benefit is shown, because Windows and SQL licences change the AWS price |
| Managed disks | EBS | gp3 by default; fast disks by their IOPS and throughput |
| Azure SQL Database and Managed Instance | RDS for SQL Server | Not one to one. DTU sizes have no fixed vCPU figure, so they are an estimate with low confidence |
| Azure Database for PostgreSQL and MySQL | RDS for PostgreSQL and MySQL | |
| Blob storage | S3 | By access tier |

Every other service is shown with its Azure cost and "not analysed", as in Phase-1. Second wave: load balancers, NAT, public
addresses, Azure Files, snapshots and data transfer. Third wave: AKS, App Service, Functions, Cosmos DB and Redis.

## 5. Rules that keep the figures honest

- Today's cost is what the customer pays, after discounts. Costs are also read with reservations and savings plans spread
  over their use, so that a reserved server does not look free.
- The Azure bill can be in another currency than USD. We never invent a rate: the file holds Azure's own USD figure if Azure
  gives one. Otherwise we use the rate in Microsoft's price list, which gives the same meter in USD and in the customer's
  currency, and the report names the rate and its date.
- Only services that have both an Azure cost and an AWS price are compared. The rest is listed beside the total.
- Data leaving Azure has a one-time cost. Whether Microsoft waives it, and on what conditions, is checked before it is printed.

- Azure's price list is public and needs no sign-in (checked 2026-12-24). Two traps: a reservation shows the price of the
  whole term although its unit says "1 Hour", and the savings plan price of a database is for one vCore although the row can
  be for several.

## 6. Security

- The file rules of Phase-1 hold: no subscription or tenant IDs, also not inside resource IDs; no tags except what the owner
  allows; no connection strings, keys, extensions' settings or custom data of servers.
- The script never prints or stores the Cloud Shell sign-in token.
- Connecting an Azure account comes last and needs its own approval. The aim is no stored secret: AWS can issue a short-lived
  token that Microsoft Entra ID trusts. Whether this works for an application used by many customers still has to be proven.
- No new always-on AWS service. A stage that adds more than 2 USD a month stops for the owner.

## 7. Decisions of the owner, 2026-12-24

| # | Decision | Decided |
|---|---|---|
| 1 | Which way first | The script and file upload. Connecting Azure afterwards |
| 2 | First services | The five of section 4 |
| 3 | One file covers | All subscriptions that the customer chooses, not one file for each. Azure customers often split one estate over many |
| 4 | An Azure account for a real test | Needed before customers use it. A small one with a server, a disk, a database and a storage account is enough |

## 8. Stages

1. Script and file reader. 2. Azure list prices as a fallback. 3. Mapping and cost. 4. Page and reports.
5. Real test on the owner's Azure account. 6. Connect Azure. 7. Second wave of services.

## 9. Checked in Microsoft's documentation on 2026-12-24

- A cost query allows two groupings and two sums, 12 queries in 10 seconds, 60 a minute and 600 an hour for each tenant,
  if each asks for one month. With 100 subscriptions a run needs 300 or more. It can group by
  resource, so the cost of one server is exact and not a share, unlike in AWS to AWS.
- Reader or Cost Management Reader can see costs, but an Enterprise Agreement customer's administrator can switch that off
  ("AO view charges"). The report then has no real cost.
- CPU and available memory of a server are platform metrics, but only as averages. We ask for averages of 15 minutes.
- Servers of a scale set in "uniform" mode are not in the list of servers, so scale sets are read as well.
- Cloud Shell has Python 3.9 and signs in by itself. A session ends after 20 minutes without activity, and files are lost
  without storage.

Still open, for the real test: whether a cost query returns USD, and how reliable available memory is. A user reported that the
host's figure was far lower than the guest's.

The market: AWS Marketplace lists a free Azure to AWS assessment by a partner. Ours has to win on price detail and honest totals.
