# Phase-1 plan: AWS to AWS

Status: **approved by the owner on 2026-12-22. Stage 1 is in progress.** Section 6 still needs its own approval. `CLAUDE.md` wins over
anything in this file.

## 1. What the owner decided

- Two products, built in parallel: **A. Move** (to another AWS account or Region) and
  **B. Cost optimisation** (stay in place, pay less).
- Two ways to give us the inventory: **file upload** and **connecting the AWS account**.
- The customer's whole AWS estate is covered: compute, databases, networking, storage and the rest.
- All commercial AWS Regions are covered.

## 2. The main idea: read what is there now, no waiting

The owner's rule: **a customer must never wait a day to start.** AWS's detailed bill export (Data Exports)
takes up to 24 hours the first time, so it is optional and no longer the starting point. We use two sources
that answer at once:

1. **The live inventory**: AWS's own list calls say which servers, disks, databases and buckets exist in every
   enabled Region, with type and size. CloudWatch gives each server's CPU use for the last weeks,
   where enough history exists. Existing Savings Plans and Reserved Instances are read too.
2. **The real cost** per service and usage type, from Cost Explorer: the last full month, before credits.
   Every query is limited to the account being read, so a management account does not count its members twice.

One **collector** reads both and writes one inventory file. It runs in two ways, with the same code and result:

| Way | How | Access we get |
|---|---|---|
| **File upload** | The customer runs our published read-only script in AWS CloudShell (a terminal inside the AWS console), downloads one file and uploads it | None |
| **Connect account** | Our own function runs the collector through the customer's read-only role | Read-only, temporary |

**If Cost Explorer has no data**, because it was never opened (AWS then needs about 24 hours for the current
month and a few days more for earlier ones) or the customer may not see billing, the assessment still runs at
once. In this order:

1. The bill CSV from the Billing console, if stage 1 shows that it is available at once and detailed enough.
2. AWS list prices, marked "Estimated from AWS list prices, not your bill". The total then covers only the
   services we analyse, and the report says so. The customer can run it again later for real costs.

**If a Region or service cannot be read** (for example, company policy blocks it), the report names it and is
marked incomplete.

AWS has more than 200 services, so saving rules for all of them cannot come at once. Cost Explorer lists every
service with a cost, so with it the **total is complete for the account from the first release**, and advice is added
service by service. A service without advice yet is shown with its real cost and marked "Cost shown, savings
not analysed". No figure is guessed.

| Wave | Services with savings advice and move pricing |
|---|---|
| 1 | EC2, EBS, RDS and Aurora, S3 |
| 2 | Load balancers, NAT gateways, public IPv4 addresses, data transfer, EFS, snapshots |
| 3 | ECS and Fargate, EKS, Lambda, DynamoDB, ElastiCache, OpenSearch, Redshift, CloudWatch |
| Later | Anything else that is a large share of a pilot customer's bill |

## 3. Stages

A and B need the same inventory and the same prices, so the shared base comes first.

| Stage | Content | Needs |
|---|---|---|
| 1. Collector and file reader | The read-only script, the inventory file format, and a strict reader for the uploaded file | The owner runs the script once in the dev account |
| 2. Prices | Snapshots per Region for the wave 1 services, Savings Plans rates and data transfer, from the public AWS price list | - |
| 3a. Cost optimisation (B) | See section 4 | 1, 2 |
| 3b. Move (A), in parallel | See section 5 | 1, 2 |
| 4. Connect AWS account | See section 6. Runs the same collector | Security approval |
| 5. Waves 2 and 3 | More services for both A and B | 3a, 3b |
| 6. Security test and accuracy check | As in Phase-0, against an independent calculation and a real bill | All |

The first version that a pilot customer can use is the end of stage 3: file upload, whole cost, advice
for wave 1. Each stage ships to dev on its own.

### How cost is matched to a resource

