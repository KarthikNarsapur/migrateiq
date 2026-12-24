"""collector/migrateiq_collect.py, run against moto and stubs. Never against real AWS.

moto has no Savings Plans and no cost data, so those come from stubs. A stub replaces one AWS
operation below boto3's client, so the collector's own code runs unchanged, and the request is
still checked against AWS's service model.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import stat
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import botocore.client
import botocore.session
import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError
from botocore.validate import validate_parameters
from moto import mock_aws

from migrateiq.core.aws_inventory import AwsInventory, parse_aws_inventory

SCRIPT = Path(__file__).resolve().parents[2] / "collector" / "migrateiq_collect.py"
_spec = importlib.util.spec_from_file_location("migrateiq_collect", SCRIPT)
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)

ACCOUNT = "123456789012"  # moto's account
OTHER_ACCOUNT = "9" * 12
SECRET_TEXT = f"User: arn:aws:iam::{ACCOUNT}:user/alice is not authorized to perform: x"
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
REGIONS = ["ap-south-1", "us-east-1"]
EC2 = "Amazon Elastic Compute Cloud - Compute"


def aws_error(code: str, message: str = SECRET_TEXT) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Operation")


# --- Stubs ------------------------------------------------------------------------------------


def cost_row(
    region: str, service: str, usage_type: str, cost: str, usage: str = "1", **more: str
) -> dict[str, str]:
    return {
        "REGION": region,
        "SERVICE": service,
        "USAGE_TYPE": usage_type,
        "cost": cost,
        "usage": usage,
        "OPERATION": "RunInstances",
        "PURCHASE_TYPE": "On Demand Instances",
        "RECORD_TYPE": "Usage",
        "LINKED_ACCOUNT": ACCOUNT,
        **more,
    }


COSTS = [
    cost_row("ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "9.3049000001", "200"),
    cost_row(
        "ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "3.1", "100",
        OPERATION="RunInstances:0002", PURCHASE_TYPE="Savings Plans",
        RECORD_TYPE="SavingsPlanCoveredUsage",
    ),
    cost_row("ap-south-1", EC2, "APS3-EBS:VolumeUsage.gp3", "0.000000000012", "1E-7"),
    cost_row("us-east-1", EC2, "BoxUsage", "1.5", "123456789012"),
    cost_row("us-east-1", "Amazon Elastic MapReduce", "BoxUsage:m5.xlarge", "2", "5"),
    cost_row("global", "Amazon CloudFront", "Requests-Tier1", "0.25", "7"),
    cost_row("NoRegion", "Savings Plans for AWS Compute usage", "ComputeSP:1yr", "0.4", "720"),
    cost_row("NoRegion", "AWS Support", "Credits", "-13.18", RECORD_TYPE="Credit"),
    cost_row("ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "-2", RECORD_TYPE="Credit"),
    cost_row("NoRegion", "Tax", "Tax", "1.11", RECORD_TYPE="Tax"),
    cost_row(
        "ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "-0.5",
        RECORD_TYPE="Enterprise Discount Program Discount",
    ),
    # A member of the organisation, which only a management account can see.
    cost_row("ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "999", LINKED_ACCOUNT=OTHER_ACCOUNT),
]  # fmt: skip


def matches(row: dict[str, str], expression: dict[str, Any]) -> bool:
    (kind, value), *rest = expression.items()
    assert not rest, "a Cost Explorer expression has one root"
    if kind == "And":
        assert len(value) >= 2
        return all(matches(row, one) for one in value)
    if kind == "Not":
        return not matches(row, value)
    assert kind == "Dimensions"
    assert value["Values"], "an empty list of values is not allowed"
    # As a filter, a group name such as NoRegion may match nothing.
    return row[value["Key"]] in value["Values"] and row[value["Key"]] != "NoRegion"


def cost_explorer(rows: list[dict[str, str]], page_size: int = 100) -> Callable[..., Any]:
    def answer(params: dict[str, Any], _region: str) -> dict[str, Any]:
        keys = [group["Key"] for group in params["GroupBy"]]
        assert len(keys) == 2
        assert params["Granularity"] == "MONTHLY"
        assert params["Metrics"] == ["AmortizedCost", "NetAmortizedCost", "UsageQuantity"]
        groups: dict[tuple[str, ...], list[Decimal]] = {}
        for row in rows:
            if matches(row, params["Filter"]):
                total = groups.setdefault(tuple(row[key] for key in keys), [Decimal(0), Decimal(0)])
                total[0] += Decimal(row["cost"])
                total[1] += Decimal(row["usage"])
        start = int(params.get("NextPageToken", "0"))
        page = list(groups.items())[start : start + page_size]
        answer = {
            "ResultsByTime": [
                {
                    "Groups": [
                        {
                            "Keys": list(names),
                            "Metrics": {
                                "AmortizedCost": {"Amount": str(cost), "Unit": "USD"},
                                "NetAmortizedCost": {"Amount": str(cost), "Unit": "USD"},
                                "UsageQuantity": {"Amount": str(usage), "Unit": "N/A"},
                            },
                        }
                        for names, (cost, usage) in page
                    ]
                }
            ]
        }
        if start + page_size < len(groups):
            answer["NextPageToken"] = str(start + page_size)
        return answer

    return answer


def savings_plans(params: dict[str, Any], _region: str) -> dict[str, Any]:
    assert params["states"] == ["active"]
    plan = {
        "savingsPlanId": "sp-1",
        "savingsPlanArn": f"arn:aws:savingsplans::{ACCOUNT}:savingsplan/sp-1",
        "savingsPlanType": "Compute",
        "paymentOption": "No Upfront",
        "commitment": "0.05000000",
        "start": "2026-01-01T00:00:00.000Z",
        "end": "2099-01-01T00:00:00.000Z",
        "region": "",
    }
    if "nextToken" not in params:
        return {"savingsPlans": [plan], "nextToken": "more"}
    ended = {**plan, "end": "2020-01-01T00:00:00.000Z"}
    local = {**plan, "savingsPlanType": "EC2Instance", "region": "ap-south-1"}
    return {"savingsPlans": [ended, local], "nextToken": ""}


Stub = Callable[[dict[str, Any], str], Any]
# An account with nothing in it. The `estate` fixture takes these away.
EMPTY: dict[str, Stub] = {
    "DescribeInstances": lambda *_: {"Reservations": []},
    "DescribeVolumes": lambda *_: {"Volumes": []},
    "DescribeReservedInstances": lambda *_: {"ReservedInstances": []},
    "DescribeDBInstances": lambda *_: {"DBInstances": []},
    "DescribeDBClusters": lambda *_: {"DBClusters": []},
    "DescribeReservedDBInstances": lambda *_: {"ReservedDBInstances": []},
    "ListBuckets": lambda *_: {"Buckets": []},
}


def no_balancers(params: dict[str, Any], _region: str) -> dict[str, Any]:
    return {"LoadBalancers": [], "LoadBalancerDescriptions": []}


# moto has thousands of snapshots of its own, so the `estate` fixture has stubs for these.
EMPTY_NETWORK: dict[str, Stub] = {
    "DescribeLoadBalancers": no_balancers,
    "DescribeNatGateways": lambda *_: {"NatGateways": []},
    "DescribeAddresses": lambda *_: {"Addresses": []},
    "DescribeSnapshots": lambda *_: {"Snapshots": []},
    "DescribeFileSystems": lambda *_: {"FileSystems": []},
}
LONG_AGO = NOW - timedelta(days=400)
IP = "203.0.113.7"


def one_region(answer: dict[str, Any], empty: dict[str, Any]) -> Stub:
    return lambda _params, region: answer if region == "ap-south-1" else empty


def balancers(params: dict[str, Any], region: str) -> dict[str, Any]:
    """The same operation in two services. Two pages in the newer one."""
    if region != "ap-south-1":
        return no_balancers(params, region)
    one = {
        "LoadBalancerArn": f"arn:aws:elb:{region}:{ACCOUNT}:loadbalancer/app/web/50dc",
        "DNSName": "SECRET-web.elb.amazonaws.com",
        "LoadBalancerName": "web",
        "Scheme": "internet-facing",
        "Type": "application",
        "State": {"Code": "active", "Reason": "SECRET"},
        "CreatedTime": LONG_AGO,
    }
    net = {
        **one,
        "LoadBalancerArn": one["LoadBalancerArn"].replace("app/web", "net/idle"),
        "LoadBalancerName": "idle",
        "Scheme": "internal",
        "Type": "network",
    }
    classic = {
        "LoadBalancerName": "web",
        "DNSName": "SECRET-old.elb.amazonaws.com",
        "Scheme": "internet-facing",
        "CreatedTime": LONG_AGO,
    }
    if "Marker" in params:
        assert params["Marker"] == "two"
        return {"LoadBalancers": [net], "LoadBalancerDescriptions": []}
    return {
        "LoadBalancers": [one],
        "LoadBalancerDescriptions": [classic],
        "NextMarker": "two",
    }


def nat(number: int, **changes: Any) -> dict[str, Any]:
    return {
        "NatGatewayId": f"nat-{number:017x}",
        "State": "available",
        "ConnectivityType": "public",
        "CreateTime": LONG_AGO,
        "NatGatewayAddresses": [{"PublicIp": IP}],
        "Tags": [{"Key": "Name", "Value": "SECRET"}],
        **changes,
    }


def snapshot(number: int, **changes: Any) -> dict[str, Any]:
    return {
        "SnapshotId": f"snap-{number:017x}",
        "VolumeId": "vol-0123456789abcdef0",
        "VolumeSize": 100,
        "State": "completed",
        "StartTime": LONG_AGO + timedelta(days=number),
        "StorageTier": "standard",
        "Description": "SECRET",
        "OwnerId": ACCOUNT,
        **changes,
    }


NETWORK: dict[str, Stub] = {
    "DescribeLoadBalancers": balancers,
    "DescribeNatGateways": one_region(
        {
            "NatGateways": [
                nat(1),
                nat(2, ConnectivityType="private"),
                nat(3, State="deleted"),
                nat(4, AvailabilityMode="regional"),
            ]
        },
        {"NatGateways": []},
    ),
    "DescribeAddresses": one_region(
        {
            "Addresses": [
                {"PublicIp": IP, "AllocationId": "eipalloc-0123456789abcdef0"},
                {
                    "PublicIp": IP,
                    "AllocationId": "eipalloc-0123456789abcdef1",
                    "AssociationId": "eipassoc-0123456789abcdef1",
                    "InstanceId": "i-0123456789abcdef0",
                    "PublicIpv4Pool": "amazon",
                },
                {
                    "PublicIp": IP,
                    "AllocationId": "eipalloc-0123456789abcdef2",
                    "PublicIpv4Pool": "ipv4pool-ec2-own",
                },
            ]
        },
        {"Addresses": []},
    ),
    "DescribeSnapshots": one_region(
        {
            "Snapshots": [
                snapshot(2, StorageTier="archive", FullSnapshotSizeInBytes=1024),
                snapshot(1),
                snapshot(3, Description="Created by CreateImage(i-1) for ami-1 SECRET"),
                snapshot(4, Description="[Copied snap-1 from eu-west-1] SECRET"),
                snapshot(5, VolumeId="vol-ffffffff"),
                snapshot(1),  # again, as pages can overlap
                snapshot(8, Description="This snapshot is created by the AWS Backup service."),
                snapshot(6, State="pending"),
                snapshot(7, StartTime=NOW - timedelta(days=89)),
            ]
        },
        {"Snapshots": []},
    ),
    "DescribeFileSystems": one_region(
        {
            "FileSystems": [
                {
                    "FileSystemId": "fs-0123456789abcdef0",
                    "Name": f"shared {ACCOUNT}",
                    "CreationTime": LONG_AGO,
                    "LifeCycleState": "available",
                    "SizeInBytes": {"Value": 1000, "ValueInIA": 300, "ValueInArchive": 100},
                    "ThroughputMode": "provisioned",
                    "ProvisionedThroughputInMibps": 1.5,
                    "Tags": [{"Key": "password", "Value": "SECRET"}],
                },
                {
                    "FileSystemId": "fs-0123456789abcdef1",
                    "CreationTime": LONG_AGO,
                    "LifeCycleState": "deleting",
                    "SizeInBytes": {"Value": 1},
                },
            ]
        },
        {"FileSystems": []},
    ),
}


class World:
    """A moto account with stubs on top, and a record of every call."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.calls: list[tuple[str, str, str]] = []
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.stubs: dict[str, Stub] = {
            "DescribeRegions": lambda *_: {"Regions": [{"RegionName": name} for name in REGIONS]},
            "DescribeSavingsPlans": savings_plans,
            **EMPTY,
            **EMPTY_NETWORK,
            "GetCostAndUsage": cost_explorer(COSTS),
        }

    def fail(self, operation: str, code: str, region: str | None = None, text=SECRET_TEXT) -> None:
        before = self.stubs.get(operation)

        def stub(params: dict[str, Any], where: str) -> Any:
            if region in (None, where):
                raise aws_error(code, text)
            return before(params, where) if before else NotImplemented

        self.stubs[operation] = stub

    def run(self, *arguments: str) -> int:
        return collect.main(["--label", "Production", "--yes", *arguments])

    @property
    def output(self) -> Path:
        return self.folder / collect.OUTPUT

    @property
    def data(self) -> dict[str, Any]:
        return json.loads(self.output.read_bytes())

    def count(self, operation: str, region: str | None = None) -> int:
        return sum(op == operation and region in (None, where) for _, op, where in self.calls)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(collect.time, "sleep", lambda _: None)
    made = World(tmp_path)
    real = botocore.client.BaseClient._make_api_call

    def routed(client: Any, operation: str, params: dict[str, Any]) -> Any:
        region = client.meta.region_name
        made.calls.append((client.meta.service_model.service_name, operation, region))
        made.requests.append((operation, params))
        stub = made.stubs.get(operation)
        if stub:
            shape = client.meta.service_model.operation_model(operation).input_shape
            validate_parameters(params, shape)
            answer = stub(params, region)
            if answer is not NotImplemented:
                return answer
        return real(client, operation, params)

    with mock_aws():
        monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", routed)
        yield made


