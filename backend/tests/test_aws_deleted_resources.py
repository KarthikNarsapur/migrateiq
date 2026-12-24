"""The whole result when all that cost money in the billed month is gone, and what is there now was
made after it: two stopped servers with a disk each. Everything here is made up."""

from __future__ import annotations

import json
from typing import Any

import pytest

from aws_cost_helpers import DOCUMENT, EC2, GIB, OTHER, S3, ec2, flat, price_file
from migrateiq.core.aws_inventory import AwsInventory, parse_aws_inventory
from migrateiq.services.aws_advice import advice
from migrateiq.services.validation import MoveRequest

IRELAND, SINGAPORE, OREGON, CANADA = "eu-west-1", "ap-southeast-1", "us-west-2", "ca-central-1"
RATES = {  # t3.large an hour, gp3 and S3 Standard a GB-month
    IRELAND: ("0.09", "0.088", "0.023"),
    SINGAPORE: ("0.11", "0.096", "0.025"),
    OREGON: ("0.08", "0.08", "0.023"),
    CANADA: ("0.1", "0.099", "0.026"),
}


def prices(region: str) -> Any:
    server, disk, bucket = RATES[region]
    return price_file(
        region,
        document={
            "ec2": {"t3.large": ec2("2 8 x86_64 yes", server)},
            "databases": DOCUMENT["databases"],
            "units": {
                **DOCUMENT["units"],
                "disk": {
                    "gp3_gb_month": flat(disk),
                    "gp3_iops_month": flat("0.0055"),
                    "gp3_mibps_month": flat("0.044"),
                },
                "database": {},
                "bucket": {"TimedStorage-ByteHrs": flat(bucket)},
                "transfer": {
                    to: flat("0.02" if region != SINGAPORE else "0.09")
                    for to in RATES
                    if to != region
                },
            },
        },
    )


def cost(region: str, service: str, usage_type: str, amount: str, usage: str) -> dict[str, str]:
    return {
        "region": region,
        "service": service,
        "usage_type": usage_type,
        "amortized": amount,
        "net_amortized": amount,
        "usage": usage,
    }