Cost Explorer gives totals per usage type (for example "hours of `t2.medium` in Mumbai"), not per server. We
split them by operating system or database engine and by how they were paid for (on demand, Spot, Savings Plan,
Reserved Instance). One server's cost is its share of that total: **always an estimate, and labelled so**. A
resource deleted during the month appears in the total only. If the customer had already switched on Cost
Explorer's resource data (last 14 days), it is used to improve the split.

**Optional, for more detail:** a customer who already has a Data Exports file (CUR 2.0, gzip CSV, with resource
IDs) can add it later for the exact cost per resource. It is built after stage 3, if pilots ask for it.

CPU use is there for running servers with enough history; new ones are marked "not enough data". Memory use exists only where the CloudWatch agent is installed.
Without it, a smaller server is suggested only with the same memory, and the report says so.

## 4. Cost optimisation (B)

Each suggestion shows today's cost, the new cost, the reason and a confidence level.

- Servers and databases: a smaller size where measured use allows it, or a newer, cheaper generation.
- Graviton: shown as an option that needs testing, never in the main total.
- Disks: `gp2` to `gp3`, and volumes attached to nothing.
- S3: storage classes, from size and current class only. How often files are read is usually unknown, so this is
  an option, never in the main total.
- Commitments: Savings Plans and Reserved Instances, worked out on the estate **after** right-sizing and
  after the commitments the customer already has. Plans shared from another account are named as not visible.
  They apply hour by hour, so advice from monthly totals is an estimate and is labelled so.

Rules that keep the figures honest:

- Savings are measured against what the customer **really pays**, after their existing discounts, not
  against list price.
- Credits are shown on their own line and are **not** taken off before savings are worked
  out. They run out, and a bill they reduce to zero would otherwise show no savings at all.
- Savings for one resource are never counted twice. Lower usage that an existing commitment already
  paid for is not a saving, and is not shown as one.
- MigrateIQ only recommends. It never changes anything in the customer's account.

## 5. Move (A)

- Target: another Region, another account, or both.
- Monthly cost at the target for each service, beside today's cost.
- Services or instance types the target Region does not offer are listed as blockers.
- The amount of data to move is an upper estimate, from the size of disks, databases and buckets.
- One-time cost: data transfer (for example 0.086 USD per GB from Mumbai to Singapore on 2026-12-22) and
  a period of running both sides, whose length the customer enters.
- A move to another account in the same Region mostly keeps the same prices. The report then focuses on
  one-time cost and on discounts that may not move with the resources.

## 6. Connecting an AWS account: security design

The detailed design is `aws-connect-design.md`. Where the two differ, that document counts.

This is the most sensitive part of the product, so it comes after the file route and needs its own
approval before any code.

- **Read-only role made by the customer** from a template we publish. See the detailed design for its permissions, with no
  `*` actions. It cannot read S3 objects, database contents or secrets.
- **Actions that can return secrets** (environment variables of Lambda and ECS, user data of servers) are
  left out where possible. Otherwise those fields are dropped at once, never stored or logged.
- **No keys or passwords.** We take temporary credentials of at most 15 minutes and never store or log them.
- **External ID** made by us: random, one per customer and connection, never chosen by the customer. This
  stops one customer from pointing us at another customer's account.
- **We test the connection.** If the role also works without the external ID, or with a random wrong one, we
  refuse it. The test is repeated before every read.
- **The customer enters only a 12-digit account ID.** We build the role name ourselves. Our own account is
  refused in code and by an explicit deny.
- **Every session carries our own read-only session policy**, so a role with too many permissions still gives
  us only the reads we need.
- The role trusts one specific MigrateIQ role, not our whole account. If that role were ever recreated, every
  connection would break, so it is created in `infra/bootstrap` and the pipeline cannot change it.
- **A separate function with its own role** does the reading. It can only assume roles with our fixed role
  name, and no other function can. The customer's tenant comes only from the ID token, as everywhere.
- The reading runs in steps, one Region at a time, each with fresh credentials, so that a large account does not
  run out of time.
