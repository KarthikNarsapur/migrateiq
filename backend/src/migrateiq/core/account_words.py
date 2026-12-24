"""The words for the codes in an AWS account assessment, for its reports. Pure data.

The page says the same (frontend/src/components/awsWords.ts and AwsResultsView.tsx). Tests compare
the two, and check that every code of the calculation is here.
"""

from __future__ import annotations

SAVINGS_UNAVAILABLE = {
    "prices_unavailable": (
        "We have no current AWS prices for these Regions, so we show no figures. Run the script "
        "and upload its new file to try again."
    ),
    "no_resources": "The file has none of the resources that we analyse in a known Region.",
    "calculation_failed": (
        "Something went wrong on our side. Run the script and upload its new file to try again."
    ),
    "result_too_large": "This account has more suggestions than the result can hold.",
    "older_result": (
        "This assessment was made before MigrateIQ could suggest savings. Run the script and "
        "upload its new file to get them."
    ),
}

MOVE_UNAVAILABLE = {
    "prices_unavailable": (
        "We have no current AWS prices for these Regions, so we show no figures. Run the script "
        "and upload its new file to try again."
    ),
    "nothing_to_move": "The Regions that move have none of the resources that we compare.",
    "calculation_failed": (
        "Something went wrong on our side. Run the script and upload its new file to try again."
    ),
    "result_too_large": "This account has more to compare than the result can hold.",
    "stored_move_not_valid": (
        "We can no longer use the move you chose, for example because its Region is not offered "
        "any more. Run the script and upload its new file to try again."
    ),
}

KIND = {
    "smaller_size": "Smaller size",
    "newer_generation": "Newer type",
    "graviton": "AWS Graviton (ARM) type",
    "gp2_to_gp3": "gp2 disk to gp3",
    "unattached_volume": "Disk that no server uses",
    "disks_of_a_stopped_server": "Disks of a stopped server",
    "s3_infrequent_access": "Cheaper S3 storage class",
    "savings_plan": "Savings Plan",
    "reserved_database": "Reserved database",
    "load_balancer_without_traffic": "Load balancer without traffic",
    "nat_gateway_without_traffic": "NAT gateway without traffic",
    "unattached_address": "Elastic IP address that nothing uses",
    "address_of_a_stopped_server": "Elastic IP address of a stopped server",
    "snapshots_of_deleted_disks": "Old snapshots of deleted disks",
    "efs_infrequent_access": "Cheaper EFS storage class",
}

KIND_REASON = {
    "smaller_size": (
        "It uses less than it has. Check the disk and network limits: they can be lower."
    ),
    "newer_generation": (
        "A newer type costs less. Check the disk and network limits: they can be lower."
    ),
    "graviton": (
        "Graviton types cost less. Test your software on ARM first. Check the disk and network "
        "limits: they can be lower."
    ),
    "gp2_to_gp3": "gp3 gives the same speed for less. You can change it while the disk is in use.",
    "unattached_volume": (
        "No server uses this disk. Delete it if nobody needs its data. A snapshot that you keep "
        "has its own cost, which is not taken off here."
    ),
    "disks_of_a_stopped_server": (
        "The server is stopped, but its disks still cost money. Delete both if nobody needs them."
        " A snapshot that you keep has its own cost, which is not taken off here."
    ),
    "s3_infrequent_access": (
        "Only for data that is read less than once a month. We do not know how often yours is "
        "read. Reading it and moving it cost extra."
    ),
    "savings_plan": (
        "Servers cost less when you commit to an amount per hour. This covers about 80% of what "
        "runs all the time. You pay for the whole term, also when nothing uses it."
    ),
    "reserved_database": (
        "Databases that always run cost less when you reserve them. This covers about 80% of what"
        " runs all the time. You pay for the whole term, also when nothing uses it."
    ),
    "load_balancer_without_traffic": (
        "It had no traffic for 14 days. Check that nobody needs it, then delete it. The "
        "saving is its hourly price only."
    ),
    "nat_gateway_without_traffic": (
        "It had no traffic for 14 days. Check that nobody needs it, then delete it. The "
        "saving is its hourly price only."
    ),
    "unattached_address": (
        "It is attached to nothing, but it costs money every hour. Release it if nobody needs "
        "it. You cannot count on getting the same address back."
    ),
    "address_of_a_stopped_server": (
        "The server is stopped, but its address still costs money. Release it if nobody needs "
        "it. You cannot count on getting the same address back."
    ),
    "snapshots_of_deleted_disks": (
        "They are older than 90 days and their disks are gone. They can be the only copy of "
        "that data, so check each one before you delete it."
    ),
    "efs_infrequent_access": (
        "Only for files that are rarely read. We do not know how often yours are read. "
        "Reading and moving them costs extra."
    ),
}

