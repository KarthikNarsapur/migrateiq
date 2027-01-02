"""The words for the codes in a Google Cloud to AWS assessment, for its reports. Pure data.

Tests check that every code of the calculation and of the file is here. The OTHER_ texts are for a
code from a newer document. The rules behind the words: docs/gcp-move.md.
"""

from __future__ import annotations

# One, and several.
KIND = {
    "servers": ("Server", "Servers"),
    "disks": ("Disk", "Disks"),
    "sql_instances": ("Cloud SQL instance", "Cloud SQL instances"),
    "alloydb_clusters": ("AlloyDB cluster", "AlloyDB clusters"),
    "spanner_instances": ("Spanner instance", "Spanner instances"),
    "buckets": ("Bucket", "Buckets"),
    "node_groups": ("Sole-tenant node group", "Sole-tenant node groups"),
}
OTHER_KIND = ("Other resource", "Other resources")

# What replaces each kind on AWS.
AWS_SERVICE = {
    "servers": "Amazon EC2",
    "disks": "Amazon EBS",
    "sql_instances": "Amazon RDS",
    "alloydb_clusters": "Amazon Aurora",
    # These two never have a price here. The reasons say what could replace them.
    "spanner_instances": "AWS",
    "node_groups": "AWS",
    "buckets": "Amazon S3",
}
OTHER_AWS_SERVICE = "AWS"

REASON = {
    "stopped": (
        "It is stopped, so we do not price it. The disks of a stopped server are items of their"
        " own."
    ),
    "sole_tenant": (
        "Google bills the whole sole-tenant node and not the servers on it. The match on AWS is a"
        " Dedicated Host, for which we have no price yet."
    ),
    "gpu": "It has a GPU or TPU, for which we have no AWS match yet.",
    "windows_on_arm": "It runs Windows on an ARM processor, for which we have no AWS match.",
    "size_unknown": "Its size is not in the file, or could not be read.",
    "disk_type_unknown": "We do not know this type of disk.",
    "performance_unknown": "The IOPS or the throughput of the disk is not in the file.",
    "too_many_servers": "More servers use this disk than one EBS volume can serve.",
    "edition_unknown": "We do not know this edition of SQL Server.",
    "storage_unknown": "The size of its storage is not in the file.",
    "temporary_copy": (
        "It is the temporary copy that Google makes to change the version of a database."
    ),
    "no_instances": "The cluster has no instances at the moment.",
    "application_change": (
        "Spanner has no direct match on AWS, so a move changes the application. Amazon Aurora and"
        " Amazon DynamoDB are the first services to look at."
    ),
    "too_large": "We found no AWS size that is large enough.",
    "too_fast": "The disk is faster than one EBS volume of its size can be.",
    "no_objects": "It holds nothing that we can price on S3.",
    "class_not_mapped": (
        "It has a storage class or a kind of location that we do not match with S3."
    ),
    "not_priced": "We have no AWS price for what would replace it.",
    "created_after_the_month_began": (
        "It was created after the month of the bill began, so the bill has no full month of it."
    ),
    "changed_since_the_bill": (
        "Last month's bill is for another type, or for much more than it is today, so the two"
        " cannot be compared."
    ),
    "discount_not_final": (
        "The file was made in the first five days of a month. Google can still add its sustained"
        " use discount for the month before."
    ),
    "no_cost": "The file does not have its cost of last month, or the cost is not above zero.",
    "bill_incomplete": "The bill does not have the whole month.",
    "two_bills": "Two billing accounts paid for it last month, so its cost is not in one place.",
    "commitment_fee_missing": (
        "A commitment covers it, but the bill does not show the fee that belongs to it. So it"
        " looks cheaper than it is."
    ),
    "price_far_below_cost": (
        "The AWS price is less than 20 percent of today's cost, so that cost seems to be for more"
        " than we price."
    ),
    "zone_copies": (
        "The disk keeps a copy in a second zone. An EBS volume keeps its copies in one zone."
    ),
    "storage_pool": "The disk is in a storage pool, and Google bills the pool and not the disk.",
    "second_region": "It keeps a copy in another region. The AWS price has no second copy.",
}
OTHER_REASON = "It is not compared, for a reason that this report cannot name."

