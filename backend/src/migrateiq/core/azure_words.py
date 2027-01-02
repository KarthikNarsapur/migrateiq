"""The words for the codes in an Azure to AWS assessment, for its reports. Pure data.

Tests check that every code of the calculation and of the file is here. The OTHER_ texts are for a
code from a newer document. The rules behind the words: docs/azure-move.md.
"""

from __future__ import annotations

# One, and several.
KIND = {
    "servers": ("Server", "Servers"),
    "scale_sets": ("Scale set", "Scale sets"),
    "disks": ("Managed disk", "Managed disks"),
    "databases": ("Database", "Databases"),
    "storage_accounts": ("Storage account", "Storage accounts"),
}
OTHER_KIND = ("Other resource", "Other resources")

# What replaces each kind on AWS.
AWS_SERVICE = {
    "servers": "Amazon EC2",
    "scale_sets": "Amazon EC2",
    "disks": "Amazon EBS",
    "databases": "Amazon RDS",
    "storage_accounts": "Amazon S3",
}
OTHER_AWS_SERVICE = "AWS"

# A reason can be for one database, or for all databases of one logical server.
REASON = {
    "deallocated": (
        "It is deallocated, so Azure does not bill the server itself now. Its disks are items of "
        "their own."
    ),
    "stopped_database": (
        "The database server is stopped, so we do not price it. Its storage is in the data to move."
    ),
    "no_servers": "The scale set has no servers at the moment.",
    "gpu": "It has a GPU, for which we have no AWS match yet.",
    "windows_on_arm": "It runs Windows on an ARM processor, for which we have no AWS match.",
    "size_unknown": "Its size is not in the file, or could not be read.",
    "performance_unknown": "The IOPS or the throughput of the disk is not in the file.",
    "storage_unknown": "The size of its storage is not in the file.",
    "pool_not_in_file": "The elastic pool that it uses is not in the file.",
    "data_warehouse": (
        "It is a data warehouse (dedicated SQL pool), for which we have no AWS match yet."
    ),
    "cluster": "It is a PostgreSQL cluster of several nodes, for which we have no AWS match yet.",
    "too_large": "We found no AWS size that is large enough.",
    "too_fast": "The disk is faster than one EBS volume of its size can be.",
    "no_blobs": "It holds no blobs, so there is nothing that we can price on S3.",
    "tier_not_mapped": (
        "It holds a type of blob that we do not match with S3, such as the page blobs of disks."
    ),
    "not_priced": "We have no AWS price for what would replace it.",
    "created_after_the_month_began": (
        "It was created after the month of the bill began, so the bill has no full month of it."
    ),
    "no_cost": "The file does not have its full cost of last month, or the cost is not above zero.",
    "count_can_differ": (
        "A scale set can have had more or fewer servers last month than it has now."
    ),
    "price_far_below_cost": (
        "The AWS price is less than 20 percent of today's cost, so that cost seems to be for more "
        "than we price."
    ),
    "cost_not_only_blobs": (
        "The S3 price is less than 80 percent of today's cost, so that cost seems to be for more "
        "than blobs."
    ),
    "cost_not_only_disk": (
        "The EBS price is less than 65 percent of today's cost, so that cost seems to be for more "
        "than the disk, such as paid bursting."
    ),
    "faster_than_priced": (
        "It has more IOPS in Azure than the AWS price includes: 3,000 IOPS, or 12,000 for "
        "PostgreSQL and MySQL with at least 400 GiB. The file does not show how much of today's "
        "cost is for that speed."
    ),
    "unpriced_replicas": (
        "Today's cost is for more than one replica, and the AWS price is for at most one standby."
    ),
    "extended_support": (
        "Azure charges extended support for its old engine version. The file does not show how "
        "much of today's cost it is, and the AWS price does not have it."
    ),
    "second_region": "It keeps copies in a second region. The AWS price has no second copy.",
    "premium_storage": "It is premium storage. S3 Standard is slower to answer.",
    "zone_copies": (
        "The disk keeps copies in several zones. An EBS volume keeps its copies in one zone."
    ),
    "no_azure_price": "We have no Azure list price that fits it.",
}
OTHER_REASON = "It is not compared, for a reason that this report cannot name."

