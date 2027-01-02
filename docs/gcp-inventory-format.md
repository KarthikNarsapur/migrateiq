# Google Cloud inventory file, version 1

Written by the Google Cloud collector (`collector/migrateiq_collect_gcp.py`) and read by
`backend/src/migrateiq/core/gcp_inventory.py`. This file is the contract between them. Why it exists is in
`docs/phase-3-plan.md`.

One UTF-8 JSON object, file name `migrateiq-gcp-inventory.json`, at most 20 MiB. It covers all projects that the customer
chose. **Every field below is required and no other field is allowed.** "or null" is written where a value can be missing.
The rules for numbers, text, money and times are those of `aws-inventory-format.md`: JSON numbers are never NaN or infinite,
text has no control or invisible characters, money is a decimal string with at most 12 digits before and 10 after the point and
never an exponent, times are `YYYY-MM-DDTHH:MM:SSZ` in UTC. The reader trims texts and puts them in Unicode form NFC.

How sure a fact about Google is: **[A]** read in Google's API descriptions (`https://<service>.googleapis.com/$discovery/rest`),
**[C]** checked on a page of `docs.cloud.google.com`, both on 2026-12-28. **[N]** not verified: the real test must show it. Rules
without a mark are our own decisions.

## What is never in the file

- Project IDs and numbers, billing account IDs, commitment IDs, e-mail addresses. Numbers of organisations and folders, except for one that the script
  never sees and that someone used in a name: it sees only those given with `--organization` or `--folder`, and the folders below them.
- Labels, tags, metadata, startup scripts, descriptions, IP addresses, host names, service accounts, passwords and keys.
- The names of projects that the customer did not choose. The sign-in token. The name of the BigQuery table.

**Replacements** by the collector, in `name` fields, in the name parts of an ID and of a licence, and in the texts of the bill,
in this order. They are not made in regions, zones, types and keys. In the `config` of Spanner they are made only when it begins with
`custom-`, as all configurations made by a customer do [A].

| Found | Becomes |
|---|---|
| ID or number of any project that the script has seen, and number (8 digits or more) of a folder or organisation that it has seen, longest first, upper or lower case, also inside a word | `PROJECT` |
| E-mail address, also with letters outside ASCII such as `ü` or Hindi: `[A-Za-z0-9._%+\x80-\U0010ffff-]+@[A-Za-z0-9\x80-\U0010ffff-]+(\.[A-Za-z0-9\x80-\U0010ffff-]+)+`. Everything outside ASCII counts as a letter | `EMAIL` |
| GUID with dashes. Billing account ID (three groups of 6 hexadecimal characters, joined by `-` or by `_`, with no letter or digit beside it) | `ID` |

The reader repeats the last two rows, as a second line of defence. It cannot recognise a project ID or number, so that is the duty of
the collector alone.

## Keys, IDs and places

A project is `p1` to `p500`, a billing account `b1` to `b100`. A resource's `id` has these parts, joined by `/`, at most 400
characters, in lower case except for the three replacement words:

| List | `id` |
|---|---|
| `servers`, `node_groups` | `<project key>/<zone>/<name>` |
| `disks` | `<project key>/<zone>/<name>`, or with the region in place of the zone for a disk in two zones |
| `sql_instances`, `alloydb_clusters`, `commitments` | `<project key>/<region>/<name>` |
| `alloydb_instances` | `<project key>/<region>/<name of the cluster>/<name>`. Without its last part it is the `id` of the cluster |
| `spanner_instances` | `<project key>/<config>/<name>` |
| `buckets` | `<project key>/<location>/<name>` |

An ID is unique in its list, but not in the file: a boot disk normally has the name of its server. The
collector goes through a list in the order of the original names. When an ID is already in use after the replacements, it adds `-2`, or the
next number whose result is not in use in the list, and uses the result everywhere.
A `name` is the name in Google, 1 to 256 characters, with the replacements but without such a number.

Regions, zones and locations: lower-case letters, digits and `-`, 1 to 32 characters. Where Google gives a URL, take the part after the
last `/`. The region of a zone is the zone without its last `-` part: `asia-south1-a` is in `asia-south1`.

"**Code**" below means Google's own word in lower case: letters, digits, `-`, `_`, 1 to 64 characters. "**Capital code**" is Google's word
unchanged: it begins with a capital letter, then capital letters, digits and `_`, at most 64 characters. New words of Google in such a field
do not refuse the file. Whoever maps them must treat an unknown word as "no mapping".

## Top level

| Field | Value |
|---|---|
| `format` | `"migrateiq-gcp-inventory"` |
| `version` | `1` |
| `collector_version` | `"1.0.0"` style |
| `label` | Name chosen by the customer, 1 to 64 characters |
| `collected_at` | Time |
| `projects` | List, 1 to 500 |
| `billing_accounts` | List, at most 100: the bill |
| `price_items` | List, at most 10,000 |
| `servers` | List, at most 5,000 |
| `disks` | List, at most 20,000 |
| `sql_instances` | List, at most 5,000 |
| `alloydb_clusters` | List, at most 1,000 |
| `alloydb_instances` | List, at most 5,000 |
| `spanner_instances` | List, at most 1,000 |
| `buckets` | List, at most 10,000 |
| `commitments` | List, at most 2,000 |
| `node_groups` | List, at most 1,000 |