@pytest.fixture(scope="module")
def account() -> Iterator[SimpleNamespace]:
    """Servers, disks, databases, buckets and metrics in moto. Made once, as nothing changes it."""
    with mock_aws():
        yield build_account()


def build_account() -> SimpleNamespace:
    ec2 = boto3.client("ec2", region_name="ap-south-1")
    image = ec2.describe_images()["Images"][0]["ImageId"]

    def launch(name: str) -> str:
        tags = [{"Key": "Name", "Value": name}, {"Key": "password", "Value": "TAG-SECRET"}]
        return ec2.run_instances(
            ImageId=image,
            MinCount=1,
            MaxCount=1,
            InstanceType="t3.medium",
            UserData="USER-DATA-SECRET",
            TagSpecifications=[{"ResourceType": "instance", "Tags": tags}],
        )["Instances"][0]["InstanceId"]

    web = launch(f"web\u200b-{ACCOUNT}-{OTHER_ACCOUNT}")
    stopped, gone, unnamed = launch("old"), launch("gone"), launch("\u200b ")
    ec2.stop_instances(InstanceIds=[stopped])
    ec2.terminate_instances(InstanceIds=[gone])
    ec2.create_volume(AvailabilityZone="ap-south-1a", Size=20, VolumeType="gp3")

    rds = boto3.client("rds", region_name="ap-south-1")
    rds.create_db_instance(
        DBInstanceIdentifier="orders",
        DBInstanceClass="db.t3.medium",
        Engine="mysql",
        AllocatedStorage=50,
        MasterUsername="DB-USER-SECRET",
        MasterUserPassword="DB-PASSWORD-SECRET",
    )
    for name, engine in (("shop", "aurora-mysql"), ("graph", "neptune")):
        rds.create_db_cluster(
            DBClusterIdentifier=name,
            Engine=engine,
            MasterUsername="DB-USER-SECRET",
            MasterUserPassword="DB-PASSWORD-SECRET",
        )

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=f"logs-{ACCOUNT}")
    s3.create_bucket(Bucket="data", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})

    cloudwatch = boto3.client("cloudwatch", region_name="ap-south-1")

    def put(namespace: str, metric: str, when: datetime, values: list[float], **dims: str) -> None:
        data = [
            {
                "MetricName": metric,
                "Dimensions": [{"Name": key, "Value": value} for key, value in dims.items()],
                "Timestamp": when - timedelta(hours=hours),
                "Value": value,
            }
            for hours, value in enumerate(values)
        ]
        cloudwatch.put_metric_data(Namespace=namespace, MetricData=data)

    hour = NOW - timedelta(hours=1)
    put("AWS/EC2", "CPUUtilization", hour, [float(n) for n in range(1, 21)], InstanceId=web)
    put("AWS/EC2", "CPUUtilization", hour, [50.0], InstanceId=stopped)
    put("AWS/RDS", "CPUUtilization", hour, [100.5, 50.0], DBInstanceIdentifier="orders")
    put("AWS/RDS", "VolumeBytesUsed", hour, [5 * 1024.0**3, 1.0], DBClusterIdentifier="shop")
    put("CWAgent", "mem_used_percent", hour, [90.0], InstanceId=web, InstanceType="t2.nano")
    put("CWAgent", "mem_used_percent", hour, [40.0], InstanceId=web, InstanceType="t3.medium")
    midnight = NOW.replace(hour=0) - timedelta(days=1)
    put("AWS/S3", "BucketSizeBytes", midnight, [2048.0], BucketName="data",
        StorageType="StandardStorage")  # fmt: skip
    put("AWS/S3", "NumberOfObjects", midnight, [3.0], BucketName="data",
        StorageType="AllStorageTypes")  # fmt: skip
    return SimpleNamespace(web=web, stopped=stopped, gone=gone, unnamed=unnamed)


