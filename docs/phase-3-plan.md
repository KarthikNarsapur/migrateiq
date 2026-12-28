# Phase-3 plan: Google Cloud to AWS

Status: **approved by the owner on 2026-12-28, with yes to all five questions of section 8.** Stages 1 and 2 are in progress. Connecting a Google Cloud account (stage 9) needs its own design and approval. `CLAUDE.md` wins
over anything in this file.

How sure a fact is: **[D]** read directly on 2026-12-28 in Google's API descriptions, on a page of `cloud.google.com`, or in our own code. **[S]** only seen in search results of Google's
documentation, because `docs.cloud.google.com` is blocked here. **[N]** not verified. Section 9 has the list.

## 1. Summary for the owner

- **What the customer does.** The same as for Azure. They download our script, run it in Google Cloud Shell, get one file and upload it. They choose the AWS Region and see the result on the page, as
  PDF and as CSV.
- **What we read.** Names, sizes, regions and states of servers, disks, databases and buckets, how busy the servers were in the last 14 days, and last month's cost. **What we never read:** files in
  buckets, database contents, startup scripts, passwords, keys, labels and IP addresses. The script changes no resource and no setting.
- **What they get.** Today's cost, the cost on AWS, the AWS service and size for each resource, what cannot move as it is, and how much data must move.

**The hard part is the cost.** Google cannot simply be asked what a server cost. The figures exist only if the customer has switched on an export of the bill to BigQuery, Google's data warehouse.

- **Main way:** the script reads that export. It has the cost of each single resource, and Google's own rate to USD. This suits bills in INR.
- **Fallback:** without the export, the customer gets an estimate at Google's public list prices, at once and clearly marked. The page explains how to switch on the export. Google also fills in the
  month before if the export goes to the EU or US [D], so a second run about five days later has the real cost.
- **What it costs us.** Stages 1 to 8: no new AWS service, so no fixed cost, only cents for use. Stage 9 (connect account): about 1 USD a month, estimated from the Azure design. Both are below the 2
  USD limit. Reading Google's price list is free as far as we know [N].

| When | What |
|---|---|
| Now | Approve this plan and answer the questions in section 8 |
| Now, because the bill needs time to fill | A Google Cloud account of your own with billing, not a customer's. Switch on the **detailed** billing export on the first day. We send the steps |
| Before stage 4 | Make one free API key in that account, only for the price list (section 3) |
| Stage 8 | Run the script and compare the result with your Google bill, about one hour |

## 2. What we read, and what it becomes on AWS

All calls are read-only [D]. We call the APIs and not `gcloud`, which has the same lists, so that one list of allowed calls can be tested.

| Google Cloud | API call | Permission | AWS | Confidence | Not compared, or with a note |
|---|---|---|---|---|---|
| Servers (Compute Engine) and their sizes | `instances.aggregatedList`, `machineTypes.aggregatedList`, `.get` for custom sizes | `compute.instances.list`, `compute.machineTypes.list`, `.get` | EC2, sized on real use | Normal | See below |
| Managed instance groups | `instanceGroupManagers.aggregatedList` | `compute.instanceGroupManagers.list` | None needed: an Auto Scaling group is free | - | Its servers are already in the list of servers. The group only marks them, so nothing counts twice. Servers it has deleted since stay in "not analysed" with their cost |
| Persistent Disk, Hyperdisk | `disks.aggregatedList` | `compute.disks.list` | EBS gp3, or io2 above its limits | Normal | Disks in two zones, disks in storage pools |
| Cloud SQL for PostgreSQL, MySQL | `instances.list`, `tiers.list` (SQL Admin) | `cloudsql.instances.list` | RDS for the same engine | Normal | Enterprise Plus: note, it has features that RDS does not match one to one |
| Cloud SQL for SQL Server | The same | The same | RDS for SQL Server, licence included | Low | Priced with the edition that the version text names [D] |
| AlloyDB | `clusters.list`, `clusters.instances.list` | `alloydb.clusters.list`, `alloydb.instances.list` | Aurora PostgreSQL, I/O-Optimized, because AlloyDB has no charge for each request [N] | Low | The columnar and AI features have no equal |
| Spanner | `instances.list` | `spanner.instances.list` | None: a move changes the application | - | Listed with size and cost, no AWS price. We name Aurora and DynamoDB as directions |
| Cloud Storage | `buckets.list`, size from Monitoring | `storage.buckets.list` | S3 | Normal | Buckets in two or more regions: S3 has no second copy in its price |
| Commitments, sole-tenant nodes | `regionCommitments`, `nodeGroups` `.aggregatedList` | `compute.commitments.list`, `compute.nodeGroups.list` | - | - | Listed, with their end date |
| Use figures (Cloud Monitoring) | `timeSeries.list` | `monitoring.timeSeries.list` | - | - | - |
| Projects | `projects.search`, `projects.getBillingInfo` | `resourcemanager.projects.get` | - | - | Projects without billing are skipped |