Over a limit, or above 20 MiB, the collector stops with a clear message that suggests fewer projects in one file. It never cuts a list silently.

## `projects[]`

Projects with `state` `ACTIVE` in `projects.search` (Resource Manager v3 [A]) that have billing. A project whose `billingEnabled` is false in
`projects.getBillingInfo` [A] is left out.

| Field | Value |
|---|---|
| `key` | `p1` to `p500`, unique |
| `name` | `displayName`, at most 64 characters. If it is empty: the key |
| `billing_account` | Key of an entry of `billing_accounts`, from `billingAccountName` [A]. Null when `getBillingInfo` failed: the project is then in the file |
| `unread` | Parts that could not be read, or only in part, without duplicates, see below |

`billing_account` is in `unread` exactly when `billing_account` is null.

| Part in `unread` | What is missing |
|---|---|
| `servers`, `disks`, `sql_instances`, `spanner_instances`, `buckets`, `commitments`, `node_groups` | The list with this name |
| `alloydb` | `alloydb_clusters` or `alloydb_instances` |
| `managed_groups` | `managed_group` of the servers: null can then mean "not known" |
| `kubernetes` | `kubernetes` of the servers: false can then mean "not known" |
| `sizes` | vCPU and memory of servers or databases (`machineTypes`, `tiers`), or the type of a node group |
| `usage` | `cpu` and `memory` of the servers |
| `storage_used` | `storage_used_bytes`, and `sizes` of the buckets |
| `billing_account` | The billing account |

A place that Google names in `unreachables` or `unreachable` counts as "only in part". A service that is switched off in the project counts as
read, with an empty list. Cloud Monitoring is the exception: when it is switched off, `usage` and `storage_used` are in `unread`, because the resources
exist and only their figures are missing. The bill has its own `status` and is not in `unread`. Projects that the person may not see are missing, and nothing marks
that: the page and the report say so.

## `servers[]`: Compute Engine instances

From `instances.aggregatedList` (Compute v1 [A]). All instances of the answer are in the list.

| Field | Value and source |
|---|---|
| `id`, `name`, `region`, `zone` | `name`, `zone` |
| `state` | From `status`: `RUNNING` is `running`; `TERMINATED` and `STOPPED` are `stopped`; `SUSPENDED` is `suspended`; all others (`PENDING`, `PROVISIONING`, `STAGING`, `STOPPING`, `PENDING_STOP`, `SUSPENDING`, `REPAIRING`, `DEPROVISIONING`) are `other` |
| `machine_type` | Code: last part of `machineType`, such as `n2-standard-4` or `n2-custom-4-8192` |
| `vcpus` | `guestCpus` of that type in the same zone, whole number, 1 to 10,000, or null. From `machineTypes.aggregatedList`, or `machineTypes.get` for types that are not in that list, such as custom ones |
| `memory_gib` | `memoryMb` of the type divided by 1,024, above 0, at most 100,000, or null. Null exactly when `vcpus` is null |
| `custom` | Boolean: `machine_type` has the part `custom` between dashes, or begins with it |
| `shared_core` | Boolean: `isSharedCpu` of the type. If the type could not be read: whether it is `e2-micro`, `e2-small`, `e2-medium`, `f1-micro`, `g1-small` or begins with `e2-custom-micro-`, `e2-custom-small-` or `e2-custom-medium-` |
| `architecture` | `architecture` of the type: `X86_64` is `x64`, `ARM64` is `arm64`, else null |
| `gpus` | Accelerators, TPUs too, whole number, 0 to 1,000: sum of `guestAccelerators[].acceleratorCount`. If that list is empty: sum of `accelerators[].guestAcceleratorCount` of the type |
| `gpu_type` | Code: the first `acceleratorType` (last part) or `guestAcceleratorType`. Null exactly when `gpus` is 0 |
| `local_ssd_gib` | Sum of `diskSizeGb` of the attached `disks[]` with `type` `SCRATCH`, whole number, 0 to 10,000,000 |
| `os` | `windows`: an attached disk with `boot` true has the feature `WINDOWS` in `guestOsFeatures[].type`, or a licence of the project `windows-cloud`. Else `linux`: a licence of one of the Linux projects below. Else `unknown` |
| `licences` | List, at most 32, without duplicates, sorted: from `disks[].licenses` of all attached disks, `<project>/<licence name>`, each at most 256 characters, such as `windows-cloud/windows-server-2022-dc` |
| `spot` | Boolean: `scheduling.provisioningModel` is `SPOT`, or `scheduling.preemptible` is true |
| `sole_tenant` | Boolean: `scheduling.nodeAffinities` has an entry with `operator` `IN` |
| `managed_group` | `<project key>/<zone or region>/<name>` of the managed instance group, with the form and replacements of an ID, or null |
| `kubernetes` | Boolean: a node of Google Kubernetes Engine |
| `created_at` | `creationTimestamp`, or null |
| `cpu`, `memory` | Usage, or null |