@pytest.fixture
def estate(account: SimpleNamespace, world: World) -> SimpleNamespace:
    """The moto account, with reservations from stubs."""
    for operation in EMPTY:
        del world.stubs[operation]
    world.stubs.update(NETWORK)

    def reserved(_params: dict[str, Any], region: str) -> dict[str, Any]:
        one = {
            "InstanceType": "t3.medium",
            "ProductDescription": "Linux/UNIX",
            "InstanceCount": 2,
            "OfferingType": "No Upfront",
            "End": NOW + timedelta(days=30),
        }
        return {"ReservedInstances": [one] if region == "ap-south-1" else []}

    def reserved_databases(_params: dict[str, Any], region: str) -> dict[str, Any]:
        one = {
            "DBInstanceClass": "db.t3.medium",
            "ProductDescription": "mysql",
            "DBInstanceCount": 1,
            "OfferingType": "All Upfront",
            "StartTime": NOW - timedelta(days=10),
            "Duration": 31536000,
            "State": "active",
        }
        items = [one, {**one, "State": "retired"}] if region == "ap-south-1" else []
        return {"ReservedDBInstances": items}

    world.stubs["DescribeReservedInstances"] = reserved
    world.stubs["DescribeReservedDBInstances"] = reserved_databases
    return SimpleNamespace(world=world, **vars(account))


# --- The format -------------------------------------------------------------------------------

DECIMAL = r"-?[0-9]{1,12}(\.[0-9]{1,10})?"
TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
PARTS = (
    "servers|disks|cpu|memory|databases|buckets|commitments"
    "|load_balancers|nat_gateways|addresses|snapshots|file_systems|traffic"
)
USAGE = {"hours": int, "average": float, "p95": float, "maximum": float}
TRAFFIC = {"hours": int, "bytes": int}
HEX = "([0-9a-f]{8}|[0-9a-f]{17})"

# docs/aws-inventory-format.md. A string is a regular expression. A tuple is "one of these".
FORMAT = {
    "format": "migrateiq-aws-inventory",
    "version": int,
    "collector_version": r"[0-9]+\.[0-9]+\.[0-9]+",
    "label": r".{1,64}",
    "collected_at": TIME,
    "regions": [{"region": r"[a-z0-9-]+", "unread": [PARTS]}],
    "servers": [
        {
            "id": r"i-([0-9a-f]{8}|[0-9a-f]{17})",
            "name": (r".{1,256}", None),
            "region": r"[a-z0-9-]+",
            "state": "pending|running|stopping|stopped|shutting-down",
            "type": r"[a-z0-9.-]{1,64}",
            "platform": r".{1,256}",
            "operation": r".{1,256}",
            "tenancy": "default|dedicated|host",
            "lifecycle": "on-demand|spot|other",
            "launched_at": TIME,
            "cpu": (USAGE, None),
            "memory": (USAGE, None),
        }
    ],
    "disks": [
        {
            "id": r"vol-([0-9a-f]{8}|[0-9a-f]{17})",
            "region": r"[a-z0-9-]+",
            "type": "gp2|gp3|io1|io2|st1|sc1|standard",
            "size_gib": int,
            "iops": (int, None),
            "throughput_mibps": (int, None),
            "state": "creating|available|in-use|deleting|deleted|error",
            "created_at": (TIME, None),
            "attached_to": [r"i-[0-9a-f]+"],
        }
    ],
    "databases": [
        {
            "id": r".{1,256}",
            "kind": "instance|cluster",
            "cluster_id": (r".{1,256}", None),
            "region": r"[a-z0-9-]+",
            "engine": r".{1,64}",
            "engine_version": r".{1,64}",
            "status": r".{1,64}",
            "class": (r"db\..{1,61}", None),
            "multi_az": bool,
            "licence": (r".{1,64}", None),
            "storage_type": (r".{1,64}", None),
            "storage_gib": (int, float, None),
            "iops": (int, None),
            "throughput_mibps": (int, None),
            "created_at": (TIME, None),
            "cpu": (USAGE, None),
        }
    ],
    "buckets": [
        {
            "name": r".{1,256}",
            "region": (r"[a-z0-9-]+", None),
            "storage": [{"class": r"[A-Za-z]{1,64}", "size_bytes": int}],
            "objects": (int, None),
        }
    ],
    "commitments": [
        {
            "kind": "savings_plan|reserved_server|reserved_database",
            "region": (r"[a-z0-9-]+", None),
            "description": r".{1,256}",
            "product": (r".{1,256}", None),
            "count": (int, None),
            "hourly_commitment": (DECIMAL, None),
            "payment": r".{1,64}",
            "ends_at": (TIME, None),
        }
    ],
    "load_balancers": [
        {
            "name": r".{1,64}",
            "type": "application|network|gateway|classic",
            "region": r"[a-z0-9-]+",
            "internet_facing": bool,
            "state": r".{1,64}",
            "created_at": TIME,
            "traffic": (TRAFFIC, None),
        }
    ],
    "nat_gateways": [
        {
            "id": f"nat-{HEX}",
            "region": r"[a-z0-9-]+",
            "public": bool,
            "regional": bool,
            "state": "pending|available|deleting",
            "created_at": TIME,
            "traffic": (TRAFFIC, None),
        }
    ],
    "addresses": [
        {
            "id": f"eipalloc-{HEX}",
            "region": r"[a-z0-9-]+",
            "attached": bool,
            "server": (f"i-{HEX}", None),
        }
    ],
    "snapshots": [
        {
            "region": r"[a-z0-9-]+",
            "count": int,
            "unused_count": int,
            "unused_disk_gib": int,
            "unused": [
                {
                    "id": f"snap-{HEX}",
                    "disk_gib": int,
                    "full_bytes": (int, None),
                    "archived": bool,
                    "started_at": TIME,
                }
            ],
        }
    ],
    "file_systems": [
        {
            "id": f"fs-{HEX}",
            "name": (r".{1,256}", None),
            "region": r"[a-z0-9-]+",
            "one_zone": bool,
            "standard_bytes": int,
            "infrequent_bytes": int,
            "archive_bytes": int,
            "throughput_mode": "bursting|provisioned|elastic",
            "provisioned_mibps": (int, float, None),
            "created_at": TIME,
        }
    ],
    "cost": {
        "status": "available|not_enabled|denied|no_data|error",
        "month": (r"[0-9]{4}-[0-9]{2}", None),
        "currency": ("USD", None),
        "lines": [
            {
                "region": r".{1,64}",
                "service": r".{1,256}",
                "usage_type": r".{1,256}",
                "amortized": DECIMAL,
                "net_amortized": (DECIMAL, None),
                "usage": DECIMAL,
            }
        ],
        "adjustments": [{"type": r".{1,64}", "amount": DECIMAL}],
        "servers_by_payment": [
            {
                "region": r".{1,64}",
                "usage_type": r".{1,256}",
                "operation": r".{1,256}",
                "purchase": r".{1,256}",
                "amortized": DECIMAL,
                "usage": DECIMAL,
            }
        ],
    },
}


def fits(value: Any, rule: Any) -> bool:
    if isinstance(rule, tuple):
        return any(fits(value, one) for one in rule)
    if isinstance(rule, dict):
        return (
            type(value) is dict
            and value.keys() == rule.keys()
            and all(fits(value[key], rule[key]) for key in rule)
        )
    if isinstance(rule, list):
        return type(value) is list and all(fits(one, rule[0]) for one in value)
    if isinstance(rule, str):
        return type(value) is str and re.fullmatch(rule, value) is not None
    return value is None if rule is None else type(value) is rule


def check_format(data: dict[str, Any]) -> None:
    for name, rule in FORMAT.items():
        assert fits(data.get(name), rule), f"{name} does not follow the format: {data.get(name)}"
    assert data.keys() == FORMAT.keys()
    known = [one["region"] for one in data["regions"]]
    assert len(set(known)) == len(known)
    lists = (
        "servers",
        "disks",
        "databases",
        "commitments",
        "load_balancers",
        "nat_gateways",
        "addresses",
        "snapshots",
        "file_systems",
    )
    for name in lists:
        assert all(one["region"] in [*known, None] for one in data[name])
    for one in data["commitments"]:
        assert (one["kind"] == "savings_plan") == (one["hourly_commitment"] is not None)
        assert one["ends_at"] is None or one["ends_at"] > data["collected_at"]
    for one in data["servers"] + data["databases"]:
        for usage in (one["cpu"], one.get("memory")):
            if usage:
                assert 1 <= usage["hours"] <= 336
                assert 0 <= usage["average"] <= usage["maximum"] <= 100
                assert 0 <= usage["p95"] <= usage["maximum"]
    cost = data["cost"]
    if cost["status"] == "available":
        first = datetime.fromisoformat(data["collected_at"]).replace(day=1)
        assert cost["month"] == (first - timedelta(days=1)).strftime("%Y-%m")
    else:
        assert not any(value for key, value in cost.items() if key != "status")