- One read per assessment, started by the customer. No background reading.
- Disconnecting deletes our record. The customer can also delete the role at any time.
- Attempts are limited per customer and logged without account IDs, role names or external IDs. Repeated
  failures raise an alarm, and the customer sees a generic error.

It needs one change to the permissions boundary: `sts:AssumeRole` on that role name, **usable only by the
reading function's role** (a condition on `aws:PrincipalArn`, as for the scan role) and denied for our own
account. The owner applies it by hand from `infra/bootstrap`, as before.

The customer pays AWS a few cents per run, by either way: 0.01 USD for each Cost Explorer request and 0.01 USD
per 1,000 CloudWatch metrics. The collector caps both, and the page says so before they start.

## 7. Security of the script and the inventory file

**The script** runs with the customer's own rights, which may be administrator, so it must be easy to trust:

- One short, readable Python file with no dependencies beyond CloudShell's. It makes only the calls
  on an exact list, and writes only the response fields on an exact list. A test fails the build otherwise.
  Calls that can return secrets or file contents are not on the list.
- It sends nothing anywhere. It writes one file, which the customer can read before uploading.
- We publish its SHA-256 checksum on our site and, separately, in the code repository, so that a change to the
  site alone would show.
- It works Region by Region and can continue where it stopped, because CloudShell closes when idle.
- It never asks for or prints credentials, and it does not collect environment variables or user data. The
  only tag it reads is `Name`, because that is where AWS keeps a server's name.

**The file** holds resource names and IDs, so it is more sensitive than a server list:

- No account IDs, also not inside resource ARNs. Each file gets a label that the customer chooses, such as
  "Production".
- Same path as today: tenant-only storage, encryption, malware scan before reading, short links, strict
  validation. It is customer-made data and never trusted: a changed file can only make their own report wrong.
- The uploaded file is deleted once it has been read. Results keep today's 30 days and the delete button.
- Size and row limits are set in stage 1 from real files, and large files are read as a stream.

## 8. Running cost

The limit is 15 USD a month for dev. Expected change, to be measured in stage 1:

- Price lists are public and free to read. The app keeps small snapshots, not AWS's full files.
- Processing, storage and malware scanning grow with the size of the files. No new always-on service is
  planned.
- If a stage would add more than 2 USD a month, it stops for the owner's decision.

## 9. Approvals and inputs needed

| # | What | When | Recommended |
|---|---|---|---|
| 1 | This plan and its order | Approved 2026-12-22 | - |
| 2 | Run the script once in the dev account and send the file. It stays out of the repository | Stage 1, once built | Yes. No 24-hour wait. The Data Exports file already on its way is used to check the result |
| 3 | The owner's extra features, if they affect AWS to AWS | Before stage 3 | Discuss now |
| 4 | Security design of section 6 and the boundary change | Before stage 4 | Separate review |
| 5 | A larger real inventory from a pilot customer, with their permission | Stage 6 | Ask early |
| 6 | Savings Plans advice: show 1-year no-upfront first, 3-year as an option | Stage 3 | Yes |
| 7 | One account, or the whole organisation in one report | Stage 1 | One account per file, several files in one assessment |
| 8 | Delete the uploaded file right after reading it | Stage 1 | Yes. A failed run then needs a new upload |

## 10. Risks

- **The dev account is small.** It proves the format, not accuracy on a large estate. Made-up files
  cover the rest until input 5 arrives.
- **AWS already offers free advice** (Compute Optimizer, Cost Optimization Hub). Ours has to be better at one
  report for the whole company, move comparisons, and honest totals after discounts.
- **Some companies forbid scripts or CloudShell.** They can connect the account instead.
- **Private prices.** Customers with a negotiated discount pay less than list. Cost Explorer shows what they pay,
  but prices at the target or after a change are estimates, and are labelled so.
- **Phase-0 is closed with one check open** (T5-12). A mismatch reopens Phase-0 and
  comes first, because Phase-1 uses the same pricing code.
