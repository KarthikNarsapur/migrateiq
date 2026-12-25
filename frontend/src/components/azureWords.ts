/**
 * The words for the codes in the result of an Azure estate (docs/azure-assessment-api.md, docs/azure-move.md and
 * docs/azure-inventory-format.md). A test compares them with the backend's codes. `say` in awsWords.ts
 * gives the neutral words for a code that is not here.
 */

type Words = Readonly<Record<string, string>>;

/** One, and several. */
export const KIND: Readonly<Record<string, readonly [string, string]>> = {
  servers: ["Server", "Servers"],
  scale_sets: ["Scale set", "Scale sets"],
  disks: ["Disk", "Disks"],
  databases: ["Database", "Databases"],
  storage_accounts: ["Storage account", "Storage accounts"],
};
export const OTHER_KIND = ["Other resource", "Other resources"] as const;

/** What the target is a type of. */
export const TARGET_SERVICE: Words = {
  servers: "Amazon EC2",
  scale_sets: "Amazon EC2",
  disks: "Amazon EBS",
  databases: "Amazon RDS",
  storage_accounts: "Amazon S3",
};

/** Why an item is not compared. */
export const REASON: Words = {
  deallocated: "The server is switched off (deallocated), so it has no running cost to compare. Its disks are items of their own.",
  stopped_database: "The database is stopped. Its storage still counts as data to move.",
  no_servers: "The scale set has no servers at the moment, so there is nothing to price.",
  gpu: "It has a GPU. We cannot match those to an AWS type yet.",
  windows_on_arm: "It runs Windows on an Arm processor. We cannot match that to an AWS type.",
  size_unknown: "The file does not say how large it is, or how large one of its databases is.",
  performance_unknown: "The file does not say how fast the disk is (IOPS and throughput).",
  storage_unknown: "The file does not say how much storage it has, or how much one of its databases has.",
  pool_not_in_file: "A database is in an elastic pool that is not in the file, so its size is not known.",
  data_warehouse: "It is a data warehouse (dedicated SQL pool). We cannot match that to an AWS type.",
  cluster: "It is a PostgreSQL cluster of several nodes. We cannot match that to an AWS type.",
  too_large: "It is larger than the largest AWS type or disk that we can price for it.",
  too_fast: "It is faster than one EBS disk of this size can be.",
  no_blobs: "The storage account has no blobs. We price nothing else that it can hold.",
  tier_not_mapped: "It has blobs that we cannot match to S3, such as page blobs, which are mostly disks of servers.",
  not_priced: "Our AWS price list for the target Region has no price for it.",
  created_after_the_month_began: "It was created after the month of the cost began, so that cost is not for a whole month.",
  no_cost: "Last month's cost is not in the file for all of it, or is not above zero.",
  count_can_differ: "The scale set can have had more or fewer servers last month than now, so the two costs do not match.",
  price_far_below_cost: "The AWS price is less than a fifth of today's cost. That cost is then for more than what we priced.",
  cost_not_only_blobs:
    "S3 costs less than 80% of today's cost. That cost then also has other things in it, such as files, queues, tables or requests.",
  second_region: "Azure keeps a copy in a second region. The AWS price has no second copy.",
  premium_storage: "It is premium storage. S3 Standard is slower to answer.",
  zone_copies: "Azure keeps copies of this disk in several zones. An EBS disk has its copies in one zone.",
};