def test_a_full_run_follows_the_format_field_by_field(estate: SimpleNamespace) -> None:
    world = estate.world
    assert world.run() == 0
    data = world.data
    check_format(data)
    assert data["regions"] == [{"region": name, "unread": []} for name in REGIONS]

    servers = {one["id"]: one for one in data["servers"]}
    assert servers.keys() == {estate.web, estate.stopped, estate.unnamed}  # not the terminated one
    web = servers[estate.web]
    assert web["name"] == "web-ACCOUNT-ACCOUNT"
    assert (web["state"], web["lifecycle"]) == ("running", "on-demand")
    assert web["cpu"] == {"hours": 20, "average": 10.5, "p95": 19.0, "maximum": 20.0}
    assert web["memory"] == {"hours": 1, "average": 40.0, "p95": 40.0, "maximum": 40.0}
    assert servers[estate.stopped]["cpu"] is None
    assert servers[estate.unnamed]["name"] is None

    attached = [one["attached_to"] for one in data["disks"]]
    assert [estate.web] in attached
    assert [] in attached

    databases = {one["id"]: one for one in data["databases"]}
    assert databases.keys() == {"orders", "shop"}  # Neptune is not RDS
    assert databases["orders"]["storage_gib"] == 50
    assert databases["orders"]["cpu"]["maximum"] == 100.0
    assert databases["shop"]["storage_gib"] == 5.0
    assert databases["shop"]["cpu"] is None

    assert data["version"] == 3
    today = {collect.time_text(NOW)[:10], collect.time_text(datetime.now(UTC))[:10]}
    dated = data["disks"] + data["databases"]
    assert {one["created_at"][:10] for one in dated} <= today  # moto made them just now

    assert data["buckets"] == [
        {
            "name": "data",
            "region": "ap-south-1",
            "storage": [{"class": "StandardStorage", "size_bytes": 2048}],
            "objects": 3,
        },
        {"name": "logs-ACCOUNT", "region": "us-east-1", "storage": [], "objects": None},
    ]
    commitments = [(c["kind"], c["region"], c["hourly_commitment"]) for c in data["commitments"]]
    assert commitments == [
        ("reserved_database", "ap-south-1", None),
        ("reserved_server", "ap-south-1", None),
        ("savings_plan", None, "0.05"),
        ("savings_plan", "ap-south-1", "0.05"),  # and not the plan that has ended
    ]


def test_network_and_file_services_are_read(estate: SimpleNamespace) -> None:
    assert estate.world.run() == 0
    data = estate.world.data
    made = [(one["name"], one["type"], one["internet_facing"]) for one in data["load_balancers"]]
    assert made == [
        ("idle", "network", False),
        ("web", "application", True),
        ("web", "classic", True),
    ]
    # CloudWatch has nothing for a load balancer that nobody uses.
    assert data["load_balancers"][0]["traffic"] == {"hours": 0, "bytes": 0}
    gateways = [(one["id"][-1], one["public"], one["regional"]) for one in data["nat_gateways"]]
    assert gateways == [("1", True, False), ("2", False, False), ("4", True, True)]
    assert data["nat_gateways"][2]["traffic"] is None  # kept by zone, so it is not known
    assert [(one["attached"], one["server"]) for one in data["addresses"]] == [
        (False, None),
        (True, "i-0123456789abcdef0"),
    ]  # and not the customer's own address
    here, there = data["snapshots"]
    assert (here["count"], here["unused_count"], here["unused_disk_gib"]) == (8, 2, 200)
    unused = [(one["id"][-1], one["full_bytes"], one["archived"]) for one in here["unused"]]
    assert unused == [("1", None, False), ("2", 1024, True)]  # the oldest first
    assert (there["count"], there["unused"]) == (0, [])
    (files,) = data["file_systems"]
    assert files["name"] == "shared ACCOUNT"
    sizes = [files[f"{name}_bytes"] for name in ("standard", "infrequent", "archive")]
    assert sizes == [600, 300, 100]
    assert (files["one_zone"], files["provisioned_mibps"]) == (False, 1.5)
    text = estate.world.output.read_text()
    assert IP not in text and "amazonaws.com" not in text
    asked = [params for name, params in estate.world.requests if name == "DescribeSnapshots"]
    assert all(params["OwnerIds"] == ["self"] for params in asked)  # not the public ones


def test_traffic_is_the_sum_of_its_metrics(world: World) -> None:
    names: list[str] = []

    def answer(params: dict[str, Any], _region: str) -> dict[str, Any]:
        results = []
        for query in params["MetricDataQueries"]:
            one = query["MetricStat"]
            assert (one["Stat"], one["Period"]) == ("Sum", 3600)
            names.append(one["Metric"]["MetricName"])
            out = names[-1] == "BytesOutToDestination"
            values = [10.0, 5.0] if out else [2.0]
            results.append(
                {
                    "Id": query["Id"],
                    "Values": values,
                    "Timestamps": [NOW] * len(values),
                    "StatusCode": "Complete",
                }
            )
        return {"MetricDataResults": results}

    world.stubs.update(NETWORK, GetMetricData=answer)
    assert world.run() == 0
    data = world.data
    # The fewer hours of the two, so that a gateway is not called unused on half of its data.
    assert data["nat_gateways"][0]["traffic"] == {"hours": 1, "bytes": 17}
    assert data["load_balancers"][0]["traffic"] == {"hours": 1, "bytes": 2}
    assert sorted(set(names)) == [
        "BytesOutToDestination",
        "BytesOutToSource",
        "EstimatedProcessedBytes",
        "ProcessedBytes",
    ]
    read_back(world)


def test_traffic_that_cannot_be_read_is_not_zero(estate: SimpleNamespace) -> None:
    estate.world.fail("GetMetricData", "AccessDenied")
    assert estate.world.run() == 0
    data = estate.world.data
    assert "traffic" in data["regions"][0]["unread"]
    assert all(one["traffic"] is None for one in data["load_balancers"] + data["nat_gateways"])


def test_an_old_role_still_works_and_the_missing_parts_are_named(estate: SimpleNamespace) -> None:
    for operation in EMPTY_NETWORK:
        estate.world.fail(operation, "AccessDenied")
    assert estate.world.run() == 0
    found = read_back(estate.world)
    parts = {"load_balancers", "nat_gateways", "addresses", "snapshots", "file_systems"}
    assert all(set(one.unread) == parts for one in found.regions)
    assert len(found.servers) == 3 and found.snapshots == ()


def test_no_snapshot_is_called_unused_when_the_disks_are_not_known(estate: SimpleNamespace) -> None:
    estate.world.fail("DescribeVolumes", "AccessDenied")
    assert estate.world.run() == 0
    data = estate.world.data
    assert data["snapshots"] == []
    assert {"disks", "snapshots"} <= set(data["regions"][0]["unread"])


def test_many_unused_snapshots_are_counted_and_the_oldest_named(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_UNUSED_SNAPSHOTS", 1)
    world.stubs["DescribeSnapshots"] = NETWORK["DescribeSnapshots"]
    assert world.run() == 0
    here = world.data["snapshots"][0]
    assert (here["unused_count"], here["unused_disk_gib"]) == (2, 200)
    assert [one["id"][-1] for one in here["unused"]] == ["1"]


def read_back(world: World) -> AwsInventory:
    """The file as the backend reads it."""
    found = parse_aws_inventory(world.output.read_bytes())
    assert isinstance(found, AwsInventory), found
    return found


def test_the_reader_accepts_a_full_run(estate: SimpleNamespace) -> None:
    assert estate.world.run() == 0
    found = read_back(estate.world)
    assert [len(found.servers), len(found.databases), len(found.buckets)] == [3, 2, 2]
    assert found.cost.status == "available"
    assert found.cost.warnings == ()


def test_the_reader_accepts_an_empty_account(world: World) -> None:
    assert world.run() == 0
    assert read_back(world).servers == ()


@pytest.mark.parametrize(
    "operations",
    [
        ["GetCostAndUsage"],
        ["GetMetricData", "ListMetrics"],
        ["DescribeInstances", "DescribeSavingsPlans", "ListBuckets"],
    ],
)
def test_the_reader_accepts_a_partial_run(estate: SimpleNamespace, operations: list[str]) -> None:
    for operation in operations:
        estate.world.fail(operation, "AccessDenied")
    assert estate.world.run() == 0
    found = read_back(estate.world)
    assert found.cost.status == ("denied" if "GetCostAndUsage" in operations else "available")
    assert any(one.unread for one in found.regions) == ("GetCostAndUsage" not in operations)


def test_the_reader_accepts_a_resumed_run(estate: SimpleNamespace) -> None:
    assert estate.world.run() == 0
    whole = read_back(estate.world)
    interrupt(estate.world)
    assert estate.world.run() == 0
    assert estate.world.count("DescribeInstances") == 0
    assert read_back(estate.world).servers == whole.servers


def test_the_checker_itself_refuses_wrong_files() -> None:
    disk = {
        "id": "vol-0123456789abcdef0", "region": "a", "type": "gp3", "size_gib": 1, "iops": None,
        "throughput_mibps": None, "state": "available", "created_at": None, "attached_to": [],
    }  # fmt: skip
    rule = FORMAT["disks"]
    assert fits([disk], rule)
    assert not fits([{**disk, "extra": 1}], rule)
    assert not fits([{**disk, "size_gib": 1.5}], rule)
    assert not fits([{**disk, "size_gib": True}], rule)
    assert not fits([{**disk, "state": "gone"}], rule)


# --- What it can call and read ----------------------------------------------------------------

TREE = ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 9))