A Cloud SQL or AlloyDB instance with a standby in a second zone becomes RDS Multi-AZ, or an Aurora cluster with a second instance. **Roles.** Compute, Cloud SQL, AlloyDB, Spanner and Monitoring
Viewer, and Storage Bucket Viewer (still Beta) [S]. The basic role Viewer is probably enough alone, but broader than needed. The bill needs two more (section 3). A role on a folder or the organisation
counts for all its projects [S].

- *Custom machines* give their vCPU and memory and are sized like others, to the next AWS size that fits. *Shared-core* (`e2-micro`) report more vCPU than they may use all the time: note, and a
  burstable AWS size.
- *Spot*: compared at the AWS on-demand price, with a note, as for Azure. *GPUs and TPUs*: counted with their cost, no AWS price in the first wave.
- *Sole-tenant*: Google bills the whole node, not the server. Not compared. AWS's equal is a Dedicated Host, for which we have no prices.
- *Windows*: AWS price with licence. *SQL Server, Red Hat, SUSE* show in the licences of the disk [D] but not in our AWS price: note, low confidence.
- *Kubernetes nodes* are ordinary servers in the list and are marked. Autopilot nodes may not be visible [N].
- *Stopped* (`TERMINATED`) servers: listed, in no total. Their disks count. *Local SSD*: note, not priced.
- **Disks.** Only Hyperdisk and Extreme disks have a provisioned speed. For the others it follows from the size: a base of 3,000 IOPS and 6 for each GiB for Balanced, 6,000 and 30 for SSD [S]. The
  size of the server can lower this. We use Google's formula and say so.
- **Buckets.** Standard becomes S3 Standard, Nearline Standard-IA, Coldline and Archive Glacier Instant Retrieval, because Google's Archive also answers at once [N]. For Archive we name Deep Archive
  as the cheaper choice if hours of waiting are fine.
- **Use figures.** CPU needs no agent. Google gives the average *and* the true maximum of each 15 minutes [D], better than Azure. Memory is the weak point: only the E2 series reports it by itself, the
  others need Google's Ops Agent [S]. Without it, a server keeps its memory size.
- **Only counted, with cost:** Kubernetes cluster fees, Cloud Run, Functions, App Engine, BigQuery, Bigtable, Firestore, Memorystore, Pub/Sub, Filestore, load balancers, NAT, addresses, snapshots,
  network traffic, logging, support, and everything else on the bill. Without the export we do not know that they exist.

## 3. Costs

| Source | Detail | Effort and rights | Cost | Accuracy | Verdict |
|---|---|---|---|---|---|
| **Detailed billing export in BigQuery** | Each resource, price item, project and hour, with credits [S] | To switch on: Billing Account Costs Manager or Administrator [S], once. To read: BigQuery Job User, and Data Viewer on the table [S] | Reading: normally nothing, see below. A little storage | Best | **Main way** |
| Standard billing export | Project, service, region and price item. No single resource | The same | The same | Total exact, no comparison for each server | The script uses it for the total only, if there is no detailed one |
| Cost table, downloaded as CSV | Project and price item. No single resource [S] | A viewer of the billing account, by hand [S] | Nothing | As above | Not now: a second file format without cost for each server |
| Invoice (PDF), or the Billing API | Invoice: totals only. API: prices and accounts, **no costs** [D] | - | - | - | No |
| **Nothing: list prices** | Each resource we know the size of | None | Nothing | An estimate, see below | **Fallback** |