SUGGESTION_NOTE = {
    "too_small_for_the_highest_peak": (
        "The new size is too small for the highest peak. Work such as a nightly job would take "
        "longer."
    ),
    "memory_not_reduced": (
        "The memory stays the same, because its use was not measured or it is needed."
    ),
    "half_core_vcpus": "A vCPU of the new type is half a processor core, not a full one.",
    "needs_todays_discount": "This saves only if today's discount also applies to the new type.",
    "hours_not_known": (
        "We do not know how long it ran in the month, so its cost here can be too high."
    ),
    "hours_shared": (
        "The bill adds up the hours of several servers that ran part of the time, so each saving "
        "is an estimate."
    ),
    "existing_plan_may_already_pay": (
        "You have a Savings Plan that is not used up. It may already pay for this."
    ),
    "an_existing_plan_may_move_to_another_server": (
        "With the new type, your Savings Plan may pay for other servers, where it can save less. "
        "Your total cost can then fall by less than shown."
    ),
    "instead_of_1_year": "This replaces the 1-year commitment. Never add the two.",
    "a_new_server_may_use_the_plan": (
        "A server that has no cost in the bill may use the plan first. We do not know what it "
        "costs today."
    ),
    "a_server_with_a_commitment_may_use_the_plan": (
        "Another commitment may pay for only a part of a server. The rest may use this plan "
        "first, and we do not know what it costs."
    ),
    "at_list_price_because_the_bill_has_no_full_month": (
        "The bill does not have a full month of this, so today and after are AWS list prices."
    ),
    "its_public_addresses_are_freed_too": (
        "Its public IP addresses are freed too. That saving is not in this figure."
    ),
    "at_most": ("This is the most that it can save. The real saving can be much smaller."),
    "aws_only_estimates_its_traffic": (
        "AWS only estimates the traffic of this kind, so it can still be in use."
    ),
    "at_list_price_because_the_bill_has_an_unexpected_price": (
        "The price in your bill is not what we expect, so today and after are AWS list prices."
    ),
}

NO_PLAN = {
    "commitments_not_read": (
        "Your Savings Plans and Reserved Instances could not be read in every Region."
    ),
    "an_existing_plan_is_not_used_up": "You have a Savings Plan that is not used up yet.",
    "no_server_with_on_demand_cost": "No server has an on-demand cost that we can price.",
    "no_server_ran_all_month": "No server ran for the whole month.",
    "existing_commitments_cover_unknown_hours": (
        "The bill does not say which hours your existing commitments already pay for."
    ),
    "a_server_that_is_not_in_the_bill_may_use_the_plan": (
        "A server that has no cost in the bill may use a plan first, so we show the plan as an "
        "option only."
    ),
    "a_server_that_a_commitment_may_cover_may_use_the_plan": (
        "Another commitment may pay for only a part of a server. The rest may use a plan first, "
        "and we do not know its price, so we show the plan as an option only."
    ),
    "a_plan_would_not_be_cheaper": "A plan would cost as much as today, or more.",
}