def test_a_call_that_is_not_on_the_list_is_refused_before_it_is_sent(world: World) -> None:
    aws = collect.Aws()
    for service, operation in (
        ("ec2", "DescribeInstanceAttribute"),
        ("ec2", "TerminateInstances"),
        ("s3", "GetObject"),
        ("sts", "DescribeRegions"),
        ("lambda", "ListFunctions"),
    ):
        with pytest.raises(collect.Stop):
            aws.call(service, operation, "us-east-1")
    assert world.calls == []


def test_the_list_holds_only_reads_that_exist_in_the_aws_models() -> None:
    session = botocore.session.get_session()
    for service, operation in collect.ALLOWED_CALLS:
        assert operation.startswith(("Get", "List", "Describe"))
        assert operation in session.get_service_model(service).operation_names


def test_the_policy_in_the_guide_allows_these_calls_and_no_others() -> None:
    guide = (SCRIPT.parents[1] / "docs" / "aws-collector.md").read_text(encoding="utf-8")
    policy = json.loads(guide.split("```json")[1].split("```")[0])
    prefixes = {
        "elb": "elasticloadbalancing",
        "elbv2": "elasticloadbalancing",
        "efs": "elasticfilesystem",
    }
    needed = {f"{prefixes.get(name, name)}:{one}" for name, one in collect.ALLOWED_CALLS}
    needed -= {"sts:GetCallerIdentity"}  # always allowed
    needed = needed - {"s3:ListBuckets"} | {"s3:ListAllMyBuckets"}
    assert set(policy["Statement"][0]["Action"]) == needed


def test_every_call_in_the_script_is_on_the_list_and_the_other_way_round() -> None:
    found = set()
    for node in ast.walk(TREE):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("call", "pages")
            and ast.unparse(node.func.value) != "self"
        ):
            service, operation = node.args[:2]
            assert isinstance(service, ast.Constant), ast.unparse(node)
            assert isinstance(operation, ast.Constant), ast.unparse(node)
            found.add((service.value, operation.value))
    assert found == collect.ALLOWED_CALLS


def test_there_is_no_other_way_to_aws_the_network_or_a_shell() -> None:
    imports = set()
    for node in ast.walk(TREE):
        if isinstance(node, ast.Import):
            imports |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module)
    assert imports == {
        "__future__", "argparse", "boto3", "botocore", "botocore.config", "botocore.exceptions",
        "concurrent.futures", "datetime", "decimal", "hashlib", "json", "os", "re", "shutil",
        "stat", "sys", "tempfile", "threading", "time", "unicodedata",
    }  # fmt: skip

    def uses(name: str) -> list[ast.AST]:
        return [
            node
            for node in ast.walk(TREE)
            if (isinstance(node, ast.Attribute) and node.attr == name)
            or (isinstance(node, ast.Name) and node.id == name)
        ]

    for name in ("client", "Session", "_client", "getattr", "boto3"):
        inside = [
            node
            for owner in ast.walk(TREE)
            if isinstance(owner, ast.ClassDef) and owner.name == "Aws"
            for node in ast.walk(owner)
        ]
        assert uses(name), name
        assert all(node in inside for node in uses(name)), f"{name} is used outside Aws"
    for name in (
        "resource", "get_paginator", "get_waiter", "get_credentials", "eval", "exec",
        "__import__", "system", "popen", "environ", "getenv", "globals", "vars", "__dict__",
    ):  # fmt: skip
        assert uses(name) == [], f"{name} is used"
    # re.compile is fine, the builtin is not.
    assert all(ast.unparse(node) == "re.compile" for node in uses("compile"))


def test_only_the_name_tag_is_read() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r'tag\["Key"\] == "(\w+)"', text) == ["Name"]
    assert text.count('"Tags"') == 1
    assert "TagList" not in text
    assert '"tags"' not in text


def test_nothing_secret_reaches_the_file_or_the_screen(estate: SimpleNamespace, capsys) -> None:
    assert estate.world.run() == 0
    shown = capsys.readouterr()
    written = estate.world.output.read_text()
    for text in (written, shown.out, shown.err):
        for secret in ("SECRET", ACCOUNT, OTHER_ACCOUNT, "arn:aws", "testing", "password"):
            # A usage of 123456789012 is a number, not an account.
            assert secret not in text.replace(f'"usage":"{ACCOUNT}"', "")


# --- Redaction --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (f"logs-{ACCOUNT}", "logs-ACCOUNT"),
        (f"logs{ACCOUNT}x", "logsACCOUNTx"),  # its own ID, wherever it is
        (f"a_{OTHER_ACCOUNT}_b", "a_ACCOUNT_b"),
        (f"a{OTHER_ACCOUNT}b", f"a{OTHER_ACCOUNT}b"),  # part of a longer name, such as a hash
        ("1" * 13, "1" * 13),
        (f"fs-{ACCOUNT}", "fs-ACCOUNT"),  # looks like an AWS ID, but has no such length
        ("fs-0123456789abcdef0", "fs-0123456789abcdef0"),
        ("12345\u200b6789012", "ACCOUNT"),
        ("vol-0123456789abcdef0", "vol-0123456789abcdef0"),
        ("i-12345678901234567", "i-12345678901234567"),
        (f"i-{ACCOUNT}abcde", f"i-{ACCOUNT}abcde"),
        ("a\tb\x00c\u202ed\u2028e\ud800f", "abcdef"),
        ("\ue000\u0378", "\ue000\u0378"),  # private use and unassigned characters stay
    ],
)
def test_text_cleaning(before: str, after: str) -> None:
    assert collect.clean({"name": [before]}, ACCOUNT) == {"name": [after]}


def test_numbers_are_not_redacted_and_long_text_is_shortened() -> None:
    data = {"usage": ACCOUNT, "count": 5, "ok": True, "none": None, "name": "n" * 300}
    data |= {"payment": "p" * 300}
    cleaned = collect.clean(data, ACCOUNT)
    assert cleaned == {**data, "name": "n" * 256, "payment": "p" * 64}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("9.3049", "9.3049"),
        ("-13.18", "-13.18"),
        ("1E-7", "0.0000001"),
        ("1.2E+3", "1200"),
        ("-0.00000000001", "0"),
        ("0.12345678901234", "0.123456789"),
        ("999999999999.1234567891", "999999999999.1234567891"),
        ("100", "100"),
    ],
)
def test_decimals_are_exact(value: str, text: str) -> None:
    assert collect.decimal_text(value) == text


@pytest.mark.parametrize("value", ["NaN", "Infinity", "1000000000000"])
def test_impossible_decimals_are_refused(value: str) -> None:
    with pytest.raises(ValueError):
        collect.decimal_text(value)


# --- Failures ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operation", "part"),
    [
        ("DescribeInstances", "servers"),
        ("DescribeVolumes", "disks"),
        ("DescribeLoadBalancers", "load_balancers"),
        ("DescribeNatGateways", "nat_gateways"),
        ("DescribeAddresses", "addresses"),
        ("DescribeSnapshots", "snapshots"),
        ("DescribeFileSystems", "file_systems"),
        ("DescribeReservedInstances", "commitments"),
        ("DescribeDBInstances", "databases"),
        ("DescribeDBClusters", "databases"),
        ("DescribeReservedDBInstances", "commitments"),
    ],
)
def test_one_part_failing_in_one_region_does_not_stop_the_run(
    estate: SimpleNamespace, capsys, operation: str, part: str
) -> None:
    world = estate.world
    world.fail(operation, "UnauthorizedOperation", "ap-south-1")
    assert world.run() == 0
    check_format(world.data)
    # Without the disks, nobody can say which snapshots have lost theirs.
    also = ["snapshots"] if part == "disks" else []
    assert world.data["regions"] == [
        {"region": "ap-south-1", "unread": [part, *also]},
        {"region": "us-east-1", "unread": []},
    ]
    shown = capsys.readouterr().out
    assert f"ap-south-1: could not read {part} (UnauthorizedOperation)" in shown
    assert f"Not read in ap-south-1: {part.replace('_', ' ')}" in shown
    assert "alice" not in shown


def test_metrics_failing_leaves_the_lists(estate: SimpleNamespace) -> None:
    world = estate.world
    world.fail("GetMetricData", "AccessDenied")
    world.fail("ListMetrics", "AccessDenied")
    assert world.run() == 0
    check_format(world.data)
    assert world.data["regions"] == [
        {"region": "ap-south-1", "unread": ["buckets", "cpu", "databases", "memory", "traffic"]},
        {"region": "us-east-1", "unread": ["buckets"]},
    ]
    assert len(world.data["servers"]) == 3


