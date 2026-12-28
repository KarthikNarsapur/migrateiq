# Google Cloud collector

`collector/migrateiq_collect_gcp.py` is a script that a customer runs in Google Cloud Shell. It writes one file,
`migrateiq-gcp-inventory.json`, which they upload to MigrateIQ. The file format is in `docs/gcp-inventory-format.md`.

The script has been tested only against a simulated Google so far. A run in a real project is still to come. **This version does not read
costs**: the file says so for each billing account (`not_asked`).

## Run it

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
until when.

Until everything is read, the answers of Google are kept in `.migrateiq-gcp-collector-cache`, which only you can open. They hold the names and project IDs
as Google has them, but no token. A run that could read everything deletes what it used. Data that is too old is deleted by the next run in the same
folder. Do not upload this folder; you can delete it at any time. In a folder that cannot be private, nothing is kept, and the script says so. Another
account does not use what yours has read: the data is kept under a hash of your account's name.

**If you get more rights to see resources, delete this folder first**: `rm -r .migrateiq-gcp-collector-cache`.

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

Google does not name projects that you may not see, so nothing marks them as missing. Compare the numbers at the end of the run with what you expect.

A service that is switched off in a project counts as "nothing there". The script never switches one on.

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

- It changes nothing, and sends nothing anywhere but to eight services of Google, such as `compute.googleapis.com`. It can only send the requests in
  `ALLOWED_CALLS`, at the top of the script, each with a fixed list of the fields that Google may answer. A test checks that there is no other way to the
  network. Two of the requests are of the kind POST, but only read the members of a group.
- It does not ask for metadata, startup scripts, labels, tags, descriptions, IP addresses, service accounts or passwords, nor for what is in a bucket or a
  database.
- The file has no project IDs or numbers, billing account IDs, e-mail addresses or GUIDs: they are replaced by `PROJECT`, `ID` and `EMAIL`, also inside
  other names. The script knows only the IDs of projects that you can see. The ID of another one, and the number of an organisation or folder, stays if
  someone used it in a name.
- It takes the sign-in from the gcloud CLI (`gcloud auth print-access-token`). The token stays in memory. It is never shown or written.

You can read the file before uploading it: `python3 -m json.tool migrateiq-gcp-inventory.json | less`

## What Google charges

Cloud Shell and the lists are free. For reading Monitoring, Google charges for each series of figures that it returns: the first 1,000,000 of a month are free for
each billing account, then 0.50 USD for 1,000,000 (December 2026). The script reads two to seven series for each server that has figures, and a few for each database
and bucket. For 5,000 servers that is at most about 35,000 in one run.
