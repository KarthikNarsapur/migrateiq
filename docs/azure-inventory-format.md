# Azure inventory file, version 1

Written by the Azure collector (`collector/migrateiq_collect_azure.py`) and read by
`backend/src/migrateiq/core/azure_inventory.py`. This file is the contract between them. Why it exists is in
`docs/phase-2-plan.md`.

One UTF-8 JSON object, file name `migrateiq-azure-inventory.json`, at most 20 MiB. It covers all subscriptions that the
customer chose. **Every field below is required and no other field is allowed.** "or null" is written where a value can be
missing. The rules for numbers, text, money and times are those of `aws-inventory-format.md`: JSON numbers are never NaN or
infinite, text has no control or invisible characters, money is a decimal string with at most 12 digits before and 10 after the
point, times are `YYYY-MM-DDTHH:MM:SSZ` in UTC. The reader trims texts and puts them in Unicode form NFC.

## What is never in the file

- Subscription, tenant and other GUIDs. A subscription is `s1`, `s2` and so on. Any other GUID in a text becomes `ID`.
- Tags, IP addresses, administrator names, custom data, user data, extension settings, connection strings and keys.
- The sign-in token.

## IDs

A resource's `id` is `<subscription key>/<resource group>/<name>` in lower case, and for a SQL database or pool
`<subscription key>/<resource group>/<server>/<name>`. At most 400 characters. The subscription key at its start is one of
`subscriptions`. A GUID in it becomes `ID`, the only upper case. An ID is unique in its list, but not in the file: a server and a
disk can have the same one. When two in a list would be equal, the collector adds `-2`, `-3` and so on, in the
order of Azure's own IDs, and uses the result everywhere. Examples: Kubernetes disks named `pvc-<guid>`, a SQL pool and a database
with the same name on one server, a PostgreSQL and a MySQL server with the same name.

Only GUIDs with dashes are replaced. 32 hexadecimal characters without dashes cannot be told from a hash.

A `region` is Azure's short name in lower case, such as `centralindia` or `global`: letters and digits, 1 to 32 characters.

## Top level

| Field | Value |
|---|---|
| `format` | `"migrateiq-azure-inventory"` |
| `version` | `1` |
| `collector_version` | `"1.0.0"` style |
| `label` | Name chosen by the customer, 1 to 64 characters |
| `collected_at` | Time |
| `subscriptions` | List, 1 to 100 |
| `servers` | List, at most 5,000 |
| `scale_sets` | List, at most 2,000 |
| `disks` | List, at most 20,000 |
| `databases` | List, at most 5,000 |
| `storage_accounts` | List, at most 5,000 |

Over a limit, the collector stops with a clear message. It never cuts a list silently.

## `subscriptions[]`

| Field | Value |
|---|---|
| `key` | `s1` to `s100`, unique |
| `name` | Text, at most 64 characters |
| `unread` | Parts that could not be read, or only in part, without duplicates: `servers`, `scale_sets`, `disks`, `databases`, `storage_accounts`, `sizes`, `usage`, `cost` |
| `cost` | Object, see below |

Azure's list leaves out what the person may not read and gives no error for it. A role on only part of a subscription can
therefore give a short list that nothing marks as short. The page and the report say so.

`cost` is in `unread` exactly when its status is `denied` or `error`.

## `servers[]`: virtual machines

| Field | Value |
|---|---|
| `id` | ID |
| `name` | Text, at most 256 |
| `region` | Region |
| `state` | `running`, `stopped` (still billed), `deallocated`, or `other` |
| `size` | Such as `Standard_D4s_v5`, at most 64 characters |
| `vcpus` | Whole number, 1 to 10,000, or null when Azure's list of sizes does not have it |
| `memory_gib` | Number above 0, at most 100,000, or null. Null exactly when `vcpus` is null |
| `architecture` | `x64`, `arm64`, or null |
| `gpus` | Whole number, 0 to 100 |
| `os` | `windows`, `linux`, or `unknown` |
| `image` | Publisher, offer and SKU joined by `/`, at most 256 characters, or null. Only for images of the Marketplace |
| `licence` | Azure's `licenseType`, at most 64 characters, such as `Windows_Server` (the customer brings the licence), or null |
| `sql_edition` | Edition of SQL Server when Azure knows of one on this server, `unknown` when it gives only the licence, or null |
| `sql_licence` | `PAYG`, `AHUB`, `DR`, or null. Null when `sql_edition` is null |
| `spot` | Boolean |
| `scale_set` | Boolean: whether the server belongs to a scale set |
| `created_at` | Time, or null |
| `cpu`, `memory` | Usage, or null |

**Usage** is an object with `hours` (whole number, 1 to 336), `average`, `p95` and `maximum`, percent from 0 to 100, from the last 14
days. Azure offers only averages for these metrics, so the collector asks for averages of 15 minutes: `p95` and `maximum` are taken
from those, and a shorter peak does not show. `hours` is the number of quarter hours with data divided by 4, rounded up. The window is exactly 14 days, from a whole hour. `memory`
is 100 minus Azure's available memory in percent; its maximum comes from the least memory available.

## `scale_sets[]`

