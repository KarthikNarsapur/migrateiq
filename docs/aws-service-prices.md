# Prices for AWS to AWS

What the customer runs today is priced from `backend/src/migrateiq/core/service_prices/<region>.json`,
one file for each of the 35 Regions. `scripts/build_service_prices.py` builds them from AWS's public price
list, and `backend/src/migrateiq/core/service_prices.py` reads them. The savings and
move calculations of an AWS account assessment use them (`docs/aws-assessment-api.md`). The migration assessment keeps its own files (`core/price_snapshots`), which this does not change.

## Refresh

```bash
python3 scripts/build_service_prices.py
```

No AWS account is needed. It downloads about 11 GB and keeps only the results (about 21 MB; about 5 MB
compressed). The files are sealed, carry the source `aws-price-list`, and are refused 35 days after
`generated_at`, by the same code as the price snapshots. Refresh both together, and the Azure list prices (`scripts/build_azure_prices.py`, `azure-move.md`). Never edit one by hand.

## Contents

| Data | Found by | Unit |
|---|---|---|
| EC2 on demand, every type sold in the Region, shared tenancy | Instance type and `UsageOperation`: `RunInstances` (Linux), `:0002` (Windows), `:0010` (RHEL), `:000g` (SUSE) | Hour |
| Size: vCPU, memory in GiB, `x86_64` or `arm64`, current generation or not | EC2 type or RDS class | For one server |
| Compute and EC2 Instance Savings Plans, 1 and 3 years, all three payments | The same | Hour of use |
| Standard Reserved Instances, EC2 and RDS, 1 and 3 years | The same, or the database key | Upfront for the term, plus hour |
| RDS and Aurora on demand | Class, engine, licence, deployment (single, Multi-AZ, cluster, Aurora I/O-Optimized) | Hour. Multi-AZ and cluster prices cover all servers |
| RDS and Aurora storage, IOPS, throughput, backup, Serverless v2 | Engine, deployment, item | GB-month, IOPS-month, MiBps-month, I/O, ACU-hour |
| EBS volumes and snapshots | Item, such as `gp3_gb_month` | As above. AWS lists throughput per GiBps; we divide by 1,024 |
| S3 storage | CloudWatch `StorageType` | GB-month, with tiers |
| Data transfer to the internet and to each other Region | Target | GB, with tiers |
| Data transfer between zones of the Region | `transfer`, `zones` | GB, as billed for each direction |
| Load balancers: application, network, gateway and classic | `load_balancer`, such as `application_hour` | Hour; capacity unit hour (`_lcu_hour`); classic also GB |
| NAT gateways, for one zone and regional | `nat_gateway`, such as `hour` or `regional_gb` | Hour, GB processed |
| Public IPv4 addresses | `public_address`: `in_use_hour`, `idle_hour` | Hour |
| EFS storage, throughput and data access | `file_system`, such as `ia_gb_month` | GB-month, MiBps-month, GB |

An EBS `gp3` volume includes 3,000 IOPS and 125 MiBps. The price is for what is above that.
This is for EBS only. RDS `gp3` has its own, larger baseline, which is not confirmed here. Do not use the EBS
baseline to compute a cost for extra RDS `gp3` IOPS or throughput.

The last five are read with `unit_price(group, item)`. `BILLED_ITEMS` leads from Cost Explorer's service and usage
type (without the Region's prefix, `USAGE_PREFIX`) to the group and item. **These names are not yet confirmed on a real bill, and neither are the billed units**, such as MiBps-hours or
MiBps-months. Before using a price, compare the billed amount for one unit with the list price of the Region it was billed in.

EFS lists Infrequent Access twice: `ia_gb_month` for file systems with Bursting or Provisioned throughput, and the cheaper
`ia_elastic_gb_month` for Elastic throughput. Rounding small files up to 128 KB is billed as a usage type of its own, at the
price of its class in every Region that lists it. Where a Region does not list it, we use the price of the class.

## Rules for callers

- **`None` means not priced.** Show the item as not priced, never as zero.
- **`NoCharge` means there is nothing to pay**, such as I/O on Aurora I/O-Optimized. It is not a missing price.
- **A commitment can cost more than on demand.** This is real in the price list for some RHEL and SUSE servers
  and SQL Server databases. Compare before recommending one.
- **"Current generation" is AWS's own label, and it is generous:** EC2 `t2`, `m4` and `c4` are marked current. Do not
  use it alone to decide what to upgrade.
- The first 100 GB a month to the internet are free for the whole account. They are not taken off.
- **A usage type can stand for several items.** `LoadBalancerUsage` and `LCUUsage` do not tell the kind of load balancer, and
  `ETDataAccess-Bytes` does not tell reads from writes, which cost about twice as much. `BILLED_ITEMS` then names
  every item that has a price here. Never take the first one.
- **Those items are not always all.** Where `coverage_gaps` says "operation not covered" for the usage type, it can also be a kind that
  has no price here, such as an Envoy load balancer, which costs more. Do not say "at most" from the highest item then.
- S3 tiers count the account's total in the Region. The `io2` tiers count each volume.

## Gaps

Each file names its own gaps in `coverage_gaps`, and a `-` in a row is a rate that AWS does not list. If AWS
lists two prices for one thing, neither is used. The ones to know:

- **SQL Server on newer RDS classes** (such as `db.m7i`, `db.r7i`): AWS bills the licence separately, per vCPU, so
  the class price alone would be too low. It is left out.
- **The size of a class is that of the engines priced here.** SQL Server on the newer classes has half the vCPU.
- The architecture of some RDS classes, such as `db.m8gd` and `db.r8gd`, is not in the price list. It is `None`,
  not guessed from the name.
- EC2 images with SQL Server, RHEL with HA, Ubuntu Pro or a customer's own Windows licence; dedicated servers.
- RDS Custom, Db2 through AWS Marketplace, SQL Server with the customer's own media, RDS Extended Support.
- RDS storage in a few Regions where the price differs by engine, such as Multi-AZ magnetic storage in London.
- **NAT gateways in `sa-west-1`:** not in the price list.
- **EFS One Zone and One Zone Infrequent Access** in 12 Regions: not in the price list.
- **Load balancer operation `LoadBalancing:Envoy`** (14 Regions): a kind that we do not cover. On a bill it has the same usage
  types as the others, so each file of these Regions names it.
- **Transfer to other Regions, from the bill:** the list prices are here, but a billed usage type such as
  `APS3-USE1-AWS-Out-Bytes` names the target by a short code that `BILLED_ITEMS` does not know. It cannot be priced yet.
- Load balancer trust stores and reserved capacity units, NAT gateways with provisioned bandwidth, contiguous IPv4 blocks, early
  deletion from EFS Archive, load balancers on Outposts.
- Convertible Reserved Instances, Database Savings Plans, S3 requests and retrieval, EBS Multi-AZ volumes.