def test_account_wide_parts_count_for_every_region(estate: SimpleNamespace) -> None:
    world = estate.world
    world.fail("DescribeSavingsPlans", "AccessDeniedException")
    world.fail("ListBuckets", "AccessDenied")
    assert world.run() == 0
    check_format(world.data)
    unread = [one["unread"] for one in world.data["regions"]]
    assert unread == [["buckets", "commitments"]] * 2


def test_no_ec2_anywhere_gives_a_clear_message(estate: SimpleNamespace, capsys) -> None:
    estate.world.fail("DescribeInstances", "UnauthorizedOperation")
    assert estate.world.run() == 0
    assert "EC2 could not be read in any Region" in capsys.readouterr().out


def test_no_list_of_regions_ends_the_run(world: World, capsys) -> None:
    world.fail("DescribeRegions", "UnauthorizedOperation")
    assert world.run() == 1
    shown = capsys.readouterr().out
    assert "ec2:DescribeRegions" in shown
    assert "alice" not in shown
    assert world.count("DescribeRegions") == 2  # the home Region, then us-east-1
    assert not world.output.exists()


@pytest.mark.parametrize("error", [aws_error("InvalidClientTokenId"), KeyError(SECRET_TEXT)])
def test_no_error_shows_aws_text_or_a_traceback(world: World, capsys, error: Exception) -> None:
    def broken(*_: Any) -> Any:
        raise error

    world.stubs["GetCallerIdentity"] = broken
    assert world.run() == 1
    shown = capsys.readouterr()
    assert shown.err == ""
    for text in ("alice", ACCOUNT, "Traceback", "arn:"):
        assert text not in shown.out


def test_a_strange_error_code_is_not_shown() -> None:
    assert collect.error_code(aws_error(SECRET_TEXT)) == "unknown"
    assert collect.error_code(aws_error("Throttling")) == "Throttling"
    assert collect.error_code(KeyError(SECRET_TEXT)) == "KeyError"


def test_other_partitions_are_refused(world: World, capsys) -> None:
    arn = f"arn:aws-us-gov:iam::{ACCOUNT}:user/a"
    world.stubs["GetCallerIdentity"] = lambda *_: {"Account": ACCOUNT, "Arn": arn}
    assert world.run() == 1
    assert "not supported" in capsys.readouterr().out


# --- Before it starts -------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["", "n", "maybe", EOFError()])
def test_without_a_yes_nothing_is_read(world: World, monkeypatch, capsys, answer: Any) -> None:
    def reply(_prompt: str) -> str:
        if isinstance(answer, EOFError):
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", reply)
    assert collect.main(["--label", "Production"]) == 1
    assert world.calls == []
    assert list(world.folder.iterdir()) == []
    assert "about 1.00 USD at most" in capsys.readouterr().out


def test_yes_starts_the_run(world: World, monkeypatch, capsys) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert collect.main(["--label", "Production"]) == 0
    assert "Actions > Download file" in capsys.readouterr().out


@pytest.mark.parametrize("label", ["", "  ", "x" * 65, "a\nb", "a\u200bb"])
def test_bad_labels_are_refused(world: World, label: str) -> None:
    with pytest.raises(SystemExit):
        collect.main(["--label", label, "--yes"])
    assert world.calls == []


# --- CloudWatch limits ------------------------------------------------------------------------


def metric_job(count: int, store: Callable[..., None], hours: int = 336) -> Any:
    wanted = [(n, collect.metric("AWS/EC2", "CPUUtilization"), "Average") for n in range(count)]
    return collect.MetricJob("cpu", wanted, NOW, hours, 3600, store)


def test_metric_requests_stay_inside_the_aws_limits(world: World) -> None:
    sizes = []

    def answer(params: dict[str, Any], _region: str) -> dict[str, Any]:
        ids = [query["Id"] for query in params["MetricDataQueries"]]
        hours = (params["EndTime"] - params["StartTime"]) // timedelta(hours=1)
        assert len(ids) <= 500
        assert len(ids) * hours <= 100_800
        sizes.append(len(ids))
        return {
            "MetricDataResults": [
                {"Id": i, "Values": [], "Timestamps": [], "StatusCode": "Complete"} for i in ids
            ]
        }

    world.stubs["GetMetricData"] = answer
    stored = []
    metric_job(700, lambda key, *_: stored.append(key)).read(collect.Aws(), "us-east-1")
    metric_job(700, lambda key, *_: stored.append(key), hours=24).read(collect.Aws(), "us-east-1")
    assert sizes == [300, 300, 100, 500, 200]
    assert stored == [*range(700), *range(700)]


def test_metric_pages_are_joined_and_incomplete_ones_are_not_used(world: World) -> None:
    def answer(params: dict[str, Any], _region: str) -> dict[str, Any]:
        def result(name: str, value: float, status: str) -> dict[str, Any]:
            return {"Id": name, "Values": [value], "Timestamps": [NOW], "StatusCode": status}

        if "NextToken" not in params:
            first = [result("q0", 1.0, "PartialData"), result("q1", 9.0, "InternalError")]
            return {"MetricDataResults": first, "NextToken": "more"}
        return {"MetricDataResults": [result("q0", 2.0, "Complete")]}

    world.stubs["GetMetricData"] = answer
    stored = {}
    with pytest.raises(RuntimeError):
        metric_job(2, lambda key, values, _: stored.update({key: values})).read(
            collect.Aws(), "us-east-1"
        )
    assert stored == {0: [1.0, 2.0]}


def test_the_cap_on_metrics_stops_requests(estate: SimpleNamespace, monkeypatch, capsys) -> None:
    monkeypatch.setattr(collect, "MAX_METRICS", 1)
    assert estate.world.run() == 0
    check_format(estate.world.data)
    assert "cpu" in estate.world.data["regions"][0]["unread"]
    assert "Only 1 are read" in capsys.readouterr().out


def test_the_customer_sees_the_real_number_of_metrics(estate: SimpleNamespace, capsys) -> None:
    assert estate.world.run() == 0
    sent = sum(
        len(params["MetricDataQueries"])
        for operation, params in estate.world.requests
        if operation == "GetMetricData"
    )
    assert f"CloudWatch: {sent} metrics to read, about 0.01 USD" in capsys.readouterr().out


# --- Buckets ----------------------------------------------------------------------------------


def test_bucket_pages_and_regions(world: World) -> None:
    def listed(params: dict[str, Any], _region: str) -> dict[str, Any]:
        if "ContinuationToken" not in params:
            return {"Buckets": [{"Name": "a", "BucketRegion": "eu-west-3"}],
                    "ContinuationToken": "more"}  # fmt: skip
        return {"Buckets": [{"Name": "old"}, {"Name": "locked"}, {"Name": "first"}]}

    def located(params: dict[str, Any], _region: str) -> dict[str, Any]:
        if params["Bucket"] == "locked":
            raise aws_error("AccessDenied")
        return {"LocationConstraint": "EU" if params["Bucket"] == "old" else None}

    world.stubs |= {"ListBuckets": listed, "GetBucketLocation": located}
    assert world.run() == 0
    check_format(world.data)
    assert {one["name"]: one["region"] for one in world.data["buckets"]} == {
        "a": "eu-west-3",
        "old": "eu-west-1",
        "locked": None,
        "first": "us-east-1",
    }


def test_a_storage_class_that_is_no_longer_used_is_left_out(world: World) -> None:
    days = {"StandardIAStorage": 3, "StandardStorage": 1, "GlacierStorage": 1, "DeepArchive": 2}

    def listed(params: dict[str, Any], _region: str) -> dict[str, Any]:
        if params["Namespace"] != "AWS/S3":
            return {"Metrics": []}
        return {
            "Metrics": [
                collect.metric("AWS/S3", "BucketSizeBytes", BucketName="a", StorageType=name)
                for name in days
            ]
        }

    def measured(params: dict[str, Any], _region: str) -> dict[str, Any]:
        results = []
        for query in params["MetricDataQueries"]:
            dimensions = query["MetricStat"]["Metric"]["Dimensions"]
            storage = next(d["Value"] for d in dimensions if d["Name"] == "StorageType")
            at = NOW - timedelta(days=days.get(storage, 0))
            results.append(
                {"Id": query["Id"], "Values": [7.0], "Timestamps": [at], "StatusCode": "Complete"}
            )
        return {"MetricDataResults": results}

    world.stubs |= {
        "ListBuckets": lambda *_: {"Buckets": [{"Name": "a", "BucketRegion": "us-east-1"}]},
        "ListMetrics": listed,
        "GetMetricData": measured,
    }
    assert world.run() == 0
    (bucket,) = world.data["buckets"]
    assert [one["class"] for one in bucket["storage"]] == ["StandardStorage", "GlacierStorage"]
    assert bucket["objects"] == 7