- **vCPU of a shared-core type** is what the server sees. What it may use all the time is less [C]: `e2-micro` 0.25, `e2-small` 0.5, `e2-medium`
  1 (each shows 2), `f1-micro` 0.2, `g1-small` 0.5 (each shows 1). Its `cpu` is most likely a share of that smaller figure, since Google allows
  values above 100 percent there [N]. The mapping must not read a low `cpu` of such a server as idle vCPUs.
- **Linux projects** [C]: `almalinux-cloud`, `centos-cloud`, `cos-cloud`, `debian-cloud`, `fedora-coreos-cloud`, `linux-sql-cloud`, `oracle-linux-cloud`,
  `rhel-cloud`, `rhel-sap-cloud`, `rocky-linux-accelerator-cloud`, `rocky-linux-cloud`, `suse-byos-cloud`, `suse-cloud`, `suse-sap-cloud`, `ubuntu-os-cloud`,
  `ubuntu-os-pro-cloud`.
- **Licences that cost money** [C]: SQL Server is in `windows-sql-cloud` and `linux-sql-cloud`, with names such as `sql-server-2022-standard`; the edition is
  `enterprise`, `standard`, `web` or `express` in the name. Red Hat is in `rhel-cloud` and `rhel-sap-cloud`, SUSE in `suse-cloud` and `suse-sap-cloud`. A name that
  ends in `-byol` or has `-byos`, and all of `suse-byos-cloud`, means that the customer brings the licence.
- **`managed_group`**: for each group of `instanceGroupManagers.aggregatedList`, `listManagedInstances` (or the same call of `regionInstanceGroupManagers`)
  gives the `instance` URLs. It is a POST request, but only reads: Google offers it with the scope `compute.readonly` [A]. The metadata of a server also names
  its group, but is never asked for.
- **`kubernetes`**: a second `instances.aggregatedList` with the filter `labels.goog-gke-node:*`, asking only for the `id` of the instances. Google puts this label on
  every node [C], and the filter form is documented [A]. So no label reaches the script. That it also finds Autopilot nodes is [N].

**Usage** is the object of the Azure file: `hours` (whole number, 1 to 336), `average`, `p95` and `maximum`, percent from 0 to 100, from the last 14 days. The
window is exactly 14 days and ends on a whole hour. From `projects.timeSeries.list` (Monitoring v3 [A]) with `alignmentPeriod` `900s`, once with `ALIGN_MEAN` and
once with `ALIGN_MAX`:

- `average` is the mean of the quarter-hour averages. `p95` is the 95th percentile, nearest rank, **of the quarter-hour averages**, as for Azure. `maximum`
  is the highest quarter-hour maximum, so here it is a true peak.
- `hours` is the number of quarter hours with data divided by 4, rounded up. Null in place of the object when there is no data.
- Values above 100 become 100. If `average` or `p95` is above `maximum`, `maximum` is raised to it.
- `cpu`: metric `compute.googleapis.com/instance/cpu/utilization` [C], a share where 1 is 100 percent: times 100.
- `memory`: `agent.googleapis.com/memory/percent_used` with the metric label `state` = `used` [C], already in percent. If the server has none:
  `compute.googleapis.com/instance/memory/balloon/ram_used` divided by `.../ram_size`, times 100, which only E2 servers have [C]. Else null.
- The server is found by the resource label `instance_id` [C], which is `id` in the list of instances.

## `disks[]`: Persistent Disk and Hyperdisk

From `disks.aggregatedList` (Compute v1 [A]). Local SSDs are not here.

| Field | Value and source |
|---|---|
| `id`, `name`, `region` | `name`, and `region` or the region of `zone` |
| `zones` | One zone (`zone`), or two (`replicaZones`) for a disk with a copy in a second zone |
| `type` | Code: last part of `type`. Known: `pd-standard`, `pd-balanced`, `pd-ssd`, `pd-extreme`, `hyperdisk-balanced`, `hyperdisk-balanced-high-availability`, `hyperdisk-extreme`, `hyperdisk-throughput`, `hyperdisk-ml` |
| `size_gib` | `sizeGb`, whole number, 1 to 10,000,000. Google writes GB and means GiB [N] |
| `iops`, `throughput_mibps` | `provisionedIops`, `provisionedThroughput`, whole numbers, 0 to 10,000,000, or null when Google gives none. **Only what is provisioned.** The collector never writes a speed that follows from the size |
| `in_storage_pool` | Boolean: `storagePool` is set. Such a disk has no cost of its own capacity: the pool has it |
| `state` | Code: `status`, such as `ready` |
| `attached_to` | `id`s of servers from `users`, at most 2,500 [C, Hyperdisk ML], without duplicates. It can name a server that is not in `servers` |
| `created_at` | `creationTimestamp`, or null |

## `sql_instances[]`: Cloud SQL

From `instances.list` (SQL Admin v1 [A]). An instance with `instanceType` `ON_PREMISES_INSTANCE` is only a description of a server elsewhere and is left out.
The field `rootPassword` is never asked for.

