# Google Cloud collector

`collector/migrateiq_collect_gcp.py` is a script that a customer runs in Google Cloud Shell. It writes one file,
`migrateiq-gcp-inventory.json`, which they upload to MigrateIQ. The file format is in `docs/gcp-inventory-format.md`.

The script has been tested only against a simulated Google so far. A run in a real project is still to come, and the query for the bill has not
yet run in BigQuery.

## Run it

For the cost of each server, the **detailed billing export** must be there first: see "The bill" below.

1. Sign in to the Google Cloud console and choose **Activate Cloud Shell**.
2. Choose **More > Upload** and select `migrateiq_collect_gcp.py`.
3. Run `python3 -I migrateiq_collect_gcp.py --label Production`. The label is a name for your estate in the report. If Cloud Shell asks, choose
   **Authorize**.
4. Read the list of projects and answer `y`. (`--yes` skips the question.)
5. **Download the file**: run `cloudshell download migrateiq-gcp-inventory.json`, and upload that file to MigrateIQ.

`-I` makes Python ignore other files in the folder and settings that could change what runs.

Without more, it reads every active project that you can see and that has billing. To choose:

| Option | Reads |
|---|---|
| `--project shop-prod` | This project, by ID, number or name. Repeat it for more |
| `--folder 123` | All projects in this folder and in the folders below it. Only the number |
| `--organization 123` | All projects of this organisation. Only the number |

`--billing-table PROJECT.DATASET.TABLE` names the table with the bill, if the script does not find it. Repeat it for other billing accounts.

Projects without billing are named on the screen and not read. One file can have at most 500 projects, 5,000 servers and 20 MiB. Above a limit the script
stops, writes nothing and says which limit it was. Then make one file for each part, and download each before the next run.

Keep the list of projects from the screen. The file has `p1`, `p2` and so on in place of the IDs, and only this list shows which is which.

### If it is cut off

Cloud Shell closes after 40 minutes without a key press, also while the script is running, and after 12 hours in any case. Press Enter now and then. Do not
use the ephemeral mode: its files are lost when it closes.

The script reads up to four projects at the same time, so the lines on the screen are mixed. The file does not depend on which one is the fastest. If a
service of Google asks it to wait, it waits for all projects. If that would take more than five minutes, it does not wait: these parts are marked as not
read.

If the run is cut off, or something could not be read, run the same command again. It reads only what is missing. This works for 24 hours; the script shows
until when, which is never after the end of the month. The file then has the date and time of the first run.

Until everything is read, the answers of Google are kept in `.migrateiq-gcp-collector-cache`, which only you can open. They hold the names and project IDs
as Google has them, but no token. A run that could read everything deletes what it used. Data that is too old is deleted by the next run in the same
folder. Do not upload this folder; you can delete it at any time. In a folder that cannot be private, nothing is kept, and the script says so. Another
account does not use what yours has read: the data is kept under a hash of your account's name.

**If you get more rights to see resources, delete this folder first**: `rm -r .migrateiq-gcp-collector-cache`.

## The bill

The costs are those of the last full month. They come from Google's export of the bill to BigQuery, which someone must have switched on. For each billing
account of the chosen projects, the script looks for a table `gcp_billing_export_resource_v1_…`, first in the chosen projects, then in the others that you can
see (at most 1,000 projects and 1,000 datasets each time).

| What is there | In the file |
|---|---|
| The detailed export | The cost of each resource (`available`) |
| Only the standard export | The exact total, but no cost for a single server (`standard_only`) |
| No export, or one that you may not see | No costs (`no_export`) |

**To switch it on**, someone needs the role Billing Account Costs Manager or Billing Account Administrator, and BigQuery User on the project for the export. In
the console: **Billing > Billing export > BigQuery export**, then the detailed usage cost. Choose a dataset in the **multi-region EU or US**: only then Google
also fills in the month before, within up to five days. In a single region, the export starts on the day of switching it on.

If the export is in a project that you cannot see, ask for BigQuery Data Viewer on that one table, and name it with `--billing-table`.

**The query.** The script sends one fixed text for each billing account (`DETAILED_BILL` in the script). Only the name of the table, the month and the IDs of the
chosen projects are put in, and each is checked first. Before it runs, a free test run of BigQuery must say that it is a `SELECT` and reads only this table. It

- appears in the query history of the project in which it runs: that of the table, or else the first of the chosen projects in which you may run queries. The
  screen names it. BigQuery also keeps the result there for 24 hours, for you only;
- reads at most 100 GiB. The script shows the size first, and BigQuery refuses more. Normally it reads every month in the table, so that no late cost can be
  missing. If that is above the limit, or if the owner of the table has set that no query may read all of it, it reads only what Google loaded since one month
  before the month (`RECENT_BILL`). If that is also too much, the status is
  `not_asked`, and the screen says why and how to get at least the total;
- costs nothing within Google's free 1 TiB a month for each billing account, and 6.25 USD for 1 TiB above it (US price, December 2026). So 100 GiB cost at most
  0.61 USD. The script does not know what else you used in the month. If its own queries need more than 1 TiB together, it asks, and with `--yes` it leaves the
  rest out;
- is cancelled when you press Ctrl+C, and after ten minutes.

**What is checked, and what is not.** BigQuery has not run this query yet, and neither has any other engine. It was compared with Google's documentation by reading. The
tests compare each word of it with `backend/tests/fixtures/gcp_bill.sql`, so nobody can change it unnoticed, but that does not show that it is right. The sums in the
tests come from a second version of the query in Python. Only a real bill can show the rest. Until then, compare the total with the invoice.