def inventory_file(version: int) -> AwsInventory:
    created = ("2026-09-14T09:00:00Z", "2026-09-16T09:00:00Z")
    document = {
        "format": "migrateiq-aws-inventory",
        "version": version,
        "collector_version": "1.1.0" if version == 2 else "1.0.0",
        "label": "Test",
        "collected_at": "2026-09-18T12:00:00Z",
        "regions": [{"region": one, "unread": []} for one in sorted(RATES)],
        "servers": [
            {
                "id": f"i-{number:017x}",
                "name": f"server-{number}",
                "region": IRELAND,
                "state": "stopped",
                "type": "t3.large",
                "platform": "Linux/UNIX",
                "operation": "RunInstances",
                "tenancy": "default",
                "lifecycle": "on-demand",
                "launched_at": "2026-09-18T08:00:00Z",  # started again since it was made
                "cpu": None,
                "memory": None,
            }
            for number in (1, 2)
        ],
        "disks": [
            {
                "id": f"vol-{number:017x}",
                "region": IRELAND,
                "type": "gp3",
                "size_gib": 50,
                "iops": 3000,
                "throughput_mibps": 125,
                "state": "in-use",
                "attached_to": [f"i-{number:017x}"],
            }
            | ({"created_at": created[number - 1]} if version == 2 else {})
            for number in (1, 2)
        ],
        "databases": [],
        "buckets": [
            {
                "name": name,
                "region": region,
                "storage": [{"class": "StandardStorage", "size_bytes": size}],
                "objects": 3,
            }
            for name, region, size in (
                ("files", IRELAND, GIB * 2 // 5),
                ("copies", SINGAPORE, GIB * 3 // 250),
                ("logs", OREGON, GIB * 3 // 250),
            )
        ],
        "commitments": [],
        "cost": {
            "status": "available",
            "month": "2026-08",
            "currency": "USD",
            "lines": [
                cost(IRELAND, EC2, "EU-BoxUsage:t3.large", "10.8", "120"),
                cost(IRELAND, OTHER, "EU-EBS:VolumeUsage.gp3", "1.1", "12.5"),
                cost(SINGAPORE, OTHER, "APS1-EBS:VolumeUsage.gp3", "3.96", "41.25"),
                cost(IRELAND, OTHER, "EU-EBS:SnapshotUsage", "0.8", "16"),
                cost(
                    IRELAND,
                    "Amazon Virtual Private Cloud",
                    "EU-PublicIPv4:InUseAddress",
                    "0.7",
                    "140",
                ),
                cost(IRELAND, S3, "EU-TimedStorage-ByteHrs", "0.0276", "1.2"),
                cost(SINGAPORE, S3, "APS1-TimedStorage-ByteHrs", "0.0003", "0.012"),
                cost(OREGON, S3, "USW2-TimedStorage-ByteHrs", "0.000276", "0.012"),
                cost("global", "Amazon Route 53", "HostedZone", "1", "2"),
            ],
            "adjustments": [{"type": "Credit", "amount": "-5"}],
            "servers_by_payment": [
                {
                    "region": IRELAND,
                    "usage_type": "EU-BoxUsage:t3.large",
                    "operation": "RunInstances",
                    "purchase": "On Demand Instances",
                    "amortized": "10.8",
                    "usage": "120",
                }
            ],
        },
    }
    found = parse_aws_inventory(json.dumps(document).encode())
    assert isinstance(found, AwsInventory), found
    return found


def result(version: int) -> dict[str, Any]:
    asked = MoveRequest(CANADA, True, 30, None)
    found = advice(inventory_file(version), asked, prices, None)
    whole: dict[str, Any] = json.loads(json.dumps(found))
    return whole


@pytest.mark.parametrize("version", [1, 2])
def test_the_savings(version: int) -> None:
    found = result(version)
    assert found["savings_unavailable"] is None
    savings = found["savings"]
    del savings["prices_as_of"]
    unmatched = savings.pop("unmatched")
    assert savings == {
        "basis": "bill",
        "today": "18.39",
        "after": "18.39",
        "saving": "0.00",
        "suggestions": [],
        "suggestions_count": 0,
        "options": [
            {
                "kind": "disks_of_a_stopped_server",
                "resource": {
                    "kind": "server",
                    "region": IRELAND,
                    "id": f"i-{number:017x}",
                    "name": f"server-{number}",
                },
                "current": "stopped, disks kept",
                "proposed": "disks deleted",
                "today": "4.40",  # at list price. The bill would give 0.55.
                "after": "0.00",
                "saving": "4.40",
                "confidence": "low",
                "notes": ["at_list_price_because_the_bill_has_no_full_month"],
                "upfront": None,
                "cpu_p95": None,
                "cpu_maximum": None,
                "memory_maximum": None,
            }
            for number in (1, 2)
        ],
        "options_count": 2,
        "no_plan": "no_server_with_on_demand_cost",
        "skipped": [],
        "limits": [
            "shared_commitments_not_visible",
            "monthly_totals_do_not_show_the_hours_of_use",
            "a_new_resource_may_have_replaced_a_deleted_one",
            "savings_assume_the_new_type_gets_the_same_discount",
            "some_disks_or_databases_have_no_full_month_in_the_bill",
        ],
        "regions_not_priced": [],
    }
    gone = {
        (row["region"], row["service"]): row["amount"]
        for row in unmatched["rows"]
        if row["reason"] == "no_resource"
    }
    assert gone[IRELAND, EC2] == "10.80"
    assert gone[SINGAPORE, OTHER] == "3.96"
    # Without a date nobody knows whether a part of it was for one of the disks there now.
    assert gone.get((IRELAND, OTHER)) == ("1.10" if version == 2 else None)


@pytest.mark.parametrize("version", [1, 2])
def test_the_move(version: int) -> None:
    found = result(version)
    assert found["move_unavailable"] is None
    move = found["move"]
    assert (move["estimate"], move["estimate_unavailable"]) == (None, "share_too_small")
    assert (move["list_today"], move["list_target"]) == ("8.81", "9.91")
    names = ("list_today", "list_target", "real_today", "estimated_target", "estimate_gap")
    assert {
        (row["service"], row["region"]): tuple(row[name] for name in names)
        for row in move["services"]
    } == {
        ("servers", IRELAND): ("0.00", "0.00", "10.80", None, "all_stopped"),
        ("disks", IRELAND): ("8.80", "9.90", "1.10", None, "bill_far_from_list"),
        ("disks", SINGAPORE): (None, None, "3.96", None, "nothing_to_compare"),
        ("buckets", IRELAND): ("0.01", "0.01", "0.03", None, "bill_far_from_list"),
        ("buckets", SINGAPORE): ("0.00", "0.00", "0.00", "0.00", None),
        ("buckets", OREGON): ("0.00", "0.00", "0.00", "0.00", None),
    }
    assert move["bill"]["total"] == "18.39" and move["bill"]["not_analysed"] == "2.50"
    assert move["item_notes"] == [{"service": "servers", "note": "stopped", "count": 2}]
    assert (move["blockers"], move["not_priced"], move["commitments"]) == ([], [], [])
    assert move["both_sides"] == {"days": 30, "cost": "9.78", "not_priced": 0}