Only those whose servers are not in `servers` (Azure's "uniform" mode), so nothing is counted twice.

`id`, `name`, `region`, `size`, `vcpus`, `memory_gib`, `architecture`, `gpus`, `os`, `licence`, `spot` as for a server, and
`count`: number of servers when the file was made, whole number, 0 to 10,000.

## `disks[]`: managed disks

| Field | Value |
|---|---|
| `id`, `name`, `region` | As above |
| `type` | Azure's SKU name: `Standard_LRS`, `StandardSSD_LRS`, `StandardSSD_ZRS`, `Premium_LRS`, `Premium_ZRS`, `PremiumV2_LRS`, `UltraSSD_LRS` |
| `size_gib` | Whole number, 1 to 1,000,000 |
| `tier` | Such as `P30`, or null |
| `iops`, `throughput_mibps` | Whole numbers, 0 to 10,000,000, or null. What Azure provisioned |
| `state` | Azure's state in lower case, at most 64 characters, such as `attached`, `unattached` or `reserved` |
| `attached_to` | List of server `id`s, at most 16, without duplicates. It can name a server that is not in `servers`. For a server of a uniform scale set it is the `id` of the scale set |
| `created_at` | Time, or null |

## `databases[]`

| Field | Value |
|---|---|
| `id`, `name`, `region` | As above |
| `kind` | `sql_database`, `sql_pool`, `sql_managed_instance`, `postgresql`, `mysql` |
| `pool_id` | `id` of the pool that a SQL database is in, or null. Only a `sql_database` can have one. It can name a pool that is not in the file |
| `state` | Azure's text in lower case, at most 64 characters, or null |
| `engine_version` | Text, at most 64, or null |
| `sku`, `tier` | Texts, at most 64, such as `GP_Gen5` and `GeneralPurpose` |
| `capacity` | Number above 0, or null: vCores or DTUs as in `capacity_unit` |
| `capacity_unit` | `vcores`, `dtus`, or null. Null exactly when `capacity` is null |
| `serverless` | Boolean |
| `memory_gib` | Number above 0, or null. Only known for PostgreSQL and MySQL |
| `storage_gib` | Number, 0 to 1,000,000, or null. The most it can hold or what is provisioned, not what is used |
| `iops` | Whole number, 0 to 10,000,000, or null |
| `high_availability` | Boolean: a standby in this Region that the customer pays for or that Azure spreads over zones |
| `replicas` | Whole number, 0 to 100: copies that the customer pays for and that are not entries of their own, such as the high-availability replicas of Hyperscale. 0 for copies that the price of the tier includes. A replica that is an entry of its own is not counted here |
| `nodes` | Whole number, 1 to 100. Above 1 only for a PostgreSQL elastic cluster. `capacity`, `memory_gib`, `storage_gib` and `iops` are for one node |
| `licence` | `LicenseIncluded`, `BasePrice` (the customer brings the licence), or null |
| `created_at` | Time, or null |

A database in a pool has null `capacity`, and so has a dedicated SQL pool (data warehouse), whose size is in another unit. A
negative maximum size of Azure becomes null, and so does the storage of a Hyperscale named replica, which shares that of its primary. The
storage of a database in a pool is part of the storage of the pool: never add the two. `capacity` is at most 1,000,000 and `memory_gib` at most 100,000. The system database `master` is left out.

## `storage_accounts[]`

| Field | Value |
|---|---|
| `id`, `name`, `region` | As above |
| `kind`, `sku` | Azure's texts, at most 64, such as `StorageV2` and `Standard_LRS` |
| `default_tier` | `Hot`, `Cool`, `Cold`, `Premium`, or another text of Azure, at most 64, or null |
| `data_lake` | Boolean: hierarchical namespace |
| `blobs` | List of `{"tier", "size_bytes"}`, at most 20, tiers unique, or null when it could not be read. Tier is a text of at most 64; size a whole number, 0 to 10^18 |

## `cost` of a subscription

The last full calendar month, before tax, from Cost Management, with reservations and savings plans spread over their use
("amortized").

| Field | Value |
|---|---|
| `status` | `available`, `no_data`, `denied`, or `error` |
| `month` | `YYYY-MM`, or null |
| `currency` | Three capital letters, or null |
| `lines` | List, at most 5,000 |
| `charges` | List, at most 200 |
| `resources` | List, at most 50,000 |

With any status but `available`, `month` and `currency` are null and the lists are empty. With `available`, both are present
and `lines` is not empty.

- **`lines[]`** add up to the whole cost of the subscription: `service` and `region_name` (Azure's own texts, at most 256, empty
  text becomes `unassigned`), `amount`, `usd`. Each pair of service and region name occurs once.
- **`charges[]`** is the same total, split another way: `charge` (such as `Usage` or `UnusedReservation`), `pricing` (such as `OnDemand`,
  `Reservation`, `SavingsPlan` or `Spot`), `amount`, `usd`. Texts of at most 64. Each pair occurs once.
- **`resources[]`** is the same total once more: `list` (the list of this file that holds the resource, such as `servers`), `id`,
  `category` (Azure's meter category, at most 256), `amount`, `usd`. The resource is in that list and in this subscription.
  Everything else has `list` and `id` null and is added up for each category. Each combination occurs once.

Empty texts of Azure, or only spaces, become `unassigned` in all three.

`amount` is in `currency`. `usd` is Azure's own figure in USD, or null. It is null in all entries of a subscription or in none.
Amounts can be negative.

The three lists are three questions to Azure. The reader does not refuse a file whose totals differ, because Azure can add to a
month between them: it gives the warning `cost_lists_differ` when two totals differ by more than 1 percent of the smaller one and more than 1 unit of
the currency.

It gives `commitments_without_cost` when all charges with pricing `Reservation`, or all with `SavingsPlan`, together are below 1 unit of the currency:
pay-as-you-go accounts get neither the purchase nor its share of a cost, so the total is too low. It gives `month_not_final` when
the file was collected in the first five days of a month, because Microsoft can still change the month before.

## Consistency rules of the reader

Besides the types and limits: unique IDs in each list; every subscription key in an ID exists; `pool_id` starts with the same
subscription key; the "exactly when" rules above; `month` is the month before `collected_at`; `p95` and `average` are not above `maximum` (0.01 allowed); a duplicate or unknown
field refuses the file. One bad value refuses the whole file. The error names the place, never the content.