| Field | Value and source |
|---|---|
| `id`, `name`, `region` | `name`, `region` |
| `engine` | From the start of `databaseVersion`: `postgresql`, `mysql`, `sqlserver`. All words of the API begin with one of these [A]. For any other, the instance is left out and `sql_instances` is in `unread` |
| `version` | Capital code: `databaseVersion`, such as `POSTGRES_16` or `SQLSERVER_2022_STANDARD`. The edition of SQL Server is the last part: `STANDARD`, `ENTERPRISE`, `EXPRESS`, `WEB` |
| `edition` | Code: `settings.edition`: `enterprise`, `enterprise_plus`, `developer`. Null when missing or `EDITION_UNSPECIFIED` |
| `role` | From `instanceType`: `CLOUD_SQL_INSTANCE` is `primary`, `READ_REPLICA_INSTANCE` is `read_replica`, `READ_POOL_INSTANCE` is `read_pool`, `GREEN_INSTANCE` (the copy during a blue-green change) is `green`. Anything else is `primary` |
| `primary_id` | `id` of the instance that `masterInstanceName` names (its part after the last `:`), or null. Null when it is in another project or cannot be found. Always null for `primary`. It can name an instance that is not in the file |
| `state` | `running`: `state` is `RUNNABLE` and `settings.activationPolicy` is not `NEVER`. `stopped`: `RUNNABLE` and `NEVER`. Else `other` |
| `tier` | `settings.tier`, at most 64 characters, such as `db-custom-2-7680` or `db-perf-optimized-N-8` |
| `vcpus` | From `tier`, see below, whole number, 1 to 10,000, or null |
| `memory_gib` | `RAM` of the tier in `tiers.list` (bytes) divided by 2^30, above 0, at most 100,000. For `db-custom-…`: MB / 1,024, from `tier`, see below. Else null |
| `shared_core` | Boolean: `tier` is `db-f1-micro` or `db-g1-small` |
| `storage_type` | Code: `settings.dataDiskType`: `pd_ssd`, `pd_hdd`, `hyperdisk_balanced`. Null when missing |
| `storage_gib` | `settings.dataDiskSizeGb`, provisioned, whole number, 0 to 10,000,000, or null |
| `storage_used_bytes` | Newest value of the metric `cloudsql.googleapis.com/database/disk/bytes_used` [C], or null |
| `iops`, `throughput_mibps` | `settings.dataDiskProvisionedIops`, `settings.dataDiskProvisionedThroughput`, as for disks |
| `standby` | Boolean: `settings.availabilityType` is `REGIONAL` |
| `nodes` | `nodeCount` for a read pool, 1 to 1,000. 1 for all others |
| `created_at` | `createTime`, or null |

For a `tier` that begins with `db-custom-`, the **last two** numbers are vCPU and MB: `db-custom-2-7680` has 2 vCPUs and 7.5 GiB, `db-custom-N4-2-4096` has 2 and
4 [C]. The reader refuses other values, but null is allowed. For all other tiers, `vcpus` is the last part between dashes that is only digits: `db-n1-standard-2` has 2,
`db-perf-optimized-N-8` has 8. Null when there is none, as for the shared-core tiers. `tiers.list` gives memory but no vCPU [A].

A replica is an entry of its own, so there is no count of replicas: the replicas of an instance are the entries with its `id` in `primary_id`. The standby
is not an entry. `vcpus`, `memory_gib` and `storage_gib` are for one node, without the standby.

## `alloydb_clusters[]`

From `projects.locations.clusters.list` with the location `-` (AlloyDB v1 [A]).

| Field | Value and source |
|---|---|
| `id`, `name`, `region` | Last part of `name`; its location. Not `displayName` |
| `version` | Capital code: `databaseVersion`, such as `POSTGRES_16`, or null |
| `role` | `clusterType`: `SECONDARY` is `secondary`, all others `primary` |
| `state` | `READY` is `running`; `STOPPED` is `stopped`; else `other`. Google keeps `READY` when all instances are stopped [A] |
| `trial` | Boolean: `subscriptionType` is `TRIAL` |
| `storage_used_bytes` | Newest value of the metric `alloydb.googleapis.com/cluster/storage/usage` [C], found by its resource labels `location` and `cluster_id`, or null. AlloyDB has no provisioned size |
| `created_at` | `createTime`, or null |

## `alloydb_instances[]`

From `projects.locations.clusters.instances.list` for each cluster. The cluster must be in the file.

| Field | Value and source |
|---|---|
| `id`, `name`, `region` | As for the cluster |
| `role` | `instanceType`: `READ_POOL` is `read_pool`, `SECONDARY` is `secondary`, else `primary` |
| `state` | `READY` is `running`, `STOPPED` is `stopped`, else `other` |
| `machine_type` | Code: `machineConfig.machineType`, or null |
| `vcpus` | `machineConfig.cpuCount`, of one node, or null |
| `memory_gib` | `memoryMb` / 1,024 of the Compute Engine type with the name in `machine_type`, in any zone of the region, or null. The API of AlloyDB has no memory figure [A], and that both are equal is [N] |
| `standby` | Boolean: not a read pool, and `availabilityType` is not `ZONAL`. When it is empty, Google means `REGIONAL` for a primary [A] |
| `nodes` | `readPoolConfig.nodeCount` for a read pool, 1 to 1,000. 1 for all others, without the standby |
| `created_at` | `createTime`, or null |

