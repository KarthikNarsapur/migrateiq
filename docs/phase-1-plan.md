# Phase-1 plan: AWS to AWS

Status: **draft for the owner's approval, 2026-12-22. Nothing here is built.** `CLAUDE.md` wins over
anything in this file.

## 1. What the owner decided

- Two products, built in parallel: **A. Move** (to another AWS account or Region) and
  **B. Cost optimisation** (stay in place, pay less).
- Two ways to give us the inventory: **file upload** and **connecting the AWS account**.
- The customer's whole AWS estate is covered: compute, databases, networking, storage and the rest.
- All commercial AWS Regions are covered.

## 2. The main idea: start from the bill

AWS has more than 200 services, so saving rules for all of them cannot come at once. The bill already
lists every service the customer pays for. We read the bill first, so **the total is complete from the
first release, for the accounts the export covers** (the management account's export can cover the whole
organisation; a member account's covers only itself), and add advice service by service. A service without advice yet is shown with its real
cost and marked "Cost shown, savings not analysed". No figure is guessed.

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
| 1. Bill reader | Read AWS's bill export (Data Exports, CUR 2.0), strictly validated; one inventory of every resource with its cost | A real bill export for testing |
| 2. Prices | Snapshots per Region for the wave 1 services, Savings Plans rates and data transfer, from the public AWS price list | - |
| 3a. Cost optimisation (B) | See section 4 | 1, 2 |
| 3b. Move (A), in parallel | See section 5 | 1, 2 |
| 4. Connect AWS account | See section 6. Fills the same inventory as the bill reader | Security approval |
| 5. Waves 2 and 3 | More services for both A and B | 3a, 3b |
| 6. Security test and accuracy check | As in Phase-0, against an independent calculation and a real bill | All |

The first version that a pilot customer can use is the end of stage 3: file upload, whole bill, advice
for wave 1. Each stage ships to dev on its own.

### What the customer uploads

1. **The bill export** (required): gzip CSV, monthly totals, with resource IDs. An export can have several
   files. Parquet is not supported, because reading it needs a compiled dependency (`CLAUDE.md` rule 12).
2. **Compute Optimizer exports** for EC2, EBS, RDS and idle resources (optional, one set per Region). They add the highest CPU use, and memory use
   where the CloudWatch agent is installed. The export has no plain operating system field and does not
   say which volume belongs to which server, so the bill stays the main source.

Without usage figures we do not suggest smaller servers, only newer types, storage changes and
commitments, and the report says so.

## 4. Cost optimisation (B)

Each suggestion shows today's cost, the new cost, the reason and a confidence level.

- Servers and databases: a smaller size where measured use allows it, or a newer, cheaper generation.
- Graviton: shown as an option that needs testing, never in the main total.
- Disks: `gp2` to `gp3`, from the bill. Volumes attached to nothing need the idle-resources export or a
  connected account, because the bill does not show attachment.
- S3: storage classes, where the bill shows enough to judge.
- Commitments: Savings Plans and Reserved Instances, worked out on the estate **after** right-sizing.
  They apply hour by hour, so advice from a monthly bill is an estimate and is labelled so.

Rules that keep the figures honest:

- Savings are measured against what the customer **really pays**, after their existing discounts, not
  against list price.
- Credits (such as Free Tier) are shown on their own line and are **not** taken off before savings are worked
  out. They run out, and a bill they reduce to zero would otherwise show no savings at all.
- Savings for one resource are never counted twice. Lower usage that an existing commitment already
  paid for is not a saving, and is not shown as one.
- MigrateIQ only recommends. It never changes anything in the customer's account.

## 5. Move (A)

- Target: another Region, another account, or both.
- Monthly cost at the target for each service, beside today's cost.
- Services or instance types the target Region does not offer are listed as blockers.
- One-time cost: data transfer (for example 0.086 USD per GB from Mumbai to Singapore on 2026-12-22) and
  a period of running both sides, whose length the customer enters.
- A move to another account in the same Region mostly keeps the same prices. The report then focuses on
  one-time cost and on discounts that may not move with the resources.

## 6. Connecting an AWS account: security design

This is the most sensitive part of the product, so it comes after the file route and needs its own
approval before any code.

- **Read-only role made by the customer** from a template we publish. It lists exact read actions, with no
  `*` actions. It cannot read database contents or secrets, and the only S3 objects it can read are the bill
  export, in the one bucket the customer names. That bill is needed here too: Cost Explorer has costs per
  resource only for the last 14 days, and only if the customer switched that on.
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
- One read per assessment, started by the customer. No background reading.
- Disconnecting deletes our record. The customer can also delete the role at any time.
- Attempts are limited per customer and logged without account IDs, role names or external IDs. Repeated
  failures raise an alarm, and the customer sees a generic error.

It needs one change to the permissions boundary: `sts:AssumeRole` on that role name, **usable only by the
reading function's role** (a condition on `aws:PrincipalArn`, as for the scan role) and denied for our own
account. The owner applies it by hand from `infra/bootstrap`, as before.

The customer pays AWS 0.01 USD for each Cost Explorer request. A cap per assessment keeps this small, and
the page says so before they connect.

## 7. Security of the bill file

A bill holds account IDs, resource names and tags, so it is more sensitive than a server list.

- Same path as today: tenant-only storage, encryption, malware scan before reading, short links.
- Only the columns we use are kept, and the uploaded bill is deleted once it has been read. Tags are not stored unless the customer chooses to group by one.
- Results have the same retention as today (30 days) and the same delete button.
- Compressed files are a new risk. Unpacked size and ratio are capped, as for `.xlsx`.
- Upload and row limits are set from a real bill, because the 10 MiB and 5,000-row limits are too small.
  Large files are read as a stream.

## 8. Running cost

The limit is 15 USD a month for dev. Expected change, to be measured in stage 1:

- Price lists are public and free to read. The app keeps small snapshots, not AWS's full files.
- Processing, storage and malware scanning grow with the size of the bills. No new always-on service is
  planned.
- If a stage would add more than 2 USD a month, it stops for the owner's decision.

## 9. Approvals and inputs needed

| # | What | When | Recommended |
|---|---|---|---|
| 1 | This plan and its order | Now | Approve |
| 2 | A bill export from the dev account, for testing. It stays out of the repository | Stage 1 | Export created on 2026-12-22, first file awaited. Work starts with made-up bills |
| 3 | The owner's extra features, if they affect AWS to AWS | Before stage 3 | Discuss now |
| 4 | Security design of section 6 and the boundary change | Before stage 4 | Separate review |
| 5 | A larger real bill from a pilot customer, with their permission | Stage 6 | Ask early |
| 6 | Savings Plans advice: show 1-year no-upfront first, 3-year as an option | Stage 3 | Yes |
| 7 | Monthly or hourly bill export | Stage 1 | Monthly: far smaller files. Hourly can come later for exact Savings Plans advice |
| 8 | One account, or the whole organisation in one report | Stage 1 | Both, from the management account's export |
| 9 | Delete the uploaded bill right after reading it | Stage 1 | Yes. A failed run then needs a new upload |

## 10. Risks

- **The dev account's bill is small.** It proves the format, not accuracy on a large estate. Made-up bills
  cover the rest until input 5 arrives.
- **AWS already offers free advice** (Compute Optimizer, Cost Optimization Hub). Ours has to be better at one
  report for the whole company, move comparisons, and honest totals after discounts.
- **Private prices.** Customers with a negotiated discount pay less than list. The bill shows what they pay,
  but prices at the target or after a change are estimates, and are labelled so.
- **Phase-0 is closed with one check open** (T5-12). A mismatch reopens Phase-0 and
  comes first, because Phase-1 uses the same pricing code.