def test_databases_are_measured_unless_they_are_stopped(world: World) -> None:
    states = ["available", "backing-up", "storage-optimization", "stopped"]
    world.stubs["DescribeDBInstances"] = lambda *_: {
        "DBInstances": [
            {
                "DBInstanceIdentifier": state,
                "DBInstanceStatus": state,
                "DBInstanceClass": "db.t3.medium",
                "Engine": "mysql",
                "EngineVersion": "8",
            }
            for state in states
        ]
    }
    world.stubs["GetMetricData"] = lambda params, _: {
        "MetricDataResults": [
            {"Id": one["Id"], "Values": [5.0], "Timestamps": [NOW], "StatusCode": "Complete"}
            for one in params["MetricDataQueries"]
        ]
    }
    assert world.run() == 0
    assert {one["created_at"] for one in world.data["databases"]} == {None}  # AWS gave no date
    measured = {one["id"] for one in world.data["databases"] if one["cpu"]}
    assert measured == {"available", "backing-up", "storage-optimization"}


# --- Continuing a run -------------------------------------------------------------------------


def interrupt(world: World) -> Path:
    """Finish every Region, then lose the session while reading costs."""
    costs = world.stubs["GetCostAndUsage"]
    world.fail("GetCostAndUsage", "ExpiredTokenException")
    assert world.run() == 1
    world.stubs["GetCostAndUsage"] = costs
    world.calls.clear()
    return world.folder / collect.CACHE_FOLDER


def test_a_run_that_was_cut_off_continues(estate: SimpleNamespace, capsys) -> None:
    world = estate.world
    cache = interrupt(world)
    assert "expired" in capsys.readouterr().out
    assert not world.output.exists()
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700
    files = sorted(cache.iterdir())
    assert [one.name for one in files] == ["ap-south-1.json", "us-east-1.json"]
    for one in files:
        assert stat.S_IMODE(one.stat().st_mode) == 0o600
        for secret in (ACCOUNT, OTHER_ACCOUNT, "SECRET", "testing"):
            assert secret not in one.read_text()

    assert world.run() == 0
    assert world.count("DescribeInstances") == 0
    check_format(world.data)
    assert len(world.data["servers"]) == 3
    assert not cache.exists()
    assert stat.S_IMODE(world.output.stat().st_mode) == 0o600
    assert [one.name for one in world.folder.iterdir()] == [collect.OUTPUT]


@pytest.mark.parametrize(
    "change",
    [
        {"owner": "someone else"},
        {"version": "0.9.0"},
        {"saved_at": collect.time_text(NOW - timedelta(hours=25))},
        {"saved_at": collect.time_text(NOW + timedelta(days=1))},
        {"data": {}},
    ],
)
def test_other_cached_regions_are_read_again(
    estate: SimpleNamespace, change: dict[str, Any]
) -> None:
    cache = interrupt(estate.world)
    file = cache / "ap-south-1.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), **change}))
    (cache / "us-east-1.json").write_text("{broken")
    assert estate.world.run() == 0
    assert estate.world.count("DescribeInstances") == 2
    check_format(estate.world.data)


def test_a_region_with_an_unread_part_is_not_cached(estate: SimpleNamespace) -> None:
    estate.world.fail("DescribeVolumes", "Throttling", "ap-south-1")
    cache = interrupt(estate.world)
    assert [one.name for one in cache.iterdir()] == ["us-east-1.json"]


def test_buckets_that_could_not_be_listed_are_read_by_the_next_run(estate: SimpleNamespace) -> None:
    world = estate.world
    world.fail("ListBuckets", "SlowDown")
    assert list(interrupt(world).iterdir()) == []
    del world.stubs["ListBuckets"]
    assert world.run() == 0
    assert len(world.data["buckets"]) == 2
    assert [one["unread"] for one in world.data["regions"]] == [[], []]


def test_a_bucket_whose_region_was_not_known_is_read_by_the_next_run(world: World) -> None:
    def locked(*_: Any) -> Any:
        raise aws_error("SlowDown")

    world.stubs["ListBuckets"] = lambda *_: {"Buckets": [{"Name": f"logs-{ACCOUNT}"}]}
    world.stubs["GetBucketLocation"] = locked
    interrupt(world)
    world.stubs["GetBucketLocation"] = lambda *_: {}
    assert world.run() == 0
    assert [(one["name"], one["region"]) for one in world.data["buckets"]] == [
        ("logs-ACCOUNT", "us-east-1")
    ]


def test_a_cache_folder_that_others_can_open_is_refused(world: World, capsys) -> None:
    (world.folder / collect.CACHE_FOLDER).mkdir(mode=0o755)
    assert world.run() == 1
    assert "is not private" in capsys.readouterr().out


def test_a_cache_folder_that_is_a_link_is_refused(world: World, tmp_path_factory) -> None:
    target = tmp_path_factory.mktemp("elsewhere")
    target.chmod(0o700)
    (world.folder / collect.CACHE_FOLDER).symlink_to(target)
    assert world.run() == 1
    assert target.exists()


# --- Limits of the file -----------------------------------------------------------------------


def test_over_a_limit_it_stops_before_the_costs(estate: SimpleNamespace, monkeypatch, capsys):
    monkeypatch.setitem(collect.LIMITS, "servers", 2)
    assert estate.world.run() == 1
    assert "3 servers, more than the 2" in capsys.readouterr().out
    assert estate.world.count("GetCostAndUsage") == 0
    assert not estate.world.output.exists()


def test_a_file_that_is_too_large_is_not_written(world: World, monkeypatch, capsys) -> None:
    world.output.write_text("earlier file")
    monkeypatch.setattr(collect, "MAX_FILE_BYTES", 900)
    monkeypatch.setattr(collect.Cache, "save", lambda *_: None)
    assert world.run() == 1
    assert "10 MiB" in capsys.readouterr().out
    assert world.output.read_text() == "earlier file"


# --- Costs ------------------------------------------------------------------------------------


def test_costs_are_split_as_the_format_says(world: World) -> None:
    assert world.run() == 0
    cost = world.data["cost"]
    check_format(world.data)
    assert cost["status"] == "available"
    lines = {(one["region"], one["usage_type"]): one for one in cost["lines"]}
    assert len(lines) == 6
    assert lines["ap-south-1", "APS3-BoxUsage:t3.medium"]["amortized"] == "12.4049000001"
    assert lines["ap-south-1", "APS3-EBS:VolumeUsage.gp3"]["amortized"] == "0"
    assert lines["ap-south-1", "APS3-EBS:VolumeUsage.gp3"]["usage"] == "0.0000001"
    assert lines["us-east-1", "BoxUsage"]["usage"] == "123456789012"
    assert lines["NoRegion", "ComputeSP:1yr"]["amortized"] == "0.4"
    assert cost["adjustments"] == [
        {"type": "Credit", "amount": "-15.18"},
        {"type": "Enterprise Discount Program Discount", "amount": "-0.5"},
        {"type": "Tax", "amount": "1.11"},
    ]
    payments = [
        (one["region"], one["usage_type"], one["operation"], one["purchase"], one["usage"])
        for one in cost["servers_by_payment"]
    ]
    assert payments == [
        ("ap-south-1", "APS3-BoxUsage:t3.medium", "RunInstances", "On Demand Instances", "200"),
        ("us-east-1", "BoxUsage", "RunInstances", "On Demand Instances", "123456789012"),
        ("ap-south-1", "APS3-BoxUsage:t3.medium", "RunInstances:0002", "Savings Plans", "100"),
    ]
    # One for the totals, one per Region, one for the ways of paying, and one for each of them.
    assert world.count("GetCostAndUsage") == 1 + 4 + 1 + 2


def test_every_cost_query_names_this_account_and_the_last_full_month(world: World) -> None:
    assert world.run() == 0
    first = NOW.date().replace(day=1)
    period = {
        "Start": (first - timedelta(days=1)).replace(day=1).isoformat(),
        "End": first.isoformat(),
    }
    own = {"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": [ACCOUNT]}}
    queries = [params for operation, params in world.requests if operation == "GetCostAndUsage"]
    assert queries
    for params in queries:
        assert params["TimePeriod"] == period
        assert own in params["Filter"].get("And", [params["Filter"]])


@pytest.mark.parametrize(
    ("now", "month", "start", "end"),
    [
        (datetime(2027, 1, 1, tzinfo=UTC), "2026-12", "2026-12-01", "2027-01-01"),
        (datetime(2028, 3, 31, 23, tzinfo=UTC), "2028-02", "2028-02-01", "2028-03-01"),
    ],
)
def test_the_month_before(now: datetime, month: str, start: str, end: str) -> None:
    reader = collect.CostReader(None, ACCOUNT, now)
    assert (reader.month, reader.period) == (month, {"Start": start, "End": end})


def test_cost_pages_are_joined(world: World) -> None:
    assert world.run() == 0
    whole = world.data["cost"]
    world.stubs["GetCostAndUsage"] = cost_explorer(COSTS, page_size=1)
    assert world.run() == 0
    assert world.data["cost"] == whole