A read pool has `standby` false.

## `spanner_instances[]`

From `projects.instances.list` (Spanner v1 [A]).

| Field | Value and source |
|---|---|
| `id`, `name` | Last part of `name` |
| `config` | Last part of `config`, with the replacements only if it begins with `custom-`, at most 64 characters, such as `regional-asia-south1` or `nam3` |
| `region` | Exactly what follows `regional-` at the start of `config`. Null for all others |
| `edition` | Code: `standard`, `enterprise`, `enterprise_plus`. Null when missing or `EDITION_UNSPECIFIED` |
| `processing_units` | `processingUnits`; if missing, `nodeCount` times 1,000. Whole number, 0 to 100,000,000, or null |
| `autoscaling` | Boolean: `autoscalingConfig` is set |
| `free` | Boolean: `instanceType` is `FREE_INSTANCE` |
| `state` | Code: `state` |
| `storage_used_bytes` | Newest values of the metric `spanner.googleapis.com/instance/storage/used_bytes` [C], added over all databases and storage classes, or null |
| `created_at` | `createTime`, or null |

## `buckets[]`: Cloud Storage

From `buckets.list` (Storage v1 [A]).

| Field | Value and source |
|---|---|
| `id`, `name` | `name` |
| `location` | `location` in lower case, such as `asia-south1`, `us` or `nam4` |
| `location_type` | Code: `locationType`: `region`, `dual-region`, `multi-region` [C]. `zone` exists too, for Rapid Bucket; the exact word is [N] |
| `default_class` | Capital code: `storageClass`, such as `STANDARD`, `NEARLINE`, `COLDLINE`, `ARCHIVE` |
| `autoclass` | Boolean: `autoclass.enabled` |
| `sizes` | List of `{"storage_class", "kind", "size_bytes"}`, at most 40, or null when it could not be read |
| `created_at` | `timeCreated`, or null |

`sizes` has the newest value of each series of the metric `storage.googleapis.com/storage/v2/total_bytes` [C], as `size_bytes`, rounded to whole bytes, 0 to 10^18. The bucket is found by
the resource label `bucket_name`. `storage_class` is the metric label with this name (a capital code), which can also be `REGIONAL`, `MULTI_REGIONAL` or
`DURABLE_REDUCED_AVAILABILITY`: older words that Google prices apart. `kind` comes from the metric label `type`: `live-object` is `live`, `noncurrent-object` is `noncurrent`,
`soft-deleted-object` is `soft_deleted`, `multipart-upload` is `multipart` [C], all others `other`. Each pair of class and kind occurs once; equal ones are added.

An empty list means that the request worked and Google had no figure: Google does not track empty buckets [C], and measures once a day, so a new bucket has none either.

## `commitments[]`: resource-based commitments

From `regionCommitments.aggregatedList` (Compute v1 [A]). Those with the status `EXPIRED` or `CANCELLED` are left out.

| Field | Value and source |
|---|---|
| `id`, `name`, `region` | `name`, `region` |
| `state` | `status`: `active`, `not_yet_active`, `creating` |
| `category` | `MACHINE` is `machine`, `LICENSE` is `licence`, else `unknown` |
| `type` | Capital code: `type`, such as `GENERAL_PURPOSE_N2`. `TYPE_UNSPECIFIED` when missing |
| `months` | `TWELVE_MONTH` is 12, `THIRTY_SIX_MONTH` is 36, else null. 1 to 120 |
| `vcpus`, `gpus`, `local_ssd_gib` | Sums of `resources[].amount` for the types `VCPU`, `ACCELERATOR`, `LOCAL_SSD` (GB), whole numbers, 0 to 10,000,000 |
| `memory_gib` | The same for `MEMORY`, which is in MB [A], divided by 1,024. 0 to 10,000,000 |
| `licences` | `licenseResource.amount`, or 0 |
| `auto_renew` | Boolean: `autoRenew` |
| `starts_at`, `ends_at` | `startTimestamp`, `endTimestamp`, or null |

**Spend-based commitments are not in this list.** No call of the plan gives them, so their end date is not known. The bill shows only that they exist, by their fees.

## `node_groups[]`: sole-tenant nodes

From `nodeGroups.aggregatedList` (Compute v1 [A]).

| Field | Value and source |
|---|---|
| `id`, `name`, `region`, `zone` | `name`, `zone` |
| `state` | Code: `status` |
| `node_type` | Code: `nodeType` of the template that `nodeTemplate` names, such as `n2-node-80-640`, or null. From `nodeTemplates.aggregatedList` [A] |
| `nodes` | `size`, whole number, 0 to 1,000 |
| `created_at` | `creationTimestamp`, or null |

Google bills the nodes, and nothing more for the vCPU and memory of the servers on them [C].

## `price_items[]`

Every price item (Google: SKU) that a line of the bill names. Each once, for all billing accounts together.

