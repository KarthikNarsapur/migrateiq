# Azure collector

`collector/migrateiq_collect_azure.py` is a script that a customer runs in Azure Cloud Shell. It writes one file,
`migrateiq-azure-inventory.json`, which they upload to MigrateIQ. The file format is in `docs/azure-inventory-format.md`.

The script has been tested only against a simulated Azure so far. A run in a real subscription is still to come.

## Run it

1. Sign in to the Azure portal and open **Cloud Shell**. Choose **Bash**.
2. Choose **Manage files > Upload** and select `migrateiq_collect_azure.py`.
3. Run `python3 -I migrateiq_collect_azure.py --label Production`. The label is a name for your estate in the report.
4. Read the list of subscriptions and answer `y`. (`--yes` skips the question.)
5. **Download the file at once**: choose **Manage files > Download**, enter `migrateiq-azure-inventory.json`, and upload that
   file to MigrateIQ. The script prints the full path of the file, which the form for the download wants.

`-I` makes Python ignore other files in the folder and settings that could change what runs.

**Run it from day 6 of a month.** The costs are those of the month before, and until day 5 Microsoft can still change them. The script
says so when it is earlier.

Without more, it reads every enabled subscription that you can see. To choose, name them, or give their IDs:
`python3 -I migrateiq_collect_azure.py --label Production --subscription "Shop" --subscription "Shop test"`

Only subscriptions of the tenant that you are signed in to are read. For another tenant, run `az login --tenant` with its name, and
then the script again. Each run gives its own file, so download the first one before.

Subscriptions that are not enabled, such as `PastDue` or `Warned`, are named on the screen and not read, unless you name them. They can
still have costs.

### If it is cut off

Cloud Shell closes after 20 minutes without a key press, also while the script is running. Press Enter now and then. A session without
storage (**ephemeral**) then loses its files, the result included. For many subscriptions, choose a session with a storage account.
For 100 subscriptions and 5,000 servers, expect about a quarter of an hour.

The script reads up to four subscriptions at the same time, so the lines on the screen are mixed. Each line about a subscription names
it; "Azure is busy" can be about any of them. The file does not depend on which one is the fastest. The limits on the number of requests are for the whole script. If Azure asks it to wait with its
lists or costs, it waits for all subscriptions. If that would take more than five minutes, it does not wait: these lists or costs are marked as not read,
or the script stops because the cost requests are used up.

If the run is cut off, or something could not be read, run the same command again. It reads only what is missing. The script shows until
when this works: for 24 hours, but not beyond the end of the month (UTC). Costs that were read before day 6 are read again from day 6 on.

Until everything is read, the answers of Azure are kept in `.migrateiq-azure-collector-cache`, which only you can open. They hold
Azure's IDs of your resources, but no token. A run that could read everything deletes what it used. Data that is too old is deleted
by the next run in the same folder. Do not upload this folder; you can delete it at any time. In a folder that cannot be private, such as
`~/clouddrive`, nothing is kept, and the script says so.

**If you get more rights to see resources, delete this folder first**: `rm -r .migrateiq-azure-collector-cache`. Azure does not say that a list
is short, so the short lists from before would be used again. Only for costs that were refused this is not needed: they are always
asked for again. Another account does not use what yours has read: the data is kept under a hash of your account's ID, which the script
takes from the sign-in.

Azure answers only a limited number of cost requests in an hour for a whole tenant. If they are used up, the script stops and
says so. Run the same command again an hour later: it continues.

If you start the script from a script of your own: it ends with exit code 0 when it has written the file, 3 when there is no subscription
to read, 4 when there is too much for one file, 5 when the cost requests are used up, 2 for a wrong option, 130 when you stop it, and 1 for
anything else.

Azure Government, Azure in China and other special clouds are not supported.

## Permissions

The role **Reader** on each subscription is enough for resources, metrics and costs. Three things can still hide data:

- With an Enterprise Agreement, an administrator can switch off that readers see costs (**AO view charges**). With a Microsoft
  Customer Agreement or a partner there are similar settings. The script then says that costs could not be read.
- With pay-as-you-go, Azure gives the cost neither of reservations nor of savings plans. If you use them, the total is too low, and
  the script says so.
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
  plans spread over their use. Support plans, tax and credits are not included.

If something cannot be read, the script says so, marks it in the file, and continues. At the end it
counts what has no figures, such as servers without CPU use.

A file can have at most 20 MiB and 50,000 costs of resources for each subscription. Above that, the script adds up the smallest costs
without the name of the resource, and says so. The total stays the same.

## What it does not do

- It changes nothing, and sends nothing anywhere but to Azure's own `management.azure.com`. It can only send the requests in
  `ALLOWED_CALLS`, at the top of the script. A test checks that there is no other way to the network.
- It does not ask for tags, IP addresses, administrator names, user data, custom data, keys, connection strings or settings of
  extensions.
- The file has no subscription, tenant or other GUIDs with dashes: each becomes `ID`. Other names are written as you typed them.
- It takes the sign-in from the Azure CLI (`az account get-access-token`). The token stays in memory. It is never shown or written.

You can read the file before uploading it: `python3 -m json.tool migrateiq-azure-inventory.json | less`

## What Microsoft charges

Cloud Shell and Resource Graph are free. For metrics, Microsoft's price list has the first 1,000,000 requests of a month free, and then
0.01 USD for 1,000 (East US and Central India, December 2026). The script sends about one request for each running server and one for
each storage account, and a second one for a server that has no figure for memory. Failed requests are repeated. A session with storage uses a storage account of yours, at its normal price.