SKIPPED = {
    "not_priced_or_not_in_the_bill": "It has no price, or no cost in the bill.",
    "no_list_price": (
        "We have no AWS list price for it, for example because of its software licence."
    ),
    "a_commitment_may_already_pay": "A Savings Plan or reservation may already pay for it.",
    "spot": "It runs at a Spot price, which changes all the time.",
    "scheduled_or_capacity_block": "It runs in reserved time slots, which we do not compare.",
    "dedicated_hardware": "It runs on dedicated hardware, which we do not compare.",
    "special_hardware": (
        "It has special hardware, such as local disks or a GPU, which we do not compare."
    ),
    "not_enough_traffic_history": (
        "It is too new, or there is too little traffic data, to say whether it is used."
    ),
    "not_enough_cpu_history": (
        "There is less than one week of CPU data. A newer type can still be suggested."
    ),
    "hours_it_ran_last_month_not_known": (
        "We do not know how long it ran in the month. Its changes are only under the options, not"
        " in the total."
    ),
    "not_shown_to_run_all_the_time_so_no_reservation": (
        "It does not seem to run all the time, so we suggest no reservation."
    ),
    "no_reservation_is_sold": (
        "We found no reservation for it: AWS sells none, or we have no price."
    ),
    "a_reservation_would_not_be_cheaper": "A reservation would cost as much as today, or more.",
}

UNMATCHED = {
    "other_service": "Services that we do not analyse",
    "unknown_usage": "Usage that we do not analyse, such as requests",
    "checked_only_for_what_is_not_used": (
        "Load balancers, NAT gateways, public IP addresses, snapshots and EFS: we only look for a "
        "few savings, such as what seems unused"
    ),
    "data_transfer_to_the_internet": "Data transfer to the internet",
    "data_transfer_to_other_regions": "Data transfer to other Regions",
    "data_transfer_between_zones": "Data transfer between zones",
    "commitment_fee": "The unused part of your commitments",
    "no_resource": "Things that were deleted, stopped or restarted, or that could not be read",
    "cannot_split": "Costs that we cannot divide between your resources",
}

LIMIT = {
    "estimated_from_list_prices": "The figures come from AWS list prices, not from your bill.",
    "shared_commitments_not_visible": (
        "Savings Plans and reservations that another account shares with you are not in the file."
    ),
    "discounts_not_in_the_costs": (
        "Your bill has discounts that these costs do not include. The real saving can be smaller."
    ),
    "bill_changed_while_it_was_read": (
        "AWS changed the bill while the script read it, so some amounts may not fit together."
    ),
    "how_servers_were_paid_for_is_not_known": (
        "The bill does not say how your servers were paid for. We estimate it from the price."
    ),
    "commitments_not_read_so_none_is_suggested_and_savings_may_be_too_high": (
        "Some Savings Plans and reservations could not be read. We suggest no new ones there, and"
        " the savings can be too high."
    ),
    "monthly_totals_do_not_show_the_hours_of_use": (
        "The bill has totals for the month. It does not show at which hours things ran."
    ),
    "hours_of_part_time_servers_of_one_type_are_shared_out": (
        "Some servers of the same type ran part of the month. The bill has their hours together, "
        "so we divide them."
    ),
    "a_new_resource_may_have_replaced_a_deleted_one": (
        "Something new can have the cost of something that you deleted last month."
    ),
    "savings_assume_the_new_type_gets_the_same_discount": (
        "We assume that the new types get the same discount as today."
    ),
    "some_servers_have_no_cost_in_the_bill": (
        "Some servers are new and not in the bill yet. Their cost and savings are not in these "
        "figures."
    ),
    "a_savings_plan_up_to_2_percent_unused_counts_as_used_up": (
        "A Savings Plan with up to 2% unused counts as fully used."
    ),
    "some_disks_or_databases_have_no_full_month_in_the_bill": (
        "The bill does not have a full month of some disks or databases, for example because they"
        " are new. Today's cost here is too low for them."
    ),
}

SERVICE = {
    "servers": "Servers (EC2)",
    "disks": "Disks (EBS)",
    "databases": "Databases (RDS and Aurora)",
    "buckets": "Buckets (S3)",
    "load_balancers": "Load balancers",
    "nat_gateways": "NAT gateways",
    "addresses": "Public IPv4 addresses",
    "snapshots": "Snapshots (EBS)",
    "file_systems": "File systems (EFS)",
    "data_transfer": "Data transfer",
}