NOTE = {
    "stopped_and_billed": (
        "It is stopped but not deallocated, so Azure still bills it. It counts as running."
    ),
    "state_unknown": (
        "It was starting or stopping, or its state is not known. It counts as running."
    ),
    "ran_part_of_the_time": (
        "It seems to have run only part of the last 14 days. An AWS price is for the full month."
    ),
    "short_history": (
        "There is less than one week of figures about its use, so the AWS size is unsure."
    ),
    "made_smaller": (
        "It gets a smaller size on AWS than it has today, because it used less in the last 14 days."
    ),
    "sized_on_allocated": (
        "Its CPU or memory use is not in the file, so we sized it on what it has today."
    ),
    "full_core_vcpus": (
        "Each of its vCPUs is a full core. Two vCPUs on AWS are mostly one core, so we counted each"
        " one twice."
    ),
    "kubernetes_node": (
        "It is a node of Azure Kubernetes Service. It keeps its size, because containers can"
        " reserve more than they use. The fee for the cluster is not compared."
    ),
    "no_disk_in_file": (
        "The file has no disk of this server, so its system disk is in no AWS price here."
    ),
    "spot_at_on_demand_price": "It is a Spot server. An AWS price here is never a Spot price.",
    "new_licence_cost": (
        "You use a licence that you own (Azure Hybrid Benefit). The AWS price includes a licence, "
        "which is a new cost."
    ),
    "os_licence_not_priced": "The licence of Red Hat or SUSE is not in the AWS price.",
    "database_licence_not_priced": (
        "The licence of its database software, such as SQL Server, is not in the AWS price."
    ),
    "os_unknown": "Its operating system is not known. An AWS price is for Linux.",
    "no_savings_plan_price": "We have no Savings Plan price for it.",
    "unattached": "No server uses this disk, so it may not be needed.",
    "lower_performance": "The disk is faster in Azure than the AWS disk that we priced.",
    "shared_by_several_servers": (
        "Several servers use this disk. We match such a disk only with an io2 volume."
    ),
    "one_server_for_several_databases": (
        "All databases and pools of this logical server become one RDS for SQL Server instance."
    ),
    "check_enterprise_features": (
        "The AWS match is SQL Server Standard Edition. Check that you use no features of "
        "Enterprise Edition."
    ),
    "above_standard_edition": (
        "By our estimate it has more than 128 GiB of memory. SQL Server Standard Edition uses at "
        "most 128 GiB for its data."
    ),
    "hardware_unknown": "We do not know its hardware, so its memory is an estimate.",
    "many_databases": (
        "It has more than 30 databases. The number that one RDS instance can hold is limited, and "
        "we did not check it."
    ),
    "maximum_storage": (
        "Its storage counts at the maximum size, which can be far more than what is used."
    ),
    "storage_above_limit": (
        "It has more than 16 TiB of storage. That is the largest size in the AWS price list."
    ),
    "performance_not_included": (
        "It has more IOPS in Azure than the AWS price includes: 3,000 IOPS, or 12,000 for "
        "PostgreSQL and MySQL with at least 400 GiB."
    ),
    "serverless_at_its_maximum": (
        "It is serverless, so its cost in Azure depends on its use. It counts at its largest size "
        "for the full month."
    ),
    "replicas_not_included": (
        "It has more than one paid replica. The AWS price has at most one standby."
    ),
    "today_has_backups": (
        "Today's cost includes its backups, and any other extras such as paid disk operations. "
        "The AWS price does not, and the file does not show how much they are."
    ),
    "today_has_requests": (
        "Today's cost includes requests, and any files, queues and tables. The AWS price does not."
    ),
    "today_can_have_bursting": (
        "Azure offers paid bursting for Premium disks above 512 GiB. If it is on, today's cost "
        "includes it, and the AWS price does not. The file does not show it."
    ),
    "slower_storage": "It has blobs in premium storage. S3 Standard is slower to answer.",
}
OTHER_NOTE = "There is more to know about this item, which this report cannot name."