- **How far back it reaches** [D, read on 2026-12-28 in Google's setup page]. With a dataset in the multi-region **EU or US**, the first switch-on also fills in the data from the start of the month
  before, within up to five days. With a dataset in a single region, such as Mumbai, it starts on the day of switching on. Switching on again fills in nothing. So our steps say EU or US, and a customer
  who does that has a full month at once. One who chose a single region has the estimate until the first full month has ended.
- **What reading costs.** 6.25 USD for each TiB read, the first TiB of a month free (US price) [D]. For 5,000 servers we estimate a few GB. The script asks for the size first, which is free, shows it,
  and sets a hard limit of 100 GiB (about 0.61 USD) that BigQuery itself enforces [D].
- **How the script finds it.** It looks for a table `gcp_billing_export_resource_v1_…` in the projects it may read, or takes `--billing-table`. The export covers the whole billing account; the script
  asks only for the chosen projects, and for costs without a project as one sum. If another person holds the bill, that person gives read access to this one table.

| On the bill | What we do |
|---|---|
| Sustained use discount: automatic credit for N1 (up to 30 percent), N2, N2D, C2 (up to 20 percent); not for E2 and newer series [S] | Always taken off. It belongs to the real price |
| Resource-based commitment: the server gets a credit, the fee is a separate line for the project [S] | **The trap: the server looks almost free.** We spread the fee over the servers in proportion to their commitment credits. The unused part stays a line of its own |
| Spend-based commitment (new form since early 2026): lower price on the server, the fee is offset by a credit [S] | Nothing to spread. An unused rest stays a line of its own |
| Negotiated prices | Already in the cost [S] |
| Trial, promotion and one-time credits | Not taken off, but shown: they end, and would make Google look cheaper than it is |
| Tax (GST) | Its own line type [S]. Left out, as for AWS and Azure |
| Commitments that still run | They cannot be cancelled [S]. The report shows them with their end date beside the saving, because the customer pays them also after a move |

- **INR and other currencies.** Each line of the export has the rate that Google used, so USD = cost divided by that rate [D]. We never make up a rate. The report shows the total in the customer's
  currency and the comparison in USD. This is simpler than for Azure.
- **The estimate at list prices.** Same rules as for Azure (`azure-move.md`): never mixed with a bill, always called an estimate, no saving when fewer than 80 percent have a price. New: the sustained
  use discount is taken off for servers that ran all month, because everyone without a commitment gets it. Without that the saving would be too high.
- **Where the list prices come from.** Google's **Cloud Billing Catalog API**: the official list, each price item in each region, for one vCPU and one GiB, so custom machines work too. It needs a key;
  without one it answers 403 [D]. The only public source without a key that we found are the price pages of `cloud.google.com` [D]. They are made for people: 35 MB for one page and no promise about
  the form, so a change could give a wrong price without an error. We do not use them.
- **The key.** You make it once and limit it to the Cloud Billing API, so it can only read public prices. You enter it in the settings of our development environment, for the host
  `cloudbilling.googleapis.com` and the header `X-Goog-Api-Key`, which the API accepts [D]. So it is not in the code, GitHub, AWS or the chat. Only the program that builds the price files uses it,
  about once a month. The deployed application never calls Google for prices.

## 4. The script

`collector/migrateiq_collect_gcp.py`: one file, only Python's standard library, run in Google Cloud Shell with `python3 -I`.

- **Sign-in:** the token of `gcloud auth print-access-token`. It stays in memory and is never shown or written. It can do all that the person can do, so "read only" is a promise of our code: a fixed
  list of calls and nine fixed hosts (Azure needed one), and tests that nothing else can be sent. The BigQuery question is a fixed text. It changes no data, but leaves an entry in the customer's list
  of queries.
- **Only named fields:** every API accepts a list of wanted fields [D]. We never ask for `metadata` (startup scripts, often with passwords), labels, addresses or a database's `rootPassword`, so they
  do not even reach the script.
- **Projects, folders, organisations:** it lists the projects that the person can see and reads those with billing, after a question, or by `--project`, `--folder` or `--organization`. At most 500,
  because Google estates have more and smaller projects than Azure has subscriptions.
- **Not Cloud Asset Inventory,** which lists a whole organisation at once: it must first be switched on, which changes the customer's account. Our way needs about 12 requests for each project. A
  service that is switched off answers with an error that means "nothing there", not "could not be read".
- **Missing data:** places that Google could not reach (`unreachables` [D]) go to "unread". Projects that the person may not see are never named; the page says so.
- **Limits:** Compute Engine counts requests for each project and minute, and answers 403 `rateLimitExceeded` [S], which is not "no permission". Pages have 500 entries, in Monitoring 100,000 points
  [D]. One Monitoring request covers all servers of a project. A million series a month are free, then 0.50 USD for a million [D].
- **Names replaced:** project IDs and numbers, organisation and billing account IDs, e-mail addresses. A project is `p1` with its display name. Its ID is a readable name that also occurs in other
  names, and becomes `PROJECT` there. The screen, not the file, shows which project is `p1`.
- **If cut off:** the same private cache for 24 hours as for Azure. Cloud Shell ends after 20 or 40 idle minutes (the texts differ) and after 12 hours in any case [S].
- **File:** `migrateiq-gcp-inventory`, version 1, at most 20 MiB, with the general rules and the usage object of the Azure file. New is the cost: for each resource and *price item*, with credits by
  type and USD. The price item tells licence, vCPU, memory, storage and traffic apart, which Azure's categories could not.

## 5. Connect account, later (outline only)

| Nobody stores a key | Azure | Google Cloud |
|---|---|---|
| Our proof | Signed note of AWS, 5 minutes | The same note. Google documents AWS as such an issuer [S] |
| What the customer makes | Application with a trust | Workload identity pool, a provider in it, and a service account with read-only roles |
| **External ID** | Our random code as the audience of the note | **The same.** Google lets the provider name its own allowed audiences and refuses all others [D]. The provider also accepts only the name of our AWS role |
| What the customer pastes back | Two IDs | Project number and e-mail address of the service account. The names of the pool and provider are fixed by us |

Google also has a special form for AWS that needs no note. It trusts our role's name, which is the same for all customers. Our own code alone would then keep customers apart, so we do not use it. A
company can forbid such pools by policy [S]: then the script remains. It comes after Azure's connection works, because both use the same switch in our AWS account and much of the same proof.

## 6. Reuse

| Part | As it is | Made common, because it saves code | New |
|---|---|---|---|
| Upload, scan, queue, history, deletion, tenants | All | - | The value `gcp` for `source`, the kind `gcp_estate` |
| Sizing, AWS prices, Aurora prices | All | - | - |
| Checks of the file (`inventory_checks.py`), sealed price files with 35 days | All | - | `gcp_inventory.py`, `gcp_prices.py` with its build script |
| Mapping (`azure_move.py`) | - | The totals and the comparison, the choice of gp3 or io2, the RDS class for PostgreSQL and MySQL | `gcp_move.py`: machine series, disk speed, AlloyDB, buckets, commitments |
| Report and page | Tables, PDF and CSV writer | Layout of the Azure report and result page, with the words as a parameter | `gcp_words.py` and its page texts |
| Script | - | **Nothing.** The customer downloads one file, so the parts for speed, cache, text and writing are copied from the Azure script | Google's calls and the BigQuery question |

No general "cloud provider" layer: we move only what both use today, in one change without new behaviour, with the Azure tests unchanged.

## 7. Stages

| # | Stage | Pull requests | Needs | Waits for the owner or a real account |
|---|---|---|---|---|
| 1 | File format and reader | 1 | Approval | - |
| 2 | Move the common parts out of the Azure code | 1 | Approval | - |
| 3 | Script: 3a resources and use, 3b bill from BigQuery | 2, one after the other | 1 | - |
| 4 | List prices and estimate | 1 | 1 | **API key** |
| 5 | Mapping and cost | 1 | 1, 2 | - |
| 6 | API, worker, PDF and CSV, after a short written contract | 1 | 5 | - |
| 7 | Page and download, with the label "Preview" | 1 | Contract of 6 | - |
| 8 | Real test and corrections | 1 to 2 | 3 to 7 | **Account with export, one hour** |
| 9 | Connect account | about 5, own design first | 8, and Azure's connection live | **Design, proof, bootstrap change** |
| 10 | Second wave: snapshots, network, Filestore, Memorystore, GKE | about 3 | 8 | - |

- **In parallel:** 1 and 2 first, side by side. Then 3a, 4 and 5 by three agents. Then 3b, 6 and 7. Until 8 this is 8 pull requests.
- **Protected paths:** only stage 9 (`infra/bootstrap`). Stages 1 to 8 touch none. Stage 6 changes two request models in `infra/modules/api`, which is infrastructure: approving this plan approves that
  change too.
- **Real test, smallest useful account:** one N2 and one E2 server, a disk, a small Cloud SQL and a bucket, for about a week. It cannot prove commitments, sole-tenant nodes, or an INR bill if yours is
  not in INR. These stay "Preview" until a first customer agrees to a check.

## 8. Risks and questions

| Risk | Answer |
|---|---|
| Few customers have the detailed export | Estimate at once, and steps for the export. The page asks for it *before* the script is run |
| Customers who buy through a reseller may have no access to the bill, or see other prices [N] | Estimate. Ask the first such customer |
| Commitment fees are spread wrongly and give a false saving | Compared cost + rest = the whole bill, always tested. Low confidence for these servers until proven on a real bill |
| Moving data out is not free by itself. Google waives it only for a customer who ends the agreement for that service, after a request and within a time limit [D] | The report says exactly this, and gives the amount of data |

| # | Question for the owner | Recommended |
|---|---|---|
| 1 | Do you approve the main way (BigQuery export) and the fallback (list prices), and no CSV upload for now? | Yes |
| 2 | Can you open a small Google Cloud account and switch on the detailed export now? It can cost a few USD at Google (not checked) | Yes, now: it needs time to fill |
| 3 | Will you make the API key for the price list? | Yes. Without it there is no estimate, and customers without the export get only sizes and the AWS price |
| 4 | Are the first services right: servers, disks, Cloud SQL, AlloyDB and buckets, with Spanner only counted? | Yes |
| 5 | You allowed one exception of our security scanner for the network call of the Azure script. The Google script needs the same one, with the same test. Do you allow it? | Yes |

## 9. What was checked on 2026-12-28

- **Read directly [D]:** the public API descriptions of Compute, SQL Admin, AlloyDB, Spanner, Storage, Monitoring, Cloud Billing (v1 and v2beta), Resource Manager, BigQuery, IAM and IAM Credentials:
  calls, fields, page sizes, own audiences, byte limit. The price pages of Compute Engine, BigQuery and Monitoring, and Google's page on leaving Google Cloud. The Catalog API's answers without a key
  and with a false one.
- **Only from search results [S]:** the pages of `docs.cloud.google.com` on billing export and its tables, cost table, roles, commitments, sustained use, disk speed, metrics, Cloud Shell and identity
  federation.
- **Blocked here, not worked around:** `docs.cloud.google.com`, `cloudpricingcalculator.appspot.com`, `www.gstatic.com`, `gcloud-compute.com`.
- **Corrected while building stage 1:** the script also needs `instanceGroupManagers.listManagedInstances` (a POST that only reads), `nodeTemplates.aggregatedList` and a second list of the servers with
  the label of Kubernetes nodes. Google itself spreads the fees of shared commitments over projects, and some fees have no project. Spend-based commitments show only by their fees. The storage metric of
  AlloyDB exists.
- **Not verified, for the real test:** whether the detailed export fills in the month before when the standard one was on already; the names in the export and how they match our lists of servers, disks and
  databases; credits on a real bill; that the permissions of section 2 are enough; whether some APIs need a "quota project" and one more permission (`serviceusage.services.use`); the metric for the
  storage of AlloyDB; the default limits of Monitoring; the Python version of Cloud Shell; what resellers' customers can see.