/** What a reader must know about an amount. */
export const NOTE: Words = {
  stopped_and_billed: "It is stopped, but Azure still bills it. It counts as running.",
  state_unknown: "Its state is not clear. It counts as running.",
  ran_part_of_the_time:
    "It has figures for less than 95% of the last 14 days, so it ran only part of the time. An AWS price is for the full month.",
  short_history: "Its use was measured for less than 7 days, so the AWS size is less sure.",
  sized_on_allocated: "Figures for its CPU or memory use are missing. For those, the AWS size covers all that it has today.",
  no_disk_in_file: "The file has no disk for this server, so its system disk is not priced.",
  spot_at_on_demand_price: "It is a spot server today. An AWS price is the normal price, not one for spot.",
  new_licence_cost: "You use your own Microsoft licence on Azure today. An AWS price includes a licence, which is a new cost.",
  os_licence_not_priced: "The licence of Red Hat or SUSE is not in the AWS price.",
  database_licence_not_priced: "It seems to run SQL Server or another paid database. That licence is not in the AWS price.",
  os_unknown: "The operating system is not known. An AWS price is for Linux.",
  no_savings_plan_price: "Our price list has no Savings Plan price for this type.",
  unattached: "No server uses this disk. You may not need it.",
  lower_performance: "The disk is faster today than what the AWS price includes.",
  shared_by_several_servers: "Several servers use this disk together. On AWS that needs a disk of the type io2.",
  one_server_for_several_databases: "All databases and pools of this Azure SQL server become one RDS for SQL Server instance.",
  check_enterprise_features:
    "The AWS type is for SQL Server Standard Edition. Azure gives Enterprise features in every tier: check whether you use them.",
  above_standard_edition: "It has more than 128 GiB of memory. SQL Server 2022 Standard uses at most 128 GiB for its data.",
  hardware_unknown: "We do not know its hardware, so we assume 5.1 GiB of memory for each vCore.",
  many_databases: "It has more than 30 databases. RDS has a limit for each type: check it before you move.",
  maximum_storage: "Its storage counts at the maximum size, which can be far above what you use.",
  storage_above_limit: "It has more than 16 TiB of storage, the largest size in the AWS price list.",
  performance_not_included: "It has more than 3,000 IOPS today. The AWS price does not include more than that.",
  serverless_at_its_maximum: "It is serverless today. It counts at its maximum size.",
  replicas_not_included: "It has more than one paid replica. The AWS price does not include the others.",
  today_has_backups: "Today's cost includes backups. The AWS price does not.",
  today_has_requests: "Today's cost can include requests, files, queues and tables. The AWS price is for blobs only.",
  slower_storage: "S3 Standard is slower to answer than the premium storage of today.",
};

export const NO_SAVING: Words = {
  nothing_compared: "Nothing in the file can be compared. The reasons are below.",
  no_usd: "Azure gave no amounts in USD for part of the cost. We do not make up an exchange rate.",
  share_too_small: "Less than 80% of the analysed cost can be compared. A saving on that part alone could mislead.",
};

/** What a move can also need and has no price here. */
export const NOT_PRICED: Words = {
  snapshots_and_images: "Snapshots, backups and machine images, and the temporary copies that a move makes",
  network_components: "Load balancers, NAT gateways, public IP addresses, VPN and Direct Connect",
  data_transfer_at_the_target: "Data transfer after the move: to the internet, between zones and to other Regions",
  requests: "S3 and disk requests, reading from archive storage, and early deletion",
  encryption_keys: "Encryption keys, and copying data that is encrypted with them",
  changes_during_the_move: "Data that changes during the move and is sent again",
  tools_and_downtime: "Tools, tests, downtime and the time of your people",
  licences: "Software licences, except those of Windows on servers and of SQL Server on RDS",
  both_sides_at_the_same_time: "Paying for Azure and AWS at the same time while you move",
  data_out_of_azure: "What Microsoft charges for sending the data out of Azure",
};

const NEW_UPLOAD = "Upload the file again to try once more.";

export const MOVE_UNAVAILABLE: Words = {
  prices_unavailable: `We have no current AWS prices for this Region. ${NEW_UPLOAD}`,
  no_resources: "The file has no server, disk, database or storage account.",
  calculation_failed: `Something went wrong on our side. ${NEW_UPLOAD}`,
};

export const PART: Words = {
  servers: "servers",
  scale_sets: "scale sets",
  disks: "disks",
  databases: "databases",
  storage_accounts: "storage accounts",
  sizes: "vCPU and memory of the server sizes",
  usage: "CPU and memory use",
  cost: "cost",
};
export const OTHER_PART = "something else that this page cannot name yet";

/** Nothing for `available`. */
export const COST_STATUS: Words = {
  available: "",
  no_data: "Azure had no cost for last month.",
  denied: "The sign-in that ran the script may not see costs. Ask your Azure administrator, then run the script again.",
  error: "The script could not read the cost. Run it again to try once more.",
};
export const OTHER_COST_STATUS = "There is no cost, for a reason that this page cannot name yet.";

export const COST_WARNING: Words = {
  cost_lists_differ:
    "Azure gave totals for the same month that are more than 1% apart, so the amounts by service and by resource do not add up to the same.",
  commitments_without_cost: "You use reservations or savings plans, and Azure did not give their cost. The cost here is too low.",
  month_not_final:
    "The script ran in the first five days of a month, when Microsoft can still change the cost of the month before. Run it from day 6 for the final cost.",
};