| Field | Value and source |
|---|---|
| `id` | `sku.id`: three groups of 4 letters or digits, joined by `-` |
| `service_id` | `service.id`, same form. Compute Engine is `6F81-5844-456A` [C]. Use it, not the name, to recognise a service |
| `service` | `service.description`, 1 to 256 characters |
| `name` | `sku.description`, 1 to 256 characters |

Longer texts are cut. An empty `service` or `name` becomes `unassigned`. When one ID has several names in the month, the first in alphabetical order is used. A row of the
bill whose `sku.id` or `service.id` is empty or has another form has no price item: its `price_item` is null.

## `billing_accounts[]`: the bill

One entry for each billing account that a chosen project names, and for the one whose table the customer gave with `--billing-table`. The bill is that of **the last full
calendar month**, the month before `collected_at` in UTC, read from Google's export to BigQuery. The names of tables, fields, credit types and cost types below are [C].

| Field | Value |
|---|---|
| `key` | `b1` to `b100`, unique |
| `status` | See below |
| `month` | `YYYY-MM`, or null |
| `currency` | `currency`, three capital letters, or null. More than one currency in the rows: status `error` |
| `first_usage`, `last_usage` | Smallest and largest `usage_start_time` of the month in the whole table, for all projects, without rows of an earlier month. Both or none are null |
| `other_projects` | Boolean: the month also has rows of projects that are not in this file. Their cost is not in `lines` and not in `total`. Null without lines |
| `total` | Money in `currency`, or null |
| `total_usd` | Money in USD, or null |
| `lines` | List, at most 60,000 |
| `counted` | List, at most 10,000 |
| `notes` | List, each value once: what the collector could not do for this bill. See "What the reader refuses and what it only reports" |

### Status

| `status` | Meaning |
|---|---|
| `available` | Read from the detailed export, table `gcp_billing_export_resource_v1_<account ID>` |
| `standard_only` | The detailed table is missing or has no row for the month, and the standard one, `gcp_billing_export_v1_<account ID>`, has some. Total and services are exact, but no line has a resource |
| `no_export` | No table found in the projects that the script may read. The person may also lack the right to see it, and the script cannot tell the two apart |
| `no_data` | A table was found, but it gives no line for the month: it has no row that belongs in this file, or only rows whose lines are left out because they are zero and have no resource |
| `denied` | A table was found or named, and Google refused to let the script read it |
| `not_asked` | The export is too large: the BigQuery request would read more than the limit of 100 GiB. Or the requests of the run need more than 1 TiB together, and the customer did not agree |
| `error` | Anything else, such as two currencies, or a bill for which the file has no room |

The account ID at the end of a table name can have `_` in place of `-`. With both tables, the detailed one is used; the two are never mixed. With `available` and `standard_only`,
`month`, `currency`, `other_projects` and `total` are present and `lines` is not empty. With the others, all fields but `key` and `status` are null or an empty list.
With `standard_only`, `counted` and `notes` are empty and `list` and `id` are null in all lines.

### Which rows

Rows with `invoice.month` equal to the month (Google writes `YYYYMM`), so that the figures match the invoice as Google advises [C], and with a `project.id` that is
one of the chosen projects or empty. Not chosen by the time of use: that would mix two invoices.

The collector reads the whole table. Only when that is above the limit, it reads the detailed export from one month before the month on, by the day of loading
(`_PARTITIONTIME`), and rows that have no such day yet. Whether Google puts every late row within that margin is [N], so such a bill can lack a few costs. It
has the note `late_costs_missing`. The collector does the same when the owner of the table has set that no query may read all of it.

### `lines[]`

Each row of the bill is in **exactly one** line. Rows are added up when all six of these are equal, and the combination occurs once:

| Field | Value and source |
|---|---|
| `project` | Key of the project of `project.id`, or null when it is empty. It need not belong to this billing account now: a project can move |
| `list`, `id` | The list of this file that holds the resource, and its `id` there. Both null when there is none |
| `price_item` | `id` in `price_items`, or null |
| `region` | `location.region`; if empty, `location.location`, in lower case. Null when both are empty or have another form |
| `kind` | See below |

and have

| Field | Value and source |
|---|---|
| `amount` | Sum of `cost`: with negotiated prices, **before** all credits. Positive: the customer pays. It can be negative, for a correction |
| `usd` | The same in USD, or null |
| `credits` | List of `{"type", "amount", "usd"}`, at most 20, each type once |

**`kind`**: the first row of this table that fits. `cost_type` is compared in lower case.

| `kind` | Rows |
|---|---|
| `tax` | `cost_type` is `tax` |
| `rounding` | `cost_type` is `rounding_error` |
| `adjustment` | `cost_type` is `adjustment` |
| `other` | `cost_type` is anything else but `regular`, or empty |
| `earlier_month` | `usage_start_time` is before the month began in the time zone `America/Los_Angeles`, by which Google cuts its months [C]: late use and corrections |
| `commitment_fee` | `LOWER(sku.description) LIKE 'commitment%'`, the test of Google's own example [C]. Resource-based and spend-based |
| `usage` | The rest |