ESTIMATE_NOTE = {
    "discount_may_not_move": (
        "This can be too low: a Savings Plan or reservation that lowers your cost today may not "
        "move."
    ),
    "unknown_discount_may_not_move": (
        "This can be too low: you pay less than the list price today, and that discount may not "
        "move."
    ),
    "commitments_unread": (
        "This can be too low: some Savings Plans and reservations could not be read, and they may"
        " not move."
    ),
}

# Why there is no estimate for the move as a whole.
ESTIMATE_UNAVAILABLE = {
    "no_bill": "There is no bill in the file.",
    "no_real_cost": "The bill has no cost for what we compare.",
    "share_too_small": "Most of your cost today has no estimate.",
}

ESTIMATE_GAP = {
    "no_bill": "There is no bill in the file.",
    "part_unread": "The script could not read everything in this Region.",
    "no_real_cost": "The bill has no cost for it.",
    "nothing_to_compare": "Nothing here has a price in both Regions.",
    "size_unknown": "The size of something without a price is not known.",
    "share_too_small": "Too little of it has a price in both Regions.",
    "bill_far_from_list": "The bill is too different from the list prices of the same things.",
    "all_stopped": "All of it is stopped, so the machines cost nothing on either side.",
}

NOT_PRICED = {
    "today_not_priced": "We have no price for it in its Region today.",
    "target_not_priced": (
        "We have no price for it in the target Region. It may still be sold there."
    ),
    "not_offered": "The target Region does not offer it.",
    "spot": "It runs at a Spot price, which changes all the time.",
    "other_lifecycle": "It runs in reserved time slots, which we do not price.",
    "tenancy": "It runs on dedicated hardware, which we do not price.",
    "serverless": "Its cost depends on use (serverless), which we do not price.",
    "size_unknown": "Its size is not known.",
    "not_measured": "AWS gave no size for it. It may be empty.",
    "cluster_not_in_file": "Its database cluster is not in the file.",
}

ITEM_NOTE = {
    "stopped": "It is stopped, so there is no cost for the machine itself.",
    "deleted": "It is being deleted, so it has no cost.",
    "empty": "It is empty, so it has no cost.",
    "priced_with_cluster": "Its price is counted with its cluster.",
    "requests_not_included": "The price does not include the charge for each read and write.",
    "performance_not_included": "The price does not include the extra speed that you pay for.",
    "cluster_not_in_file": (
        "The price does not include its storage, because its cluster is not in the file."
    ),
    "dearest_kind": (
        "The bill does not say which kind it is, so we use the highest price of the kinds "
        "that it can be."
    ),
}

BLOCKER = {
    "server_type": "Server type",
    "database_class": "Database class",
    "disk_type": "Disk type",
    "database_storage": "Database storage",
    "storage_class": "S3 storage class",
}

BLOCKER_NOTE = {
    "engine_version_not_checked": (
        "We did not check your database version. An old one may need an upgrade first."
    ),
}

SYSTEM = {
    "RunInstances": "Linux",
    "RunInstances:0002": "Windows",
    "RunInstances:0010": "Red Hat Enterprise Linux",
    "RunInstances:000g": "SUSE Linux",
}

DEPLOYMENT = {
    "single": "one zone",
    "multi": "Multi-AZ",
    "cluster": "Multi-AZ cluster",
    "io_optimized": "Aurora I/O-Optimized",
}

PLAN = {
    "Compute": "Compute Savings Plan",
    "EC2Instance": "EC2 Instance Savings Plan",
    "SageMaker": "SageMaker Savings Plan",
}

LEFT_OUT = {
    "not_in_file": "the file has nothing about this Region",
    "no_prices": "we have no AWS prices for this Region",
}

BILL_WARNING = {
    "servers_by_payment_exceeds_lines": (
        "Two parts of the bill do not agree on the cost of your servers, so figures from the bill"
        " can be wrong by some amount."
    ),
}

COMMITMENT = {
    "savings_plan": "Savings Plan",
    "reserved_server": "Reserved server",
    "reserved_database": "Reserved database",
}

TIED_TO = {
    "region": "It works only in its own Region.",
    "account": (
        "It stays with the old account. In one AWS organisation it can still help the new "
        "account, if sharing is on."
    ),
}

