# AWS cost optimisation: how it is calculated

The approved rules are in `docs/phase-1-plan.md`, sections 3 and 4. The code is pure calculation.
`services/aws_advice.py` calls it, and `docs/aws-assessment-api.md` has the result:

- `core/aws_costs.py`: `compute_costs(inventory, prices)` gives the monthly cost of each resource. Amounts are exact.
- `core/aws_optimise.py`: `find_savings(inventory, costs, prices)` gives the suggestions, rounded to cents.

`prices` maps each Region to its file from `load_service_prices`. If `customer_presentable` is false, the result must
not be shown (`CLAUDE.md`, rule 13).

## Cost of each resource

**With a bill** (the last full month, after the customer's discounts when every line has that amount):

- Each line belongs to a Region, a service and a usage type. The names are in tables at the top of `aws_costs.py`.
- It is shared over the resources that match it now: disks and buckets by size, extra IOPS and throughput by amount,
  databases by hours and, for different engines in one class, by list price.
- Server hours are first split by operating system and by how they were paid for. A server gets the hours since its last
  start. One that was started after the month gets the part of the month that it runs now, see below. If all servers
  of a type were started again and the bill has all their hours, they count as always on. Databases get their hours from
  the CPU data, and a Multi-AZ cluster uses the data of its instances.
- A server started after the month, or a database, for which nobody can tell gets what the others leave, at most one
  month. These can be the hours of a deleted one, so its changes are options outside the total (`SkipReason.HOURS_UNCLEAR`), and it
  gets no commitment.
- When the bill has too few hours for all databases of a class, one of them is new. Each gets its part, which is less
  than it costs now, and a reservation is suggested for as many as ran a whole month at most. The hours are unclear if
  there are two engines, or if the line cost more than the list price: then a dearer one is gone, and the discount of
  the others is not known.
- **A disk or database that was created after the month gets nothing of the bill**, and one created within it gets at most the
  part of the month since then (`created_at`, file version 2).
- A server has no creation date, and `launched_at` changes at every start. If it was last started after the month and all
  its disks were created after the month, it counts as new and gets nothing. If in truth its disks were replaced, too
  little is claimed, never too much. An old disk proves nothing: it can be attached to a new server. So it is not used
  as the age of the server.
- A disk that existed for at least 80 % of the month (`MIN_BILLED_SHARE`) counts as having a full month, at what the bill
  has for it. Nothing is scaled up to a full month.
- A file of version 1 has no dates. If the bill has less than 80 % of the GB-months that the disks of a type need now,
  some are new or have grown, and nobody knows which. So when one disk has grown a lot, all disks of its type in the
  Region go to the list price.
- Below 80 % in either way (`AwsCosts.disks_new`) the bill does not say what a disk costs a month. Its suggestions then use the list
  price, have the note `LIST_PRICE`, and are options outside the total, because today's total does not have that cost.
- No share is above its list price, because a dearer engine or operating system that is gone may be in the same line.
- What is left is **unmatched**, with a reason: another service, an unknown usage type, a commitment fee, no resource
  (deleted, stopped or restarted), or cannot be split. Data transfer is shown by where it went. Resources and unmatched parts add up to the bill exactly.

**Without a bill:** list prices, 730 hours a month, marked as estimated. Every confidence is one level lower.
Servers and databases cost the part of the month that they run, and only those that run all the time get a commitment.
When nobody can tell, the cost is for a full month, and changes are options (`HOURS_UNCLEAR`).

**The part of the time a machine runs:**

- A server that was last started two weeks ago or more was never off since, so it is always on, also without CPU data.
- When all CPU data of a server are from after a later start, it may be new. From a full week on it counts as always on.
  Before that nobody can tell.
- Otherwise it is the hours with CPU data, of the last 336: AWS has a value for each hour in which a machine runs, so 140
  are 300 of 720. Without CPU data nobody can tell. Databases have no date of the last start, so this is the only rule for them.

`None` means "not priced" or "not in the bill", never zero. Credits have their own field and are never taken off.

## Suggestions

| Suggestion | In the main total | Confidence |
|---|---|---|
| Smaller server or database, or a newer, cheaper type | Yes, one for each resource | Medium |
| `gp2` to `gp3` | Yes | High |
| Volume attached to nothing | Yes | Medium |
| Compute Savings Plan for servers, 1 year, no upfront | Yes, one for the account | Medium |
| Reserved Instances for databases, 1 year, no upfront | Yes, one for each class and engine | Medium |
| The same for 3 years, or with a payment upfront where AWS sells nothing else | No, instead of the first | Low |
| Smaller size that is too small for the highest peak, such as a nightly job | No | Low |
| Graviton | No, instead of the main suggestion | Low |
| Disks of a stopped server | No: we do not know why it is stopped | Low |
| S3 Standard to Standard-IA | No: we do not know how often it is read | Low |
| Load balancer or NAT gateway with no traffic in 14 days | Yes | Medium |
| The same for a classic load balancer | No: AWS only estimates its traffic | Low |
| Elastic IP address attached to nothing | Yes | High |
| Elastic IP address of a stopped server | No: we do not know why it is stopped | Low |
| Snapshots over 90 days old whose disk is gone | No: the file has the size of the disk, not of the snapshot | Low |
| EFS Standard to Infrequent Access | No: we do not know how often it is read | Low |

- The saving is **what the customer pays, times the ratio of two list prices**, so their discount stays in.
- A discount is known for a whole line only. Where it may belong to one way of paying, or to one engine, all of it is
  put on the on-demand hours in question: the lowest price they can have.
- If the list price of the new type is not below what is paid today, the change saves only when today's discount also
  applies to the new type. Then it is an option outside the total. This is for servers and databases, not for `gp3`.
- A server that did not run all month has low confidence.
- The bill has the hours of all servers of a type and operating system together. If some ran part of the month, each
  gets an equal part, and the change is in the total only if all of them get the same one: only their sum is known.
- "Newer" means a higher generation number. In `m7a`, `c7a`, `r7a` and later AMD types a vCPU is a full core. Intel types
  and older AMD types need twice as many vCPUs to replace them.
- With every change of type, a reader has to be told that disk and network limits can be lower.
- `gp3` gets the IOPS and throughput that the `gp2` volume can reach, bursts included: at least 3,000 IOPS, and 128 MiB/s
  up to 170 GiB or 250 MiB/s above.
- `notes` has the codes of what must be shown with a suggestion (`SuggestionNote`).
  `docs/aws-assessment-api.md` has their meaning, and what is true for every suggestion of a kind. `upfront` is the
  amount due at the start of a reservation.
- Servers and databases that are not judged are listed in `skipped` with a reason.

**Load balancers, NAT gateways, addresses, snapshots and EFS** (`core/aws_usage.py`)

- The bill has them by usage type, not by resource. The price of a unit is the list price less the
  customer's discount. The discount is worked out as if all usage was the dearest kind, so with several kinds of load balancer the
  saving is too low rather than too high. If the bill is not between 0.2 and 1.25 of the list price, the usage is not what we take it for, or is in another unit.
  Then the saving is an option at list price (`OTHER_PRICE`). What was free in the bill gets no suggestion.
- The hours of a usage type are given out once. So all savings of a type together are never more than its cost. What gets no full
  month is an option at list price (`LIST_PRICE`). Without a bill, all of these are options, and snapshots and EFS get no figure.
- No traffic means zero bytes, on something at least 14 days old. A NAT gateway also needs 168 hours with data. A load balancer
  without traffic has no data at all, so there it is not asked for.
- Only the hourly price is saved. That public addresses are freed too is a note (`ADDRESSES_TOO`).
- For snapshots the figure is a limit (`AT_MOST`): the size of the disks times the price, at most what all snapshots of the Region
  cost. For EFS it is as if all of it moves.
- Their cost stays in the unmatched part (`ONLY_UNUSED`), because the bill does not say which of them costs what.

**Commitments**

- Only on-demand hours can be saved. After a change, hours that a reservation covered are counted as bought on demand
  again. Savings Plan hours follow the server only if all visible plans are Compute plans.
- Hours of servers that are gone are taken from the on-demand ones first: their commitments now pay for other servers.
- **Reservations** are compared by AWS's size units in each family. If more is reserved than running servers use, no
  saving is claimed for that family.
- When the bill has hours of deleted servers, or hours that may be theirs, only servers that surely ran are proof that a
  commitment is in use. A part-time server leaves it free while it is off.
- **Savings Plans** that are not used up may already pay for any server. Then changes of servers are options outside the
  total, and no new plan is suggested. For an unused EC2 Instance plan, whose family the file does not name, nothing is
  suggested for servers in its Region.
- The bill does not say how a database was paid for. If it cost less than 98 % of the list price, or if there is a
  reservation for its family or a database plan, no saving is claimed.
- Without a bill, any commitment that may apply, or commitments that could not be read, stop the saving. With a bill,
  unread commitments in any Region stop only the advice to buy new ones.
- New commitments are worked out on what the other suggestions in the total leave over, only for resources that ran all
  month, and only where their price is below the lowest the customer can be paying. A plan is counted where AWS uses it
  first: on the largest discount from list price. If a part-time or new server comes first there and saves less, the lower
  saving is counted for all the hours it runs now.
- AWS can also use the plan first for servers that get no advice: one without a cost in the bill, or one that a commitment
  may cover, but perhaps only in part (`COMMITMENT`). They count with all that they can use of the plan, at the lowest
  price the bill has for them, or else for a server with their operating system. If there is none, the plan is an option
  outside the total.
- AWS uses a plan first where it saves the largest share of the list price. So a server with a new type can take an
  existing plan from another server. That costs money when a plan dollar replaces more on-demand cost there, because of
  the discounts. Then the change is an option (`PLAN_MOVES`). The bill gives a range for each discount, and the worse end
  is used. If the bill has no on-demand price for the other server, the highest one with its operating system counts, or
  else the list price.
- A server that gets smaller or cheaper can also set a part of a plan free. Nothing is claimed for that part.
- AWS rounds plan prices, so they differ a little between the sizes of a family. A commitment can move to another size, or
  to a suggested type, also to a server that is not in the bill. Such a family counts at its worst size, and less is claimed by what an existing plan can pay for
  more. The same is done with an existing plan that is up to 2 % unused.
- **The bill does not say in which hours a commitment was used.** It may cover an always-on server only at night, when
  the office servers are off, and then a new plan is not used by day. So an always-on server counts for a new plan only if:
  - every server that is on demand runs all month, so all hours are alike; or
  - no hour of its type was covered.

  Without commitments, always-on servers get the full advice, whatever the others do.
- If no 1-year plan is advised, `no_plan` has the reason:

| `NoPlan` | Meaning |
|---|---|
| `COMMITMENTS_UNREAD` | The commitments of a Region could not be read |
| `PLAN_NOT_USED_UP` | An existing Savings Plan has room |
| `NO_SERVERS` | No server has on-demand cost that we can price |
| `NONE_ALL_MONTH` | No server ran the whole month |
| `HOURS_UNKNOWN` | Existing commitments cover hours that the bill does not name |
| `UNBILLED_SERVERS` | The plan is an option: a server without a cost in the bill may use it first, and its price is not known |
| `COVERED_SERVERS` | The same for a server that a commitment may cover, but perhaps only in part |
| `NO_SAVING` | A plan costs as much as today, or more |

- If a database or a class of databases gets no 1-year reservation, `skipped` has the reason: `HOURS_UNCLEAR`,
  `NOT_ALWAYS_ON`, `NO_RESERVATION` (AWS sells none for it, or we have no price) or `RESERVATION_NOT_CHEAPER`.

- For servers, Savings Plans are preferred to Reserved Instances, because they follow a server to another family, size
  or Region. For databases there is no plan in the price files, so Reserved Instances are suggested.

## Limits that must be shown

`limits` has typed values. Each one that is present has to be shown with the figures.

| `Limit` | When | Meaning |
|---|---|---|
| `LIST_PRICES` | No bill | Estimated from list prices |
| `SHARED_COMMITMENTS` | Always | Commitments of other accounts are not visible |
| `DISCOUNTS_MISSING` | The bill has discounts apart | The costs are before discounts |
| `BILL_RESTATED` | AWS changed the bill during the read | Parts may not fit together |
| `PAYMENTS_MISSING` | No list of payments | How servers were paid for is a guess from the price |
| `COMMITMENTS_UNREAD` | In any Region | No new commitment is suggested. Savings on size and type may be on hours that are covered already |
| `MONTHLY_TOTALS` | With a bill | The hours of the day are not known |
| `NEW_FOR_OLD` | With a bill | A new resource may have replaced a deleted one and got its cost |
| `SAME_DISCOUNT` | With a bill | A new type is taken to get today's discount |
| `PLAN_NEARLY_USED` | A plan is up to 2 % unused | It counts as used up |
| `UNBILLED_SERVERS` | A server started after the month has no cost in the bill | Its cost and savings are not in the figures |
| `NEW_STORAGE` | A disk or database existed for less than 80 % of the month, or the bill has far too little for the disks there now | The total does not have their full cost |
| `HOURS_SHARED` | Several servers of a type, some part-time | The hours, or those that a commitment covered, are split in proportion |

## Constants

| Constant | Value | Why |
|---|---|---|
| `MIN_HISTORY_HOURS` | 168 | One full week: working days and a weekend |
| `CPU_TARGET_PCT` | 70 % | The 95th percentile of the hourly peaks must stay below this after the change |
| `MEMORY_TARGET_PCT` | 80 % | Of the highest use, because running out of memory stops programs |
| `MIN_SIZE_SHARE` | 25 % | At most two sizes down on two weeks of data |
| `MIN_SAVING_SHARE` | 5 % | Less is not worth a restart |
| `COMMITMENT_SHARE` | 80 % | A commitment cannot be undone. This leaves room for the options and later changes. For databases, one in five is left out, rounded down |
| `MIN_GENERATION` | 5 | AWS still calls `m4` and `t2` current, so its flag is not enough. Both must agree |
| `MIN_BUCKET_BYTES`, `MIN_OBJECT_BYTES` | 100 GiB, 128 KiB | Standard-IA bills at least 128 KiB for each object |
| `MIN_IDLE_DAYS` | 14 | As long as the traffic figures of the file |
| `MIN_PAID_TO_LIST`, `MAX_PAID_TO_LIST` | 0.2 and 1.25 | As for the move (`docs/aws-move.md`) |
| `MIN_BILLED_SHARE` | 80 % | For the part of the month a disk or database existed, and for the GB-months of a disk type. Down to it, the cost is at most about a fifth too low |
| `NEARLY` | 98 % | Differences below 2 % between two sources are rounding |

A burstable type (`t3`) is suggested only for a server that is burstable already, and only if its average CPU use stays
below the baseline, because CPU credits cost extra. Such a server also keeps its number of vCPUs: its CPU may have been
held down, so its use says too little.

## Known limits

- Only plain `c`, `m`, `r` and `t` types are judged. Types with local disks, more network, GPUs or `flex` are not.
- A new type can be from another processor maker (`m5` to `m6a`). Network and disk speed limits are not compared.
- Suggestions do not check Auto Scaling groups, or which database class an engine version supports. The contract says
  so for databases.
- The Cost Explorer names and units of load balancers, NAT gateways, addresses, snapshots and EFS are not confirmed on a real bill. A
  wrong name loses advice and never invents a cost.
- An unattached volume's saving does not take off the cost of a snapshot kept first.
- Not included: Reserved Instances for servers, Database Savings Plans, Aurora Serverless, RDS storage advice, extra IOPS of RDS `gp3`, backups,
  and S3 requests. Their cost is in the unmatched part.
- A plan that also pays for Lambda, Fargate or other accounts looks partly unused here, so the savings shown are too low.
- A server in a Local Zone is not told apart from one in the Region.

## What can still make a saving too high

`tests/test_aws_savings_are_real.py` makes random accounts, bills them hour by hour with a small copy of AWS's rules, and
checks that the claimed saving is never above the real one. Servers run always, in office hours, at night or for half of
the day, some without CPU data. Some servers and databases are deleted, made during or after the billed month, or
started again after it. Commitments can be bought after it too. It also runs without a bill. Not covered:

- A discount that is only for today's type, where the new list price is still below today's price: the real saving is then
  smaller than the one shown.
- An hour with CPU data counts as a full hour. A server that is started and stopped within the hour every day gets up
  to one or two hours a day too many, if the bill has them because of a deleted server.
- A server that runs more or less now than in the billed month. The CPU data are of the last two weeks.
- A new server whose type has a discount that no other server with its operating system has.
- Without a bill: any discount or shared commitment, because nothing shows it.
- A commitment of another account that is bought or ends after the billed month, or that covers a database whose line also
  has a dearer, deleted engine. It is not visible.
- Commitments that could not be read, for changes of size and type.
- A Savings Plan of which up to 2 % is unused counts as used up for changes of servers. The error is at most that 2 %.
- An existing commitment that moves to another size or type with a slightly different plan price. In 30,000 random
  accounts of the test with servers that always run, 3 were too high, by at most 0.24 USD a month.
- A resource that replaced a deleted one of the same kind is taken for the old one, unless the file has dates
  that show it is new. The new one can run at other hours, or use a commitment that then no longer pays for another server. A second
  simulator has random plan prices and two Regions. In 25,000 of its accounts with deleted and new servers, 2 new plans
  were too high for this reason, by 40 and 308 USD a month. In 94,000 without them, also with one discount of 30 to 40 %,
  none was too high by more than 1 USD or 1 % of the saving.
- Without the list of payments, a server that pays less than the bill shows. This was 6 USD a month in 2 of 30,000
  accounts.
- Usage that changes after the billed month. A plan is paid for every hour, but the bill has monthly totals only.

## To check with a real account

The names for On-Demand server hours, `gp3` and S3 Standard storage have been checked with a real file. For the rest, a wrong name makes a cost unmatched, not wrong.

1. The service names, usage types and Region prefixes in the tables of `aws_costs.py`.
2. The purchase types (`On Demand Instances`, `Savings Plans`, `Spot Instances`, `... Reserved Instances`), and that the
   operation has the same form as the server's `UsageOperation`.
3. The unit of `EBS:VolumeP-Throughput.gp3`: GiB/s-month is assumed, from the price list.
4. The hours of `Savings Plans` rows: that the negation records do not add hours or cost.
5. That `HeavyUsage` holds only the unused part of a reservation in amortized costs.
6. That the total for one known server, disk, database and bucket is close to its real cost.