NO_SAVING = {
    "nothing_compared": "Nothing in the file can be compared.",
    "no_usd": (
        "Azure gave no cost in USD for at least one subscription, and we make up no exchange rate."
    ),
    "share_too_small": (
        "Less than 80 percent of the Azure amounts that we analysed can be compared. The sum "
        "of a few items would look like the saving of the whole move."
    ),
    "too_few_azure_prices": (
        "Fewer than 80 percent of the items that cost money have an Azure list price that fits. "
        "The sum of a few items would look like the saving of the whole move."
    ),
}
OTHER_NO_SAVING = "This report cannot name the reason."

NOT_PRICED = {
    "snapshots_and_images": (
        "Snapshots, backups and machine images, and the temporary copies that a move makes"
    ),
    "network_components": (
        "Load balancers, NAT gateways, public IP addresses, VPN and other network services"
    ),
    "data_transfer_at_the_target": (
        "Data transfer after the move: to the internet, between zones and to other Regions"
    ),
    "requests": "Requests to storage, reading from archive storage, and early deletion",
    "encryption_keys": "Encryption keys and their use",
    "changes_during_the_move": "Data that changes during the move and is sent again",
    "tools_and_downtime": "Tools, tests, downtime and the time of your people",
    "licences": (
        "Software licences, apart from Windows on servers and SQL Server on Amazon RDS, and "
        "subscriptions of a marketplace"
    ),
    "both_sides_at_the_same_time": "The time in which Azure and AWS both run and both cost money",
    "data_out_of_azure": "What Microsoft charges for sending your data out of Azure",
}
OTHER_NOT_PRICED = "Something else that this report cannot name"

# Parts that could not be read, or only in part.
UNREAD = {
    "servers": "servers",
    "scale_sets": "scale sets",
    "disks": "disks",
    "databases": "databases",
    "storage_accounts": "storage accounts",
    "sizes": "vCPU and memory of the server sizes",
    "usage": "CPU and memory use",
    "cost": "cost",
}
OTHER_UNREAD = "another part"

WARNING = {
    "cost_lists_differ": (
        "Azure gave totals that do not agree, so some costs may not fit together. Azure can add to"
        " a month while the script reads it."
    ),
    "commitments_without_cost": (
        "Azure did not give the cost of your reservations or savings plans, so today's cost is too"
        " low."
    ),
    "month_not_final": (
        "The file was made in the first five days of a month. Microsoft can still have changed the"
        " costs of the month before."
    ),
}
OTHER_WARNING = "There is a warning about the costs that this report cannot name."

COST_STATUS = {
    "available": "The cost was read.",
    "no_data": "Azure had no costs for the last full month.",
    "denied": "The person who ran the script may not see the costs.",
    "error": "The script could not read the costs. Run it again to try once more.",
}
OTHER_COST_STATUS = "The cost is not known."

MOVE_UNAVAILABLE = {
    "prices_unavailable": (
        "We have no current AWS prices for the target Region. Run the script and upload its new "
        "file to try again."
    ),
    "no_resources": "The file has no server, disk, database or storage account.",
    "calculation_failed": (
        "Something went wrong on our side. Run the script and upload its new file to try again."
    ),
}
OTHER_MOVE_UNAVAILABLE = "This report cannot name the reason."

# The calculation has "normal" and "low".
CONFIDENCE = {"high": "High", "medium": "Medium", "normal": "Normal", "low": "Low"}
OTHER_CONFIDENCE = "Not known"