NOT_INCLUDED = {
    "snapshots_and_images": (
        "Snapshots, backups and machine images, and the temporary copies that a move makes"
    ),
    "network_components": (
        "Load balancers, NAT gateways, public IP addresses, VPN and Direct Connect"
    ),
    "data_transfer_at_the_target": (
        "Data transfer after the move: to the internet, between zones and to other Regions"
    ),
    "requests": "S3 and disk requests, reading from archive storage, and early deletion",
    "encryption_keys": "Encryption keys, and copying data that is encrypted with them",
    "changes_during_the_move": "Data that changes during the move and is sent again",
    "tools_and_downtime": "Tools, tests, downtime and the time of your people",
    "licences": (
        "Software licences and AWS Marketplace subscriptions, which can belong to one account"
    ),
    "backups_and_temporary_copies": "Backups, and the temporary copies that a move makes",
    "other_network_components": "VPN, Direct Connect and other network services",
    "transfer_to_other_regions": "Data transfer after the move to other Regions",
    "transfer_between_zones": "Data transfer between zones, when the copy goes to another zone",
    "object_copy_requests": "The requests that copy each S3 object",
    "shared_snapshots": "Snapshots that you share with the other account",
    "encryption_again": "Encrypting data again with the keys of the other account",
}

CONFIDENCE = {
    "high": "High",
    "medium": "Medium",
    "low": "Low",
}

PART_TEXT = {
    "servers": "servers",
    "disks": "disks",
    "cpu": "CPU use",
    "memory": "memory use",
    "databases": "databases",
    "buckets": "buckets",
    "commitments": "Savings Plans and Reserved Instances",
    "load_balancers": "load balancers",
    "nat_gateways": "NAT gateways",
    "addresses": "Elastic IP addresses",
    "snapshots": "snapshots",
    "file_systems": "file systems (EFS)",
    "traffic": "traffic of load balancers and NAT gateways",
}

NO_COST = {
    "not_enabled": (
        "Cost Explorer was never opened in this account. Open it once in the AWS console, give "
        "AWS a few days to prepare the data, then run the script again."
    ),
    "denied": (
        "The sign-in that ran the script may not see costs. Ask your AWS administrator for access"
        " to billing information and the permission ce:GetCostAndUsage, then run the script "
        "again."
    ),
    "no_data": (
        "Cost Explorer had no costs for the last full month. If the account is new, run the "
        "script again next month."
    ),
    "error": "The script could not read the costs. Run it again to try once more.",
}

CHECK_ENGINE = "Check that your database version supports the new class."

# One, and several.
RESOURCE = {
    "server": ("server", "servers"),
    "disk": ("disk", "disks"),
    "database": ("database", "databases"),
    "bucket": ("bucket", "buckets"),
    "load_balancer": ("load balancer", "load balancers"),
    "nat_gateway": ("NAT gateway", "NAT gateways"),
    "address": ("Elastic IP address", "Elastic IP addresses"),
    "snapshots_of_a_region": ("Region with snapshots", "Regions with snapshots"),
    # The bill has these by kind of cost, not one by one.
    "load_balancers": ("kind of load balancer cost", "kinds of load balancer cost"),
    "nat_gateways": ("kind of NAT gateway cost", "kinds of NAT gateway cost"),
    "addresses": ("kind of IP address cost", "kinds of IP address cost"),
    "snapshots": ("kind of snapshot cost", "kinds of snapshot cost"),
    "file_systems": ("kind of file system cost", "kinds of file system cost"),
    "data_transfer": ("kind of data transfer cost", "kinds of data transfer cost"),
    "file_system": ("file system", "file systems"),
    "database_class": ("group of databases of one class", "groups of databases of one class"),
    "servers": ("server", "servers"),
    "disks": ("disk", "disks"),
    "databases": ("database", "databases"),
    "buckets": ("bucket", "buckets"),
}

# These come from the customer's file, so one that is not known is possible.
OTHER_SYSTEM = "another operating system or licence"
OTHER_DEPLOYMENT = "another setup"
OTHER_PLAN = "Other Savings Plan"
