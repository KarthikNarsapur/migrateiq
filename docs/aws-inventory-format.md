# AWS inventory file, version 2

Written by the collector (`collector/migrateiq_collect.py`) and read by
`backend/src/migrateiq/core/aws_inventory.py`. This file is the contract between them. Why it exists is in
`docs/phase-1-plan.md`.

One UTF-8 JSON object per AWS account, file name `migrateiq-aws-inventory.json`, at most 10 MiB.
**Every field below is required and no other field is allowed.** "or null" is written where a value can be
missing. Numbers are JSON numbers and never NaN or infinite. Text never contains control or invisible
format characters: the collector removes them, and the reader refuses a file that has one. **Money and usage are decimal strings**, such as
`"9.3049"` or `"-13.18"`, never exponents: at most 12 digits before and 10 after the point. Times are UTC, `YYYY-MM-DDTHH:MM:SSZ`.

**Version 1** is the same without `created_at` on disks and databases. The reader still accepts it, and takes the dates as
not known. Each version has exactly its own fields.

## Top level

| Field | Value |
|---|---|
| `format` | `"migrateiq-aws-inventory"` |
| `version` | `2` |
| `collector_version` | `"1.1.0"` style |
| `label` | Name chosen by the customer, 1 to 64 characters |
| `collected_at` | Time |
| `regions` | List, at most 60 |
| `servers` | List, at most 5,000 |
| `disks` | List, at most 20,000 |
| `databases` | List, at most 2,000 |
| `buckets` | List, at most 10,000 |
| `commitments` | List, at most 2,000 |
| `cost` | Object |

Over a limit, the collector stops with a clear message. It never cuts a list silently.

## `regions[]`

`region` (code), `unread` (list of the parts that could not be read there: any of `servers`, `disks`, `cpu`,
`memory`, `databases`, `buckets`, `commitments`; empty when all were read). A Region appears once, and every
enabled Region appears. Savings Plans belong to the whole account: if they cannot be read, every Region lists
`commitments`. A `region` in the lists below must be one of these, except for buckets.

## `servers[]` (EC2 instances that are not terminated)

| Field | Value |
|---|---|
| `id` | `i-...` |
| `name` | The `Name` tag, up to 256 characters, or null |
| `region` | Region code |
| `state` | `pending`, `running`, `stopping`, `stopped`, `shutting-down` |
| `type` | `t2.medium` |
| `platform` | EC2 `PlatformDetails`, such as `Linux/UNIX` |
| `operation` | EC2 `UsageOperation`, such as `RunInstances` |
| `tenancy` | `default`, `dedicated`, `host` |
| `lifecycle` | `on-demand`, `spot`, `other` |
| `launched_at` | Time |
| `cpu` | Usage object or null |
| `memory` | Usage object or null (CloudWatch agent only) |

**Usage object**, in percent from 0 to 100: `hours` (hours with data, 1 to 336: the last 14 days), `average` (mean
of the hourly averages), `p95` (95th percentile, nearest rank, of the hourly maximums), `maximum`.
The collector lowers anything above 100 to 100. Null when there is no data. The reader decides whether the hours are enough.

## `disks[]` (EBS volumes)

`id` (`vol-...`), `region`, `type` (`gp2`, `gp3`, `io1`, `io2`, `st1`, `sc1`, `standard`), `size_gib` (integer),
`iops` (integer or null), `throughput_mibps` (integer or null), `state` (`creating`, `available`, `in-use`,
`deleting`, `deleted`, `error`), `attached_to` (list of server ids, empty when attached to nothing; an id may be
missing from `servers`), `created_at` (EBS `CreateTime`, a time or null).

## `databases[]` (RDS and Aurora)

| Field | Value |
|---|---|
| `id` | Instance or cluster identifier |
| `kind` | `instance` or `cluster` |
| `cluster_id` | Identifier of the cluster an instance belongs to, or null |
| `region`, `engine`, `engine_version`, `status` | As RDS gives them |
| `class` | `db.t3.medium`, or null for a cluster without one |
| `multi_az` | true or false |
| `licence` | RDS `LicenseModel`, or null |
| `storage_type` | Text or null |
| `storage_gib` | Number or null. For Aurora, the volume in use, on the cluster only |
| `iops`, `throughput_mibps` | Integer or null |
| `created_at` | RDS `InstanceCreateTime` or `ClusterCreateTime`. Time or null |
| `cpu` | Usage object or null (instances only) |

A Multi-AZ cluster that is not Aurora can report its storage on the cluster **and** on each of its instances. A reader
must not add them together.

## `buckets[]`

`name`, `region` (or null when not known), `storage` (list of `class`, the CloudWatch `StorageType` such as
`StandardStorage`, and `size_bytes`, an integer), `objects` (integer or null).

## `commitments[]`

