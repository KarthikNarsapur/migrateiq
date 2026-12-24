# Azure collector

`collector/migrateiq_collect_azure.py` is a script that a customer runs in Azure Cloud Shell. It writes one file,
`migrateiq-azure-inventory.json`, which they upload to MigrateIQ. The file format is in `docs/azure-inventory-format.md`.

The script has been tested only against a simulated Azure so far. A run in a real subscription is still to come.

## Run it

1. Sign in to the Azure portal and open **Cloud Shell**. Choose **Bash**.
2. Choose **Manage files > Upload** and select `migrateiq_collect_azure.py`.
3. Run `python3 migrateiq_collect_azure.py --label Production`. The label is a name for your estate in the report.
4. Read the list of subscriptions and answer `y`. (`--yes` skips the question.)
5. **Download the file at once**: choose **Manage files > Download**, enter `migrateiq-azure-inventory.json`, and upload that
   file to MigrateIQ.

Without more, it reads every enabled subscription that you can see. To choose, name them, or give their IDs:
`python3 migrateiq_collect_azure.py --label Production --subscription "Shop" --subscription "Shop test"`

Cloud Shell closes after 20 minutes without activity. A session without storage (**ephemeral**) then loses its files, the
result included. For many subscriptions, choose a session with a storage account.

If the run is cut off, run the same command again. Subscriptions that were read completely less than 24 hours ago, in the same
month, are not read again. They are kept in `.migrateiq-azure-collector-cache`, which only you can open and which is deleted once the file
is written. Without storage, this folder is lost as well.

Azure answers only a limited number of cost requests in an hour for a whole tenant. If they are used up, the script stops and
says so. Run the same command again an hour later.

Azure Government, Azure in China and other special clouds are not supported.

## Permissions

The role **Reader** on each subscription is enough for resources, metrics and costs. Two things can still hide data:

- With an Enterprise Agreement, an administrator can switch off that readers see costs (**AO view charges**). With a Microsoft
  Customer Agreement or a partner there are similar settings. The script then says that costs could not be read.
- Azure does not say what you may not see. If your role covers only some resource groups, the lists are short and nothing marks them as
  short. Compare the numbers at the end of the run with what you expect.

## What it reads

- The names of your subscriptions.
- Virtual machines, scale sets, managed disks, SQL databases, elastic pools and managed instances, PostgreSQL and MySQL
  flexible servers, and storage accounts: name, region, size, state, licence, and similar fields. For SQL Server on virtual machines also
  the edition.
- Azure's list of sizes, for vCPU and memory.
- Metrics: CPU and memory use of running servers in the last 14 days, as averages of 15 minutes, and the size of blobs in each tier.
- Cost Management, for the last full month: cost by service, region, kind of charge and resource, with reservations and savings
  plans spread over their use.

If something cannot be read, the script says so, marks it in the file, and continues.

## What it does not do

- It changes nothing, and sends nothing anywhere but to Azure's own `management.azure.com`. It can only send the requests in
  `ALLOWED_CALLS`, at the top of the script. A test checks that there is no other way to the network.
- It does not ask for tags, IP addresses, administrator names, user data, custom data, keys, connection strings or settings of
  extensions.
- It does not write subscription, tenant or other GUIDs with dashes: each becomes `ID`. Other names are written as you typed them.
- It takes the sign-in from the Azure CLI (`az account get-access-token`). The token stays in memory. It is never shown or written.

You can read the file before uploading it: `python3 -m json.tool migrateiq-azure-inventory.json | less`

## What Microsoft charges

Cloud Shell and Resource Graph are free. Microsoft can charge for requests for metrics; its price list for Azure Monitor has the
price. The script sends one such request for each running server and one for each storage account, and a second one for a server
that has no figure for memory. A request that fails for a moment is repeated. A session with storage uses a storage account of yours, at its normal price.