@pytest.mark.parametrize(
    ("code", "text", "status"),
    [
        ("DataUnavailableException", SECRET_TEXT, "no_data"),
        ("AccessDeniedException", "User not enabled for cost explorer access", "not_enabled"),
        ("AccessDeniedException", SECRET_TEXT, "denied"),
        ("ValidationException", SECRET_TEXT, "error"),  # such as grouping by REGION refused
        ("LimitExceededException", SECRET_TEXT, "error"),
    ],
)
def test_cost_problems(world: World, capsys, code: str, text: str, status: str) -> None:
    world.fail("GetCostAndUsage", code, text=text)
    assert world.run() == 0
    check_format(world.data)
    assert world.data["cost"]["status"] == status
    shown = capsys.readouterr().out
    assert "alice" not in shown
    assert f"Costs:       {status.replace('_', ' ')}" in shown


def test_an_account_without_costs(world: World) -> None:
    world.stubs["GetCostAndUsage"] = cost_explorer([])
    assert world.run() == 0
    assert world.data["cost"]["status"] == "no_data"
    assert world.count("GetCostAndUsage") == 1


def test_a_short_answer_is_an_error_and_not_a_lower_total(world: World) -> None:
    full, short = cost_explorer(COSTS), cost_explorer(COSTS[1:])

    def answer(params: dict[str, Any], region: str) -> Any:
        by_region = params["GroupBy"][0]["Key"] == "REGION"
        return (full if by_region else short)(params, region)

    world.stubs["GetCostAndUsage"] = answer
    assert world.run() == 0
    assert world.data["cost"]["status"] == "error"


# As the API names them, and as the console does.
LINE_TYPES = """
Usage|DiscountedUsage|Reservation applied usage|Fee|RIFee|Recurring|Recurring reservation fee
Upfront|Upfront reservation fee|SavingsPlanCoveredUsage|Savings Plan Covered Usage
SavingsPlanNegation|Savings Plan Negation|SavingsPlanRecurringFee|Savings Plan Recurring Fee
SavingsPlanUpfrontFee|Savings Plan Upfront Fee|Support|Support fee|Other
Other out-of-cycle charges
"""
ADJUSTMENT_TYPES = """
Credit|Refund|Tax|Discount|BundledDiscount|Bundled Discount|EdpDiscount
Enterprise Discount Program Discount|SppDiscount|Solution Provider Program Discount
PrivateRateDiscount|Private Rate Card Discount|Distributor Discount
"""


def names(text: str) -> list[str]:
    return text.strip().replace("\n", "|").split("|")


def read_cost(rows: list[dict[str, str]]) -> dict[str, Any]:
    """The cost part alone, without boto3."""
    answer = cost_explorer(rows)
    aws = SimpleNamespace(
        call=lambda _service, _operation, region, **params: answer(params, region)
    )
    return collect.read_cost(aws, ACCOUNT, NOW)


@pytest.mark.parametrize("name", names(LINE_TYPES))
def test_usage_and_commitment_records_are_lines(capsys, name: str) -> None:
    rows = [cost_row("global", "Amazon S3", "x", "10"), cost_row("global", "Amazon S3", "y", "5")]
    rows[1]["RECORD_TYPE"] = name
    cost = collect.clean(read_cost(rows), ACCOUNT)
    assert [one["amortized"] for one in cost["lines"]] == ["10", "5"]
    assert cost["adjustments"] == []
    assert "does not know" not in capsys.readouterr().out


@pytest.mark.parametrize("name", [*names(ADJUSTMENT_TYPES), f"New {ACCOUNT}\u200b fee"])
def test_other_records_are_adjustments(capsys, name: str) -> None:
    rows = [cost_row("global", "Amazon S3", "x", "10"), cost_row("global", "Amazon S3", "y", "5")]
    rows[1]["RECORD_TYPE"] = name
    cost = collect.clean(read_cost(rows), ACCOUNT)
    assert [one["amortized"] for one in cost["lines"]] == ["10"]
    shown = capsys.readouterr().out
    if name.startswith("New"):  # not lost, and the customer is told
        assert cost["adjustments"] == [{"type": "New ACCOUNT fee", "amount": "5"}]
        assert 'does not know this kind of cost: "New ACCOUNT fee", 5 USD' in shown
        assert ACCOUNT not in shown
    else:
        assert cost["adjustments"] == [{"type": name, "amount": "5"}]
        assert "does not know" not in shown


def test_servers_paid_with_reserved_instances_are_in_the_breakdown(world: World) -> None:
    reserved = {"RECORD_TYPE": "DiscountedUsage", "PURCHASE_TYPE": "Standard Reserved Instances"}
    rows = [
        cost_row("ap-south-1", EC2, "APS3-BoxUsage:t3.medium", "100", "720", **reserved),
        cost_row("ap-south-1", EC2, "APS3-BoxUsage:t3.large", "10", "100"),
    ]
    world.stubs["GetCostAndUsage"] = cost_explorer(rows)
    assert world.run() == 0
    cost = world.data["cost"]
    assert [one["amortized"] for one in cost["lines"]] == ["100", "10"]
    assert {one["purchase"]: one["usage"] for one in cost["servers_by_payment"]} == {
        "Standard Reserved Instances": "720",
        "On Demand Instances": "100",
    }


def breakdown_fails(params: dict[str, Any], region: str) -> Any:
    if params["GroupBy"][1]["Key"] == "PURCHASE_TYPE":
        raise aws_error("ValidationException")
    return cost_explorer(COSTS)(params, region)


def breakdown_is_short(params: dict[str, Any], region: str) -> Any:
    short = [row for row in COSTS if row["USAGE_TYPE"] != "BoxUsage"]
    rows = short if params["GroupBy"][1]["Key"] == "OPERATION" else COSTS
    return cost_explorer(rows)(params, region)


TWO_REGIONS = [
    cost_row("us-east-1", EC2, "BoxUsage:t3.micro", "1"),
    cost_row("NoRegion", EC2, "BoxUsage:t3.micro", "0"),
    cost_row("us-east-1", "Amazon S3", "x", "50"),
]


@pytest.mark.parametrize(
    ("answer", "lines"),
    [(breakdown_fails, 6), (breakdown_is_short, 6), (cost_explorer(TWO_REGIONS), 3)],
)
def test_a_problem_in_the_breakdown_keeps_the_costs(
    world: World, capsys, answer: Stub, lines: int
) -> None:
    world.stubs["GetCostAndUsage"] = answer
    assert world.run() == 0
    cost = world.data["cost"]
    assert cost["status"] == "available"
    assert len(cost["lines"]) == lines
    assert cost["servers_by_payment"] == []
    read_back(world)
    shown = capsys.readouterr().out
    assert "The costs are complete, but" in shown
    assert "alice" not in shown


@pytest.mark.parametrize("estimated", [True, False])
def test_an_estimated_month_is_mentioned(world: World, capsys, estimated: bool) -> None:
    def answer(params: dict[str, Any], region: str) -> Any:
        page = cost_explorer(COSTS)(params, region)
        page["ResultsByTime"][0]["Estimated"] = estimated
        return page

    world.stubs["GetCostAndUsage"] = answer
    assert world.run() == 0
    assert ("still an estimate" in capsys.readouterr().out) == estimated


def test_a_bill_in_another_currency_is_an_error(world: World) -> None:
    def answer(params: dict[str, Any], region: str) -> Any:
        page = cost_explorer(COSTS)(params, region)
        return json.loads(json.dumps(page).replace('"USD"', '"CNY"'))

    world.stubs["GetCostAndUsage"] = answer
    assert world.run() == 0
    assert world.data["cost"]["status"] == "error"


def test_never_more_than_fifty_cost_requests(world: World, capsys) -> None:
    rows = [cost_row(f"region-{n}", "Amazon S3", f"{n}", "1") for n in range(60)]
    world.stubs["GetCostAndUsage"] = cost_explorer(rows)
    assert world.run() == 0
    assert world.count("GetCostAndUsage") == 50
    assert world.data["cost"]["status"] == "error"
    assert world.data["cost"]["lines"] == []
    assert "more than 50 requests" in capsys.readouterr().out


@pytest.mark.parametrize(
    "error", [aws_error("ThrottlingException"), ConnectTimeoutError(endpoint_url="x")]
)
def test_cost_retries_are_counted(world: World, error: Exception) -> None:
    failures = [error, error]
    answer = cost_explorer([cost_row("global", "Amazon CloudFront", "x", "1")])

    def flaky(params: dict[str, Any], region: str) -> Any:
        if failures:
            raise failures.pop()
        return answer(params, region)

    world.stubs["GetCostAndUsage"] = flaky
    aws = collect.Aws()
    reader = collect.CostReader(aws, ACCOUNT, NOW)
    assert reader.read()["status"] == "available"
    assert reader.requests == world.count("GetCostAndUsage") == 4
    # boto3 must not add retries of its own, which would not be counted.
    assert aws._client("ce", "us-east-1").meta.config.retries["total_max_attempts"] == 1