`kind` (`savings_plan`, `reserved_server`, `reserved_database`), `region` (or null), `description` (Savings
Plan type, or instance type or database class), `product` (platform or engine, or null), `count` (integer or null),
`hourly_commitment` (decimal string for a Savings Plan, null for the reserved kinds), `payment` (text), `ends_at` (time or null). Active ones only.

## `cost`

| Field | Value |
|---|---|
| `status` | `available`, `not_enabled` (never opened), `denied`, `no_data`, `error` |
| `month` | `YYYY-MM`, the last full month, or null unless `available` |
| `currency` | `USD`, or null unless `available` |
| `lines` | List, at most 20,000 |
| `adjustments` | List, at most 50 |
| `servers_by_payment` | List, at most 5,000 |

- A **line** is `region` (as Cost Explorer gives it, such as `ap-south-1`, `global`, `NoRegion`), `service`,
  `usage_type`, `amortized` (decimal string), `net_amortized` (decimal string or null) and `usage` (decimal string).
  Lines may repeat; the reader adds them up. Lines cover usage and commitment fees, **not** credits, refunds, taxes or separate discount records.
- An **adjustment** is `type` (the Cost Explorer record type, such as `Credit`) and `amount` (decimal string): every record
  type that is not in the lines. Discounts listed here are already inside `net_amortized`, so never subtract them again.
- `servers_by_payment`: list, at most 5,000, of `region`, `usage_type`, `operation`, `purchase` (the Cost
  Explorer purchase type), `amortized`, `usage`. EC2 instance hours only. These are parts of the lines, not extra cost.

## Limits and refusals

The reader refuses the whole file when any rule here is broken, so the collector checks the same rules.

**Text**

- The limits count characters before spaces at the ends are removed.
- At most 256 characters: server `name`, `platform` and `operation`; database `id` and `cluster_id`; bucket `name`;
  commitment `description` and `product`; `service`, `usage_type`, `operation` and `purchase` in `cost`.
- At most 64 characters: every other free text, including `label`, `type`, `class`, `engine`, `engine_version`,
  `status`, `licence`, `storage_type`, `payment`, and `region` and adjustment `type` in `cost`.
- No text is empty or only spaces, except the server `name`, where that means the same as null.
- Forbidden characters are the Unicode categories `Cc` (control, including tab and line breaks), `Cf` (format,
  including zero-width and direction marks), `Cs` (surrogates), `Zl` (U+2028) and `Zp` (U+2029). All others are allowed,
  including private-use (`Co`) and unassigned (`Cn`) ones.
- Text may start with `=`, `+`, `-` or `@`. Any CSV or XLSX export must escape it.

**Fixed forms**

- Server and disk ids: `i-` or `vol-`, then 8 or 17 characters from `0-9a-f`.
- Region codes outside `cost`: lower case, such as `ap-south-1` or `us-gov-west-1`.
- `collector_version`: three numbers of 1 to 4 digits, joined by points.

**Numbers**

- At most 32 characters each. A field described as an integer has no point and no exponent.
- `size_gib`: 1 to 1,000,000. `storage_gib`: 0 to 1,000,000.
- `iops` and `throughput_mibps`: 0 to 10,000,000. Commitment `count`: 1 to 10,000,000.
- `size_bytes` and `objects`: 0 to 10^18.
- `hourly_commitment` is not negative. Other decimal strings may be.
- `average` and `p95` are at most 0.01 above `maximum`.

**Lists**

- `regions`: at least 1. `attached_to`: at most 16. `storage` of a bucket: at most 50.
- No repeats in `unread` or `attached_to`.
- Unique: each Region; server `id` and disk `id` in a Region; database `id` in a Region and `kind`. A database `id`
  that contains `ACCOUNT` may repeat.

**Values that must agree**

- `cost.month` is the month before `collected_at`, in UTC.
- When `cost.status` is not `available`, `month` and `currency` are null and the three lists are empty.
- A commitment's `ends_at`, when not null, is after `collected_at`.
- A database of kind `instance` has a `class`. One of kind `cluster` has null for `cluster_id` and `cpu`.

**Whole file**

- No byte order mark and no repeated field name in an object.
- At most 300,000 objects and lists together, and 600,000 commas outside text. A file with real AWS names reaches
  10 MiB first.

Not a refusal: `servers_by_payment` above the lines by more than 0.01, in `amortized` or `usage`, for a Region and
usage type. AWS can restate a month between two requests, so the reader only adds a warning.

## Privacy

No account IDs, ARNs, IP addresses, user names, environment variables, user data or tags other than `Name`.
The collector replaces its own account ID, and any other 12-digit number that stands alone, with `ACCOUNT` in
every text field, never in number or decimal fields. Two bucket names can become equal that way, so the reader does
not require unique bucket names. The reader does not trust the redaction: it does the same again.