NOTE = {
    "commitment_fee_spread": (
        "A commitment covers it. Its cost today has a share of the commitment fee, which we worked"
        " out."
    ),
    "discount_spread": (
        "Google gave a discount for several resources together. Its cost today has a share of it."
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
    "no_disk_in_file": (
        "The file has no disk of this server, so its boot disk is in no AWS price here."
    ),
    "shared_core": (
        "It may use only a part of a vCPU all the time. We matched that part, not the vCPUs that it"
        " shows."
    ),
    "spot_at_on_demand_price": "It is a Spot server. An AWS price here is never a Spot price.",
    "local_ssd_not_priced": "It has Local SSD, which is not in the AWS price.",
    "kubernetes_node": (
        "It is a node of Google Kubernetes Engine. It keeps its size, because containers can"
        " reserve more than they use. The fee for the cluster is not compared."
    ),
    "managed_group": (
        "It belongs to a managed instance group, which can add and remove servers. The match is an"
        " Auto Scaling group, which costs nothing extra."
    ),
    "new_licence_cost": (
        "Google bills no Windows licence for it. The AWS price includes one, which is a new cost."
    ),
    "os_licence_not_priced": "The licence of Red Hat or SUSE is not in the AWS price.",
    "database_licence_not_priced": "The licence of SQL Server is not in the AWS price.",
    "os_unknown": "Its operating system is not known. An AWS price is for Linux.",
    "no_savings_plan_price": "We have no Savings Plan price for it.",
    "unattached": "No server uses this disk, so it may not be needed.",
    "speed_from_size": (
        "The speed of this type of disk follows from its size. A small server can have less, so the"
        " AWS price can be too high."
    ),
    "lower_performance": (
        "Google allows it more IOPS than one gp3 volume of its size can have. We matched it with"
        " gp3 at its limit. Check whether it needs more."
    ),
    "shared_by_several_servers": (
        "Several servers use this disk. We match such a disk only with an io2 volume."
    ),
    "enterprise_plus": (
        "It is Cloud SQL Enterprise Plus. Check which of its features you use, because Amazon RDS"
        " does not match each of them."
    ),
    "old_version": (
        "Its version is old. AWS can charge extended support for it, which is not in the AWS price."
    ),
    "replica": "It is a read replica or a read pool, and is priced like an instance of its own.",
    "check_sql_server": (
        "The AWS price is for the same edition of SQL Server with its licence. Check that Amazon"
        " RDS has the features that you use."
    ),
    "storage_above_limit": (
        "It has more than 16 TiB of storage. That is the largest size in the AWS price list."
    ),
    "performance_not_included": (
        "It is faster in Google Cloud than the AWS price includes: 3,000 IOPS and 125 MiB/s, or "
        "12,000 IOPS and 500 MiB/s for PostgreSQL and MySQL with at least 400 GiB. So the AWS "
        "price can be too low."
    ),
    "check_alloydb_features": (
        "The match is Aurora PostgreSQL. Check whether you use the columnar engine or the AI"
        " features of AlloyDB, which have no equal there."
    ),
    "some_instances_stopped": "Some of its instances are stopped. They are not in the AWS price.",
    "minimum_object_size": (
        "S3 bills each object in some of its cheaper classes as at least 128 KB. With many small"
        " objects the AWS price is too low."
    ),
    "archive_can_be_cheaper": (
        "It has Archive storage. S3 also has cheaper classes for it, if waiting hours for a file is"
        " fine."
    ),
}
OTHER_NOTE = "There is more to know about this item, which this report cannot name."

NO_SAVING = {
    "no_bill": "The file has no bill, so there is no cost of today to compare with.",
    "bill_without_resources": (
        "The bill has only totals and no cost of single resources. That needs the detailed billing"
        " export in Google Cloud."
    ),
    "bill_incomplete": (
        "The bill does not have the whole month. Run the script again when the export has a full"
        " month."
    ),
    "nothing_compared": "Nothing in the file can be compared.",
    "no_usd": "At least one bill has no rate to USD, and we make up no exchange rate.",
    "share_too_small": (
        "Less than 80 percent of the Google Cloud amounts that we analysed can be compared."
        " Commitment fees that we cannot give to a resource count as not compared. The sum of a"
        " few items would look like the saving of the whole move."
    ),
}
OTHER_NO_SAVING = "This report cannot name the reason."

# Parts of the bill that are not in today's cost.
BESIDE = {
    "one_time_credits": "one-time credits, such as those of a free trial",
    "tax": "tax",
    "earlier_month": "use and corrections of earlier months",
    "adjustment": "adjustments by Google",
    "rounding": "rounding by Google",
    "other": "other entries of the bill",
}
OTHER_BESIDE = "something that this report cannot name"

# Parts of today's cost that belong to no item and to no service.
OTHER_COST = {
    "commitment_fees_unused": "Fees of commitments that seem unused",
    "commitment_fees_not_assigned": "Fees of commitments that we cannot give to a resource",
    "discounts_not_assigned": "Discounts that we cannot give to a resource",
    "no_price_item": "Costs for which the bill does not say what they are",
}
OTHER_OTHER_COST = "Other costs that this report cannot name"

COMMITMENTS = (
    "You have {count} for machines or licences. Google bills a commitment until it ends, also after"
    " a move to AWS."
)
COMMITMENTS_AND_SAVING = "The saving does not take that off."  # only when there is a saving
SPEND_BASED_COMMITMENTS = (
    "The bill also has fees of spend-based commitments. You pay them until they end too, but the"
    " file does not have the date. You find it in the Google Cloud console."
)
COMMITMENT = {
    "machine": "Machines",
    "licence": "Licences",
    "unknown": "Type not known",
}
OTHER_COMMITMENT = "Type not known"

COUNTED = (
    "We know these resources only from the bill, so we compare nothing here. Their cost is in the"
    " part that is not analysed."
)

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
    "requests": "Requests to storage, reading from colder storage classes, and early deletion",
    "encryption_keys": "Encryption keys and their use",
    "changes_during_the_move": "Data that changes during the move and is sent again",
    "tools_and_downtime": "Tools, tests, downtime and the time of your people",
    "licences": (
        "Software licences, apart from Windows on servers and SQL Server on Amazon RDS, and"
        " subscriptions of a marketplace"
    ),
    "both_sides_at_the_same_time": (
        "The time in which Google Cloud and AWS both run and both cost money"
    ),
    "data_out_of_google": "What Google charges for sending your data out of Google Cloud",
}
OTHER_NOT_PRICED = "Something else that this report cannot name"