**The day of loading.** Google's own examples for the detailed export use `_PARTITIONTIME`, which BigQuery has in tables that are divided by the time of loading. For the
standard export Google shows no such example, so that one is always read in full. Google does not say into which day it puts late rows, or those of the month before that
it fills in after the switch-on. That is why the script uses this filter only for a table above the limit, with a margin of a month, and says on the screen, in the file
and in the result that a few costs can be missing. Rows that arrived just now can have no day yet (`NULL`), so they are always read.

**Large bills.** A bill can have up to 60,000 lines in the file, and fewer when the other lists need the room. If it has more, the smallest costs of resources are
added up for each price item, without their resource. The total stays exact, and each resource keeps its largest cost. The screen, the file and the result say so. If that is not enough, only this bill is left out.

**First days of a month.** Google can still change the costs of the month before. Until day 5, the screen says so.

**Which month.** The rows with the invoice month (`invoice.month`) before the day of the run in UTC, as Google advises for figures that match the invoice. Google cuts
its months by the time of Los Angeles, and its own example queries do the same with `usage_start_time`. So that time zone decides which use counts as late use of
an earlier month.

**Other projects.** Costs without a project, such as support, are in the file as they are. Of projects that you did not choose, it only says whether there are any.

**Names.** Google does not document how the bill writes the names of servers and disks. The script expects the form that Google documents for its APIs, and shows how
many names it found and their share of the cost. A cost whose resource is not found stays in the file, without a resource.

## Permissions

These roles on each project, or on the folder or organisation above it, are enough. The basic role **Viewer** is broader and should also be enough, but that
was not checked permission by permission.

| Role | For | Permissions that are used |
|---|---|---|
| Browser | The list of projects, and whether they have billing | `resourcemanager.projects.get`. For `--folder` and `--organization` also `resourcemanager.projects.list` and `resourcemanager.folders.list` there |
| Compute Viewer | Servers, disks, groups, commitments, sole-tenant nodes | `compute.instances.list`, `compute.disks.list`, `compute.machineTypes.get`, `compute.machineTypes.list`, `compute.instanceGroupManagers.list`, `compute.instanceGroupManagers.get`, `compute.commitments.list`, `compute.nodeGroups.list`, `compute.nodeTemplates.list` |
| Cloud SQL Viewer | Cloud SQL | `cloudsql.instances.list`. For the list of tiers, Google documents no permission |
| AlloyDB Viewer | AlloyDB | `alloydb.clusters.list`, `alloydb.instances.list` |
| Cloud Spanner Viewer | Spanner | `spanner.instances.list` |
| Storage Bucket Viewer | The list of buckets, not what is in them | `storage.buckets.list` |
| Monitoring Viewer | CPU, memory and storage in use | `monitoring.timeSeries.list` |
| BigQuery Data Viewer, on the table of the export or its dataset | The bill | `bigquery.tables.get`, `bigquery.tables.getData`. To find the table, also `bigquery.datasets.get` and `bigquery.tables.list`, which need the role on the dataset |
| BigQuery Job User, on the project of the table or on one of the first projects of the list (it tries 20) | The query for the bill | `bigquery.jobs.create`. It also covers reading the result and cancelling |

Google does not name projects that you may not see, so nothing marks them as missing. Compare the numbers at the end of the run with what you expect.

A service that is switched off in a project counts as "nothing there". Only Cloud Monitoring counts as not read, because the servers and buckets are there
without their figures. The script never switches a service on.

## What it reads

- The names of your projects, and which billing account each one has. In the file, the account is `b1`, `b2` and so on.
- Compute Engine servers and disks, managed instance groups, resource-based commitments and sole-tenant nodes; Cloud SQL, AlloyDB and Spanner instances;
  Cloud Storage buckets: name, region, size, state, licence, and similar fields.
- Which servers are nodes of Google Kubernetes Engine. The script asks Google for servers with Google's own label for such nodes, and gets only their numbers.
- Google's sizes of machines and databases, for vCPU and memory.
- Cloud Monitoring: CPU use of the last 14 days in steps of 15 minutes, memory use, and the storage that databases and buckets use. Memory is known only for
  servers with Google's Ops Agent and for E2 servers.

If something cannot be read, the script says so, marks it in the file, and continues. At the end it counts what has no figures, such as servers without CPU
use.

## What it does not do

- It changes nothing, and sends nothing anywhere but to nine services of Google, such as `compute.googleapis.com`. It can only send the requests in
  `ALLOWED_CALLS`, at the top of the script, each with a fixed list of the fields that Google may answer. A test checks that there is no other way to the
  network. Requests of the kind POST read the members of a group, and test, start and cancel the query for the bill.
- It does not ask for metadata, startup scripts, labels, tags, descriptions, IP addresses, service accounts or passwords, nor for what is in a bucket or a
  database.
- The file has no project IDs or numbers, billing account IDs, e-mail addresses or GUIDs: they are replaced by `PROJECT`, `ID` and `EMAIL`, also inside
  other names. The script knows only the IDs of projects that you can see, and the numbers of the folders and organisations that you name and of
  the folders below them. Another one stays if someone used it in a name.
- It takes the sign-in from the gcloud CLI (`gcloud auth print-access-token`). The token stays in memory. It is never shown or written.

You can read the file before uploading it: `python3 -m json.tool migrateiq-gcp-inventory.json | less`

## What Google charges

Cloud Shell and the lists are free. For the bill, see above. For reading Monitoring, Google charges for each series of figures that it returns: the first 1,000,000 of a month are free for
each billing account, then 0.50 USD for 1,000,000 (December 2026). The script reads two to seven series for each server that has figures, and a few for each database
and bucket. For 5,000 servers that is at most about 35,000 in one run.