**Resource.** `usage`, `earlier_month` and `adjustment` can have one from any list, and `commitment_fee` one from `commitments` only; for the other kinds the collector writes null.
`project` is then the project of the ID. A fee that Google puts on another project than that of the commitment keeps its own `project` and has no resource. Whether
Google names the commitment on a fee at all is [N]: null is normal.
From `resource.global_name`; if empty, `resource.name` with the zone or region of the row. In the detailed export, Compute Engine and AlloyDB fill both,
Cloud SQL, Spanner and Cloud Storage only `global_name` [C]. The form of `global_name` is not documented. We expect that of Google's list of resource names [C for that list, N for the export]:

| List | Expected end of `global_name` |
|---|---|
| `servers` | `//compute.googleapis.com/projects/…/zones/<zone>/instances/<name or number>` |
| `disks` | `…/zones/<zone>/disks/<name or number>`, `…/regions/<region>/disks/<name or number>` |
| `node_groups` | `…/zones/<zone>/nodeGroups/<name or number>` |
| `commitments` | `…/regions/<region>/commitments/<name or number>` |
| `sql_instances` | `//cloudsql.googleapis.com/projects/…/instances/<name>` |
| `alloydb_clusters`, `alloydb_instances` | `//alloydb.googleapis.com/projects/…/locations/<region>/clusters/<cluster>` and `…/instances/<name>` |
| `spanner_instances` | `//spanner.googleapis.com/projects/…/instances/<name>` |
| `buckets` | `//storage.googleapis.com/<name>` |

A number is compared with the `id` that Google gives the resource. A resource that is not in the lists of this file, such as a server deleted during the month, gives a line without
a resource: its cost is never lost, and it is in `counted`.

**Too many lines.** When a bill has more lines than the file can hold, the collector adds the smallest `usage` lines of resources to the line with the same project,
price item, region and kind but without a resource, until it fits. The size of a line is its `amount`, before credits. Lines without any cost come first. Each resource
keeps its largest line, and the total stays exact. If a line with a cost was added up, the bill has the note `small_costs_merged`. These costs are not in `counted`,
because their resources are in the file. The screen says how many there are, and their sum. A bill that still does not fit has the status `error`.

**Lines without a project**: support, some taxes, and commitment fees that Google does not attribute to a project [C]. With `other_projects` true, such a line can be for other
projects too.

A line without a resource whose `amount` and credits are all zero, in both currencies, is left out. One with a resource stays: its cost is known to be zero.

### Credits

`type` is `credits.type`, a capital code. If it is empty or has another form: `UNKNOWN`. `amount` is the sum of `credits.amount`: **negative when it lowers the bill**, as Google writes
it. A type whose sum is zero in both currencies is left out.

| `type` [C] | What it is | Belongs to the price |
|---|---|---|
| `SUSTAINED_USAGE_DISCOUNT` | Automatic discount for servers that run most of the month | Yes |
| `COMMITTED_USAGE_DISCOUNT` | Resource-based commitment. The fee is a line of kind `commitment_fee` | Yes, together with the fee |
| `COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE` | Spend-based commitment in the older form. The same | Yes, together with the fee |
| `FEE_UTILIZATION_OFFSET` | Spend-based commitment in the newer form: a credit **on the fee**. The servers already have the lower price. What is left of the fee is the unused part | Yes |
| `DISCOUNT`, `SPENDING_BASED_DISCOUNT` | Contract discount above a spending threshold. The second name is only in an example of Google | Yes |
| `FREE_TIER`, `SUBSCRIPTION_BENEFIT`, `RESELLER_MARGIN` | Free amounts, long subscriptions, discount for resellers | Yes |
| `PROMOTION` | Free trial, promotions and other one-time credits: a form of payment | **No.** It ends |

An unknown type counts as "belongs to the price", with a warning: Google then looks cheaper, never the saving larger than it is.

### Rounding, USD and the total

- Every amount of every row becomes `NUMERIC` in BigQuery **before** it is added: `CAST(cost AS NUMERIC)`, 9 decimals, half away from zero [C]. After that nothing is rounded
  again, so sums are exact in any order.
- USD of a row is `CAST(cost / currency_conversion_rate AS NUMERIC)`, and the same for each credit. The rate is Google's own, from USD to `currency` [C]. We never use another rate.
- For the currency `USD` the rate is always 1, whatever the row says: `usd` equals `amount` in every line and credit, `total_usd` equals `total`, and none is ever null. If a row that is not zero has no rate above 0 in another currency, `usd` is null **everywhere** in this billing account, with
  `total_usd`. So USD is in all amounts of an account or in none.
- In another currency, `usd` and `amount` of one line can have different signs, or only one can be zero: Google sets a new rate every month [C], so a line can add rows with different rates, and
  each row is rounded in both currencies. The reader does not refuse that.
- Money is written as a plain decimal string, never as a JSON number and never with an exponent.

**The one rule: `total` is the sum of `amount` of all lines plus the sum of `amount` of all their credits, exactly, to the last digit.** The same holds for `total_usd` and `usd`.
The collector takes both totals from a sum over all chosen rows in BigQuery, not from its own lines, so the rule proves that no row was lost or counted twice. The reader refuses a file that
breaks it. Always add decimals, never binary floating-point numbers.