# Parts that could not be read, or only in part.
UNREAD = {
    "servers": "servers",
    "managed_groups": "managed instance groups",
    "kubernetes": "which servers are Kubernetes nodes",
    "disks": "disks",
    "sql_instances": "Cloud SQL",
    "alloydb": "AlloyDB",
    "spanner_instances": "Spanner",
    "buckets": "buckets",
    "commitments": "commitments",
    "node_groups": "sole-tenant nodes",
    "sizes": "vCPU and memory of the machine types",
    "usage": "CPU and memory use",
    "storage_used": "how much is stored",
    "billing_account": "the billing account",
}
OTHER_UNREAD = "another part"

WARNING = {
    "month_incomplete": (
        "The bill has no costs for the first or the last day of the month, so today's cost can be"
        " too low. This is normal for a billing export that was switched on during the month."
    ),
    "month_not_final": (
        "The file was made in the first five days of a month. Google can still have changed the"
        " costs of the month before."
    ),
    "unknown_credit": (
        "The bill has a kind of credit that we do not know. We took it off, so today's cost can be"
        " too low."
    ),
    "no_usd": "The bill has no rate to USD, so there is no comparison with AWS prices in USD.",
    "late_costs_missing": (
        "The billing export is too large to read in full, so only its newest part was read. A few"
        " costs that Google added late can be missing, and today's cost can be too low. Compare the"
        " total with the invoice."
    ),
    "small_costs_merged": (
        "The file had no room for each small cost, so some are in the cost of their service and not"
        " of their resource. The total is right, but today's cost of some servers and databases can"
        " be a little too low."
    ),
}
OTHER_WARNING = "There is a warning about the costs that this report cannot name."

COST_STATUS = {
    "available": "The cost was read.",
    "standard_only": (
        "Only the total and the cost of each service were read. The detailed billing export, which"
        " has the cost of single resources, is missing or has nothing for the month."
    ),
    "no_export": (
        "The script found no billing export. It is not switched on, or the person who ran the"
        " script may not see it."
    ),
    "no_data": "The billing export has nothing for the last full month.",
    "denied": "The person who ran the script may not read the billing export.",
    "not_asked": (
        "The bill was not read: its export is too large, or the person who ran the script did not"
        " agree to queries of more than 1 TiB."
    ),
    "error": "The script could not read the bill, or the bill does not fit into the file.",
}
OTHER_COST_STATUS = "The cost is not known."

OTHER_PROJECTS = (
    "The bill also has costs of projects that are not in this file. They are in no figure here."
)

MOVE_UNAVAILABLE = {
    "prices_unavailable": (
        "We have no current AWS prices for the target Region. Run the script and upload its new"
        " file to try again."
    ),
    "no_resources": "The file has no server, disk, database or bucket.",
    "calculation_failed": (
        "Something went wrong on our side. Run the script and upload its new file to try again."
    ),
}
OTHER_MOVE_UNAVAILABLE = "This report cannot name the reason."

# The calculation has "normal" and "low".
CONFIDENCE = {"high": "High", "medium": "Medium", "normal": "Normal", "low": "Low"}
OTHER_CONFIDENCE = "Not known"