| Figure | Sum of `amount` and credits of |
|---|---|
| Invoice of the chosen projects | All lines: `total` |
| Real cost of a month, to compare with AWS | Kinds `usage` and `commitment_fee`, with all credits but `PROMOTION` |
| Shown beside it, not compared | `PROMOTION` credits, and the kinds `tax`, `earlier_month`, `adjustment`, `rounding`, `other` |

The reader offers this for each line: `net` (after all credits), `lasting` (after all but the one-time ones) and `one_time`, and the first two in USD.

**Commitment fees and servers.** A server with a `COMMITTED_USAGE_DISCOUNT` looks almost free, because its fee is elsewhere. Spreading the fee is the job of the mapping, not of the
collector: the file has only what Google billed. What it needs is here: the fee (`price_item`, `region`, `project`) and the credits of the servers. With shared commitments, Google
already puts a part of the fee on each project that uses them; without sharing, the fee is in the project of the commitment; the rest has no project [C].

**Which kind of commitment a fee is for** follows from what the file already has. It is spend-based if one of these is true:

- its `price_item` is in the tables of old and new fee SKUs on Google's page `docs.cloud.google.com/docs/cuds-migration` [C],
- it has a `FEE_UTILIZATION_OFFSET` credit [C]. A new fee that nothing used may have none,
- the name of the price item has `Commitment - dollar based`, as in Google's example `Commitment - dollar based v1: GCE` for the older form [C],
- the `service_id` of the price item is not that of Compute Engine: only Compute Engine has resource-based commitments [C].

Else treat it as resource-based. The name of such a fee, such as `Commitment v1: …`, is [N]. In Google's examples `subscription.instance_id` of a fee is the same as
`consumption_model.applied_subscription_instance_id` of the usage it covers [C]. That shows which usage belongs to which commitment, not which kind it is, so it is not in the file.

### `counted[]`

What the bill shows and no list of this file has: `project` (key or null), `service` (as in `price_items`) and `count`, the number of different `resource.global_name` in rows of
kind `usage` that gave a line without a resource. 1 to 10^9. Rows without a resource name do not count, and services without any are not here. Each pair of project and service occurs once.
Their cost is in `lines`. Without a detailed export, the script does not know that these exist.

## What the reader refuses and what it only reports

Besides the types and limits, it refuses the whole file for one bad value. The error names the place, never the content. The rules over several values:

- A duplicate or unknown field. IDs and keys that are not unique in their list. A project, billing account, price item or resource of a line, or the cluster of an AlloyDB instance, that the
  file does not have. The project of an ID, of `attached_to` and of a line must be in `projects`.
- The place in an ID differs from `zone`, `region`, `config` or `location`. A zone that does not begin with its region.
- `vcpus` or `memory_gib` that differ from a `db-custom-` tier (0.01 GiB allowed). A Spanner `region` that does not follow from `config`.
- The "exactly when" rules. A `managed_group` or `primary_id` in another project, a group in another region, an instance that is its own primary, more than one node outside a read pool, a commitment that
  ends before it starts, `p95` or `average` above `maximum` (0.01 allowed).
- In the bill: `month` is not the month before `collected_at`; `first_usage` after `last_usage`, or not between the first day of the month and the end of the first day of the next one, in UTC; the rules for each
  status; a resource on a kind that has none, or a fee with a resource that is not a commitment; USD in only some amounts; `usd` that differs from `amount` when the currency is USD; lines that do not add up to the total.

These are warnings of a billing account:

| Warning | When |
|---|---|
| `month_incomplete` | No data for the first or the last day of the month: `first_usage` is on or after the 2nd at 08:00 UTC, or `last_usage` is before 08:00 UTC on the last day, or both are null |
| `month_not_final` | The file was made on day 1 to 5 of a month. Google makes the invoice early in the next month [C]; the 5 days are our choice |
| `unknown_credit` | A credit type that is not in the table above |
| `no_usd` | The bill has no USD |
| `late_costs_missing` | In `notes`: only the newest part of the export was read, so a few late costs can be missing |
| `small_costs_merged` | In `notes`: small costs are in the file without their resource, so the cost of a resource can be a little too low. The total is exact |

A first export to a dataset in the multi-region EU or US fills in the month before, within up to five days, oldest data first. With a dataset in a single region it starts on the day of
switching on [C]. `month_incomplete` shows both cases. It also shows for an account that is new or idle.

## Not verified, for the real test

- The form of `resource.global_name`, and whether disks have rows of their own.
- Where the sustained use discount appears: one page of Google calls it a separate line for the whole billing account, the page of the export a credit on the rows of a price item. Both fit in the format, but in
  the first case the credit is on a line without a resource, and the servers look more expensive than they are.
- What the CPU metric of a shared-core server is a share of. Whether the Kubernetes filter finds Autopilot nodes.
- The memory of AlloyDB nodes. The word for zonal buckets. GB as GiB for disks.
- Whether the fee of a resource-based commitment names the commitment, and the text of its price item.
- That Viewer roles are enough for `listManagedInstances` and `nodeTemplates.aggregatedList`, which the plan does not list.
