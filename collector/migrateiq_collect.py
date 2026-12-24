#!/usr/bin/env python3
"""MigrateIQ collector: writes a list of what runs in your AWS account, and its costs.

Run it in AWS CloudShell:  python3 migrateiq_collect.py --label Production

- It only reads. Every AWS call it can make is in ALLOWED_CALLS below.
- It sends nothing to MigrateIQ or anyone else. It writes one file, migrateiq-aws-inventory.json,
  which you can read before you upload it.
- It does not write passwords, user data, environment variables, IP addresses, file contents or any
  tag but Name.
  Account IDs are replaced with ACCOUNT.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from decimal import ROUND_UP, Decimal

import boto3
from botocore import xform_name
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

VERSION = "1.2.0"
OUTPUT = "migrateiq-aws-inventory.json"
CACHE_FOLDER = ".migrateiq-collector-cache"
CACHE_HOURS = 24
UTC = timezone.utc  # noqa: UP017 - datetime.UTC needs Python 3.11, CloudShell may have 3.9

# The complete list of AWS calls. Aws.call refuses anything else before it is sent.
ALLOWED_CALLS = frozenset(
    {
        ("sts", "GetCallerIdentity"),
        ("ec2", "DescribeRegions"),
        ("ec2", "DescribeInstances"),
        ("ec2", "DescribeVolumes"),
        ("ec2", "DescribeReservedInstances"),
        ("ec2", "DescribeNatGateways"),
        ("ec2", "DescribeAddresses"),
        ("ec2", "DescribeSnapshots"),
        ("elbv2", "DescribeLoadBalancers"),
        ("elb", "DescribeLoadBalancers"),
        ("efs", "DescribeFileSystems"),
        ("rds", "DescribeDBInstances"),
        ("rds", "DescribeDBClusters"),
        ("rds", "DescribeReservedDBInstances"),
        ("cloudwatch", "ListMetrics"),
        ("cloudwatch", "GetMetricData"),
        ("s3", "ListBuckets"),
        ("s3", "GetBucketLocation"),
        ("savingsplans", "DescribeSavingsPlans"),
        ("ce", "GetCostAndUsage"),
    }
)
# The field that carries the next page, in the request and in the response.
PAGE_TOKENS = {
    "ec2": ("NextToken", "NextToken"),
    "elb": ("Marker", "NextMarker"),
    "elbv2": ("Marker", "NextMarker"),
    "efs": ("Marker", "NextMarker"),
    "rds": ("Marker", "Marker"),
    "cloudwatch": ("NextToken", "NextToken"),
    "s3": ("ContinuationToken", "ContinuationToken"),
    "savingsplans": ("nextToken", "nextToken"),
}

MAX_COST_REQUESTS = 50
MAX_METRICS = 50_000
COST_REQUEST_USD = Decimal("0.01")
METRIC_USD = Decimal("0.00001")

# What the file can hold (docs/aws-inventory-format.md).
MAX_FILE_BYTES = 10 * 1024 * 1024
LIMITS = {
    "regions": 60,
    "servers": 5_000,
    "disks": 20_000,
    "databases": 2_000,
    "buckets": 10_000,
    "commitments": 2_000,
    "load_balancers": 5_000,
    "nat_gateways": 5_000,
    "addresses": 5_000,
    "snapshots": 60,  # one entry for each Region
    "file_systems": 5_000,
}
MAX_UNUSED_SNAPSHOTS = 200  # named for each Region, the oldest. All are counted.
UNUSED_SNAPSHOT_DAYS = 90
COST_LIMITS = {"lines": 20_000, "adjustments": 50, "servers_by_payment": 5_000}
MAX_ATTACHMENTS = 16
MAX_STORAGE_CLASSES = 50
SHORT_TEXT = 64
LONG_TEXT = 256
LONG_FIELDS = {
    "cluster_id",
    "description",
    "id",
    "name",
    "operation",
    "platform",
    "product",
    "purchase",
    "service",
    "usage_type",
}

METRIC_QUERIES = 500  # per GetMetricData request
METRIC_POINTS = 100_800  # per GetMetricData request

EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException", "RequestExpired"}
THROTTLE_CODES = {
    "LimitExceededException",
    "RequestLimitExceeded",
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
}


class Stop(Exception):  # noqa: N818 - not an error in the program
    """Ends the run. The text is shown to the customer, so it is always ours, never from AWS."""


class CostProblem(Exception):  # noqa: N818
    """Costs cannot be read. `status` is the value for the file."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def say(text=""):
    print(text, flush=True)


def error_code(error):
    """A short code. AWS's own message is never shown, because it holds ARNs and account IDs."""
    code = type(error).__name__
    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", ""))
    return code if re.fullmatch(r"[A-Za-z][A-Za-z0-9.]{0,63}", code) else "unknown"


# --- AWS access -------------------------------------------------------------------------------


class Aws:
    """The only way to AWS in this program."""

    def __init__(self):
        self._session = boto3.session.Session()
        self._clients = {}
        self._lock = threading.Lock()
        self._metrics = 0

    def home_region(self):
        return self._session.region_name

    def _client(self, service, region):
        with self._lock:  # creating clients is not thread-safe
            if (service, region) not in self._clients:
                # Cost Explorer charges per request, so CostReader does its own, counted, retries.
                retries = {"mode": "standard", "total_max_attempts": 1 if service == "ce" else 6}
                config = Config(connect_timeout=10, read_timeout=60, retries=retries)
                self._clients[service, region] = self._session.client(
                    service, region_name=region, config=config
                )
            return self._clients[service, region]

    def call(self, service, operation, region, **params):
        if (service, operation) not in ALLOWED_CALLS:
            raise Stop("Stopped: the collector tried a call that is not on its list.")
        try:
            return getattr(self._client(service, region), xform_name(operation))(**params)
        except ClientError as error:
            if error_code(error) in EXPIRED_CODES:
                raise Stop(
                    "Your AWS session has expired. Sign in again and run the same command. "
                    "Regions that are finished will not be read again."
                ) from None
            raise

    def pages(self, service, operation, region, **params):
        token_name, next_name = PAGE_TOKENS[service]
        while True:
            page = self.call(service, operation, region, **params)
            yield page
            if not page.get(next_name):
                return
            params[token_name] = page[next_name]

    def count_metrics(self, number):
        with self._lock:
            self._metrics += number
            if self._metrics > MAX_METRICS:
                raise RuntimeError("over the limit for CloudWatch metrics")


# --- Values -----------------------------------------------------------------------------------


def time_text(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def decimal_text(value):
    """A decimal string: no exponent, at most 12 digits before and 10 after the point."""
    number = Decimal(value)
    if not number.is_finite() or abs(number) >= 10**12:
        raise ValueError("amount out of range")
    text = format(number.quantize(Decimal("1E-10")), "f").rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


# Control characters, invisible formatting, broken halves of characters and line separators.
INVISIBLE = {"Cc", "Cf", "Cs", "Zl", "Zp"}


def visible(text):
    return "".join(one for one in text if unicodedata.category(one) not in INVISIBLE)


# Numbers written as text. A usage of 123456789012 is not an account ID.
NUMBER_FIELDS = {"amortized", "net_amortized", "usage", "amount", "hourly_commitment"}
RESOURCE_ID = re.compile(r"(i|vol|snap|nat|eipalloc|fs)-([0-9a-f]{8}|[0-9a-f]{17})")
ACCOUNT_NUMBER = re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])")


def clean(value, account, field=""):
    """Remove invisible characters and account IDs from every text, and shorten what is too long."""
    if isinstance(value, dict):
        return {
            key: item if key in NUMBER_FIELDS else clean(item, account, key)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [clean(item, account, field) for item in value]
    if isinstance(value, str) and not RESOURCE_ID.fullmatch(value):
        text = ACCOUNT_NUMBER.sub("ACCOUNT", visible(value).replace(account, "ACCOUNT"))
        return text[: LONG_TEXT if field in LONG_FIELDS else SHORT_TEXT]
    return value


# --- CloudWatch -------------------------------------------------------------------------------


def metric(namespace, name, **dimensions):
    return {
        "Namespace": namespace,
        "MetricName": name,
        "Dimensions": [{"Name": key, "Value": value} for key, value in dimensions.items()],
    }


class MetricJob:
    """Metrics to read for one part of a Region. They are counted before any is requested.

    `wanted` is a list of (key, metric, statistic). store(key, values, times) gets each complete
    one, newest value first.
    """

    def __init__(self, part, wanted, end, hours, period, store):
        self.part = part
        self.wanted = wanted
        self.end = end
        self.start = end - timedelta(hours=hours)
        self.period = period
        self.points = hours * 3600 // period
        self.store = store

    def read(self, aws, region):
        """Raises at the end if any metric was incomplete. The complete ones are kept."""
        size = min(METRIC_QUERIES, METRIC_POINTS // self.points)
        incomplete = False
        for offset in range(0, len(self.wanted), size):
            batch = self.wanted[offset : offset + size]
            aws.count_metrics(len(batch))
            queries = [
                {
                    "Id": f"q{number}",
                    "MetricStat": {"Metric": one, "Period": self.period, "Stat": statistic},
                }
                for number, (_, one, statistic) in enumerate(batch)
            ]
            values = {query["Id"]: [] for query in queries}
            times = {query["Id"]: [] for query in queries}
            status = {}
            for page in aws.pages(
                "cloudwatch",
                "GetMetricData",
                region,
                MetricDataQueries=queries,
                StartTime=self.start,
                EndTime=self.end,
                ScanBy="TimestampDescending",
                MaxDatapoints=METRIC_POINTS,
            ):
                for result in page["MetricDataResults"]:
                    values[result["Id"]].extend(result["Values"])
                    times[result["Id"]].extend(result["Timestamps"])
                    status[result["Id"]] = result["StatusCode"]
            for number, (key, _, _) in enumerate(batch):
                if status.get(f"q{number}") == "Complete":
                    self.store(key, values[f"q{number}"], times[f"q{number}"])
                else:
                    incomplete = True
        if incomplete:
            raise RuntimeError("CloudWatch returned incomplete data")


def percent(value):
    return round(min(max(value, 0.0), 100.0), 4)


def usage_job(field, metrics, now):
    """Sets item[field] to the usage of the last 14 days. `metrics` is a list of (item, metric)."""
    found = {}

    def store(key, values, _times):
        found[key] = values
        number = key[0]
        averages = found.get((number, "Average"))
        highest = sorted(found.get((number, "Maximum"), []))
        if averages and highest:
            metrics[number][0][field] = {
                "hours": len(averages),
                "average": percent(sum(averages) / len(averages)),
                # 95th percentile, nearest rank
                "p95": percent(highest[(95 * len(highest) + 99) // 100 - 1]),
                "maximum": percent(highest[-1]),
            }

    wanted = [
        ((number, statistic), one, statistic)
        for number, (_, one) in enumerate(metrics)
        for statistic in ("Average", "Maximum")
    ]
    end = now.replace(minute=0, second=0, microsecond=0)
    return MetricJob(field, wanted, end, 14 * 24, 3600, store)


def memory_metrics(aws, region, running):
    """The CloudWatch agent's memory metric of each running server that has one."""
    best = {}
    for page in aws.pages(
        "cloudwatch", "ListMetrics", region, Namespace="CWAgent", MetricName="mem_used_percent"
    ):
        for one in page["Metrics"]:
            dimensions = {item["Name"]: item["Value"] for item in one["Dimensions"]}
            server = running.get(dimensions.get("InstanceId"))
            if server is None:
                continue
            # After a resize the old metric stays listed for two weeks: prefer the current type.
            old = dimensions.get("InstanceType", server["type"]) != server["type"]
            rank = (old, len(dimensions), sorted(dimensions.items()))
            if server["id"] not in best or rank < best[server["id"]][0]:
                best[server["id"]] = (rank, metric("CWAgent", "mem_used_percent", **dimensions))
    return [(running[server_id], one) for server_id, (_, one) in best.items()]


def aurora_job(clusters, now):
    def store(number, values, _times):
        if values:
            clusters[number]["storage_gib"] = round(values[0] / 1024**3, 2)

    wanted = [
        (number, metric("AWS/RDS", "VolumeBytesUsed", DBClusterIdentifier=one["id"]), "Average")
        for number, one in enumerate(clusters)
    ]
    end = now.replace(minute=0, second=0, microsecond=0)
    return MetricJob("databases", wanted, end, 24, 3600, store)


def traffic_job(metrics, now):
    """Sets item["traffic"] to the bytes of the last 14 days. `metrics` is [(item, metrics)]."""
    found = {}

    def store(key, values, _times):
        found[key] = values
        number = key[0]
        parts = [found.get((number, part)) for part in range(len(metrics[number][1]))]
        if None not in parts:
            metrics[number][0]["traffic"] = {
                "hours": min(len(part) for part in parts),
                "bytes": round(sum(sum(part) for part in parts)),
            }

    wanted = [
        ((number, part), one, "Sum")
        for number, (_, several) in enumerate(metrics)
        for part, one in enumerate(several)
    ]
    end = now.replace(minute=0, second=0, microsecond=0)
    return MetricJob("traffic", wanted, end, 14 * 24, 3600, store)


def bucket_job(aws, region, buckets, now):
    by_name = {one["name"]: one for one in buckets}
    metrics = {
        (name, "AllStorageTypes"): metric(
            "AWS/S3", "NumberOfObjects", BucketName=name, StorageType="AllStorageTypes"
        )
        for name in by_name
    }
    for page in aws.pages(
        "cloudwatch", "ListMetrics", region, Namespace="AWS/S3", MetricName="BucketSizeBytes"
    ):
        for one in page["Metrics"]:
            dimensions = {item["Name"]: item["Value"] for item in one["Dimensions"]}
            name, storage = dimensions.get("BucketName"), dimensions.get("StorageType")
            if name in by_name and storage:
                metrics[name, storage] = metric(
                    "AWS/S3", "BucketSizeBytes", BucketName=name, StorageType=storage
                )

    newest = {}

    def store(key, values, times):
        name, storage = key
        if values and storage == "AllStorageTypes":
            by_name[name]["objects"] = int(values[0])
        elif values:
            # A class that is empty now stops reporting. Its last size must not count.
            if name not in newest or times[0] > newest[name]:
                newest[name] = times[0]
                by_name[name]["storage"] = []
            if times[0] == newest[name]:
                by_name[name]["storage"].append({"class": storage, "size_bytes": int(values[0])})

    wanted = [(key, one, "Average") for key, one in metrics.items()]
    # AWS measures once a day, and the figure can arrive two days late.
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return MetricJob("buckets", wanted, end, 5 * 24, 86_400, store)


# --- Lists of resources -----------------------------------------------------------------------


def read_servers(aws, region):
    servers = []
    for page in aws.pages("ec2", "DescribeInstances", region, MaxResults=1000):
        for reservation in page["Reservations"]:
            for one in reservation["Instances"]:
                if one["State"]["Name"] == "terminated":
                    continue
                names = [tag["Value"] for tag in one.get("Tags", []) if tag["Key"] == "Name"]
                lifecycle = one.get("InstanceLifecycle", "on-demand")
                servers.append(
                    {
                        "id": one["InstanceId"],
                        "name": visible("".join(names)).strip() or None,
                        "region": region,
                        "state": one["State"]["Name"],
                        "type": one["InstanceType"],
                        "platform": one.get("PlatformDetails") or "unknown",
                        "operation": one.get("UsageOperation") or "unknown",
                        "tenancy": one["Placement"].get("Tenancy", "default"),
                        "lifecycle": lifecycle if lifecycle in ("on-demand", "spot") else "other",
                        "launched_at": time_text(one["LaunchTime"]),
                        "cpu": None,
                        "memory": None,
                    }
                )
    return servers


def read_disks(aws, region):
    return [
        {
            "id": one["VolumeId"],
            "region": region,
            "type": one["VolumeType"],
            "size_gib": one["Size"],
            "iops": one.get("Iops"),
            "throughput_mibps": one.get("Throughput"),
            "state": one["State"],
            "created_at": time_text(one["CreateTime"]) if one.get("CreateTime") else None,
            "attached_to": [
                item["InstanceId"] for item in one.get("Attachments", []) if item.get("InstanceId")
            ],
        }
        for page in aws.pages("ec2", "DescribeVolumes", region, MaxResults=500)
        for one in page["Volumes"]
    ]


def database(one, region, kind):
    instance = kind == "instance"
    # RDS gives none while an instance is being created.
    created = one.get("InstanceCreateTime" if instance else "ClusterCreateTime")
    return {
        "id": one["DBInstanceIdentifier" if instance else "DBClusterIdentifier"],
        "kind": kind,
        "cluster_id": one.get("DBClusterIdentifier") if instance else None,
        "region": region,
        "engine": one["Engine"],
        "engine_version": one["EngineVersion"],
        "status": one["DBInstanceStatus" if instance else "Status"],
        "created_at": time_text(created) if created else None,
        "class": one["DBInstanceClass"] if instance else one.get("DBClusterInstanceClass"),
        "multi_az": bool(one.get("MultiAZ")),
        "licence": one.get("LicenseModel"),
        "storage_type": one.get("StorageType"),
        # Not the real size for Aurora. That comes from CloudWatch, for the cluster.
        "storage_gib": None if is_aurora(one["Engine"]) else one.get("AllocatedStorage"),
        "iops": one.get("Iops"),
        "throughput_mibps": one.get("StorageThroughput"),
        "cpu": None,
    }


def is_aurora(engine):
    return engine.startswith("aurora")


def is_rds(engine):
    """The RDS calls list DocumentDB and Neptune too, which are other services."""
    return engine not in ("docdb", "neptune")


def read_database_instances(aws, region):
    return [
        database(one, region, "instance")
        for page in aws.pages("rds", "DescribeDBInstances", region)
        for one in page["DBInstances"]
        if is_rds(one["Engine"])
    ]


def read_database_clusters(aws, region):
    return [
        database(one, region, "cluster")
        for page in aws.pages("rds", "DescribeDBClusters", region)
        for one in page["DBClusters"]
        if is_rds(one["Engine"])
    ]


# The types of load balancer, and where CloudWatch keeps their metrics.
BALANCERS = {
    "application": "AWS/ApplicationELB",
    "network": "AWS/NetworkELB",
    "gateway": "AWS/GatewayELB",
}


def read_load_balancers(aws, region):
    """[(load balancer, its traffic metrics)]"""
    found = []
    for page in aws.pages("elbv2", "DescribeLoadBalancers", region):
        for one in page["LoadBalancers"]:
            if one["Type"] not in BALANCERS:
                continue
            item = balancer(one, region, one["Type"], one["State"]["Code"])
            # CloudWatch names it by the end of its ARN, which is not kept.
            name = one["LoadBalancerArn"].split(":loadbalancer/", 1)[1]
            found.append(
                (item, [metric(BALANCERS[one["Type"]], "ProcessedBytes", LoadBalancer=name)])
            )
    return found


def read_classic_load_balancers(aws, region):
    return [
        (
            balancer(one, region, "classic", "active"),
            [
                metric(
                    "AWS/ELB", "EstimatedProcessedBytes", LoadBalancerName=one["LoadBalancerName"]
                )
            ],
        )
        for page in aws.pages("elb", "DescribeLoadBalancers", region)
        for one in page["LoadBalancerDescriptions"]
    ]


def balancer(one, region, kind, state):
    return {
        "name": one["LoadBalancerName"],
        "type": kind,
        "region": region,
        "internet_facing": one.get("Scheme") == "internet-facing",
        "state": state,
        "created_at": time_text(one["CreatedTime"]),
        "traffic": None,
    }


def read_nat_gateways(aws, region):
    """[(NAT gateway, its traffic metrics)]"""
    found = []
    for page in aws.pages("ec2", "DescribeNatGateways", region, MaxResults=1000):
        for one in page["NatGateways"]:
            if one["State"] in ("deleted", "failed"):
                continue
            item = {
                "id": one["NatGatewayId"],
                "region": region,
                "public": one.get("ConnectivityType", "public") == "public",
                # One gateway for all zones. An older boto3 does not name these.
                "regional": one.get("AvailabilityMode") == "regional",
                "state": one["State"],
                "created_at": time_text(one["CreateTime"]),
                "traffic": None,
            }
            names = ("BytesOutToDestination", "BytesOutToSource")
            metrics = [metric("AWS/NATGateway", name, NatGatewayId=item["id"]) for name in names]
            found.append((item, metrics))
    return found


def read_addresses(aws, region):
    """The Elastic IP addresses that AWS charges for. The addresses themselves are not kept."""
    return [
        {
            "id": one["AllocationId"],
            "region": region,
            "attached": bool(one.get("AssociationId")),
            "server": one.get("InstanceId") or None,
        }
        for one in aws.call("ec2", "DescribeAddresses", region)["Addresses"]
        # In another pool they can be the customer's own, which cost nothing.
        if one.get("AllocationId") and one.get("PublicIpv4Pool", "amazon") == "amazon"
    ]


# A copy has a made-up disk ID. A snapshot of a machine image is needed as long as the image, and
# AWS Backup deletes its own.
NOT_UNUSED = (
    "[Copied ",
    "Copied for ",
    "Created by CreateImage",
    "Created by AWS-VMImport",
    "Auto-created snapshot for AMI",
    "This snapshot is created by the AWS Backup service",
)


def read_snapshots(aws, region, disks, now):
    """How many there are, and the old ones whose disk is gone."""
    if disks is None:
        raise RuntimeError("cannot tell which disks are gone")
    known = {one["id"] for one in disks}
    before = now - timedelta(days=UNUSED_SNAPSHOT_DAYS)
    seen = set()
    unused = []
    for page in aws.pages("ec2", "DescribeSnapshots", region, OwnerIds=["self"], MaxResults=1000):
        for one in page["Snapshots"]:
            if one["SnapshotId"] in seen:
                continue
            seen.add(one["SnapshotId"])
            disk = one.get("VolumeId") or "vol-ffffffff"
            if (
                one["State"] == "completed"
                and one["StartTime"] < before
                and disk not in known
                and disk != "vol-ffffffff"
                and not one.get("Description", "").startswith(NOT_UNUSED)
            ):
                unused.append(
                    {
                        "id": one["SnapshotId"],
                        "disk_gib": one["VolumeSize"],
                        # Everything in it, not only what it added. An older boto3 lacks it.
                        "full_bytes": one.get("FullSnapshotSizeInBytes"),
                        "archived": one.get("StorageTier") == "archive",
                        "started_at": time_text(one["StartTime"]),
                    }
                )
    unused.sort(key=lambda one: (one["started_at"], one["id"]))
    return [
        {
            "region": region,
            "count": len(seen),
            "unused_count": len(unused),
            "unused_disk_gib": sum(one["disk_gib"] for one in unused),
            "unused": unused[:MAX_UNUSED_SNAPSHOTS],
        }
    ]


def read_file_systems(aws, region):
    found = []
    for page in aws.pages("efs", "DescribeFileSystems", region):
        for one in page["FileSystems"]:
            if one["LifeCycleState"] in ("deleting", "deleted"):
                continue
            size = one["SizeInBytes"]
            colder = {
                "infrequent_bytes": size.get("ValueInIA") or 0,
                "archive_bytes": size.get("ValueInArchive") or 0,
            }
            found.append(
                {
                    "id": one["FileSystemId"],
                    "name": visible(one.get("Name") or "").strip() or None,
                    "region": region,
                    "one_zone": bool(one.get("AvailabilityZoneName")),
                    "standard_bytes": max(size["Value"] - sum(colder.values()), 0),
                    **colder,
                    "throughput_mode": one.get("ThroughputMode", "bursting"),
                    "provisioned_mibps": one.get("ProvisionedThroughputInMibps"),
                    "created_at": time_text(one["CreationTime"]),
                }
            )
    return found


def read_reserved_servers(aws, region):
    answer = aws.call(
        "ec2",
        "DescribeReservedInstances",
        region,
        Filters=[{"Name": "state", "Values": ["active"]}],
    )
    return [
        {
            "kind": "reserved_server",
            "region": region,
            "description": one["InstanceType"],
            "product": one["ProductDescription"],
            "count": one["InstanceCount"],
            "hourly_commitment": None,
            "payment": one["OfferingType"],
            "ends_at": time_text(one["End"]) if one.get("End") else None,
        }
        for one in answer["ReservedInstances"]
    ]


def read_reserved_databases(aws, region):
    return [
        {
            "kind": "reserved_database",
            "region": region,
            "description": one["DBInstanceClass"],
            "product": one["ProductDescription"],
            "count": one["DBInstanceCount"],
            "hourly_commitment": None,
            "payment": one["OfferingType"],
            "ends_at": time_text(one["StartTime"] + timedelta(seconds=one["Duration"])),
        }
        for page in aws.pages("rds", "DescribeReservedDBInstances", region)
        for one in page["ReservedDBInstances"]
        if one["State"] == "active"
    ]


def read_savings_plans(aws, regions):
    return [
        {
            "kind": "savings_plan",
            # Empty for plans that cover every Region.
            "region": one["region"] if one.get("region") in regions else None,
            "description": one["savingsPlanType"],
            "product": None,
            "count": None,
            "hourly_commitment": decimal_text(one["commitment"]),
            "payment": one["paymentOption"],
            # AWS gives this one as text, such as 2027-01-01T00:00:00.000Z
            "ends_at": one["end"][:19] + "Z" if one.get("end") else None,
        }
        for page in aws.pages(
            "savingsplans", "DescribeSavingsPlans", "us-east-1", states=["active"]
        )
        for one in page["savingsPlans"]
    ]


# --- One Region -------------------------------------------------------------------------------


def attempt(unread, part, where, read, *args):
    """Run one part. If it fails, note it, tell the customer and continue."""
    try:
        return read(*args)
    except Stop:
        raise
    except Exception as error:
        unread.add(part)
        say(f"  {where}: could not read {part} ({error_code(error)})")
        return []


def list_region(aws, region, bucket_names, now):
    """What is in the Region, and the CloudWatch jobs that will complete it."""
    unread = set()

    def part(name, read, *args):
        return attempt(unread, name, region, read, aws, region, *args)

    servers = part("servers", read_servers)
    disks = part("disks", read_disks)
    instances = part("databases", read_database_instances)
    clusters = part("databases", read_database_clusters)
    commitments = part("commitments", read_reserved_servers)
    commitments += part("commitments", read_reserved_databases)
    balancers = part("load_balancers", read_load_balancers)
    balancers += part("load_balancers", read_classic_load_balancers)
    gateways = part("nat_gateways", read_nat_gateways)
    addresses = part("addresses", read_addresses)
    snapshots = part("snapshots", read_snapshots, None if "disks" in unread else disks, now)
    file_systems = part("file_systems", read_file_systems)
    buckets = [
        {"name": name, "region": region, "storage": [], "objects": None} for name in bucket_names
    ]

    running = {one["id"]: one for one in servers if one["state"] == "running"}
    cpu = [
        (one, metric("AWS/EC2", "CPUUtilization", InstanceId=one["id"])) for one in running.values()
    ] + [
        (one, metric("AWS/RDS", "CPUUtilization", DBInstanceIdentifier=one["id"]))
        for one in instances
        if one["status"] != "stopped"
    ]
    jobs = [
        usage_job("cpu", cpu, now),
        aurora_job([one for one in clusters if is_aurora(one["engine"])], now),
        # The metrics of a regional gateway are kept for each zone, whose names are not known here.
        traffic_job(balancers + [one for one in gateways if not one[0]["regional"]], now),
    ]
    if running:
        jobs.append(usage_job("memory", part("memory", memory_metrics, running), now))
    if buckets:
        found = part("buckets", bucket_job, buckets, now)
        jobs += [found] if found else []

    data = {
        "servers": servers,
        "disks": disks,
        "databases": instances + clusters,
        "buckets": buckets,
        "commitments": commitments,
        "load_balancers": [one for one, _ in balancers],
        "nat_gateways": [one for one, _ in gateways],
        "addresses": addresses,
        "snapshots": snapshots,
        "file_systems": file_systems,
    }
    return data, unread, jobs


def finish_region(aws, region, data, unread, jobs):
    for job in jobs:
        attempt(unread, job.part, region, job.read, aws, region)
    return {"regions": [{"region": region, "unread": sorted(unread)}], **data}


# --- The whole account ------------------------------------------------------------------------


def read_identity(aws):
    try:
        identity = aws.call("sts", "GetCallerIdentity", "us-east-1")
    except NoCredentialsError:
        raise Stop(
            "No AWS sign-in found. Open AWS CloudShell in the AWS console and run it there."
        ) from None
    except (ClientError, BotoCoreError) as error:
        raise Stop(f"AWS did not accept the sign-in ({error_code(error)}).") from None
    if identity["Arn"].split(":")[1] != "aws":
        raise Stop("AWS GovCloud and AWS China accounts are not supported.")
    return identity["Account"]


def read_region_names(aws):
    code = ""
    for home in sorted({aws.home_region() or "us-east-1", "us-east-1"}):
        try:
            found = aws.call("ec2", "DescribeRegions", home)["Regions"]
            return sorted(one["RegionName"] for one in found)
        except (ClientError, BotoCoreError) as error:
            code = error_code(error)
    raise Stop(
        f"EC2 did not give the list of Regions ({code}). Nothing was written. "
        "Check that you may use ec2:DescribeRegions, then run the collector again."
    )


def read_buckets(aws, pool):
    """[(bucket name, Region or None)]"""
    # An older boto3 ignores MaxBuckets. AWS then lists all buckets at once, without Regions.
    pages = list(aws.pages("s3", "ListBuckets", "us-east-1", MaxBuckets=1000))

    def locate(bucket):
        if bucket.get("BucketRegion"):
            return bucket["Name"], bucket["BucketRegion"]
        try:
            answer = aws.call("s3", "GetBucketLocation", "us-east-1", Bucket=bucket["Name"])
        except (ClientError, BotoCoreError):
            return bucket["Name"], None
        region = answer.get("LocationConstraint") or "us-east-1"
        return bucket["Name"], "eu-west-1" if region == "EU" else region

    return list(pool.map(locate, [bucket for page in pages for bucket in page["Buckets"]]))


def read_inventory(aws, account, cache, now):
    """The lists of every enabled Region, a few Regions at a time."""
    names = read_region_names(aws)
    result = {name: [] for name in LIMITS}
    everywhere = set()  # parts that are not per Region, so a failure counts for all of them
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        located = attempt(everywhere, "buckets", "S3", read_buckets, aws, pool)
        plans = attempt(everywhere, "commitments", "Savings Plans", read_savings_plans, aws, names)

        listing = {}
        for region in names:
            buckets = [name for name, where in located if where == region]
            saved = cache.load(region)
            # Read it again if buckets were found that the earlier run did not know of.
            if saved and (
                "buckets" in everywhere
                or sorted(clean(buckets, account, "name"))
                == sorted(one["name"] for one in saved["buckets"])
            ):
                say(f"  {region}: already read, not read again")
                for key, items in saved.items():
                    result[key] += items
            else:
                listing[region] = pool.submit(list_region, aws, region, buckets, now)
        listed = {region: future.result() for region, future in listing.items()}

        metrics = sum(len(job.wanted) for _, _, jobs in listed.values() for job in jobs)
        say(f"CloudWatch: {metrics:,} metrics to read, about {usd(metrics * METRIC_USD)} USD")
        if metrics > MAX_METRICS:
            say(f"  Only {MAX_METRICS:,} are read. Regions with missing figures are listed below.")

        reading = {
            pool.submit(finish_region, aws, region, *parts): region
            for region, parts in listed.items()
        }
        for done in as_completed(reading):
            data = clean(done.result(), account)
            if not data["regions"][0]["unread"] and "buckets" not in everywhere:
                cache.save(reading[done], data)
            for key, items in data.items():
                result[key] += items
            say(f"  {reading[done]}: done")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    result["buckets"] += [
        {"name": name, "region": where, "storage": [], "objects": None}
        for name, where in located
        if where not in names
    ]
    result["commitments"] = [
        one
        for one in result["commitments"] + plans
        if one["ends_at"] is None or one["ends_at"] > time_text(now)
    ]
    for one in result["regions"]:
        one["unread"] = sorted(everywhere.union(one["unread"]))
    result["regions"].sort(key=lambda one: one["region"])
    for name in ("servers", "disks", "databases", "nat_gateways", "addresses", "file_systems"):
        result[name].sort(key=lambda one: (one["region"], one["id"]))
    result["load_balancers"].sort(key=lambda one: (one["region"], one["name"], one["type"]))
    result["snapshots"].sort(key=lambda one: one["region"])
    result["buckets"].sort(key=lambda one: one["name"])
    result["commitments"].sort(key=lambda one: (one["kind"], one["region"] or ""))
    return result


# --- Costs ------------------------------------------------------------------------------------

EC2_SERVICE = "Amazon Elastic Compute Cloud - Compute"
# Usage types counted in instance hours, such as APS3-BoxUsage:t3.medium.
INSTANCE_HOURS = re.compile(r"(^|-)(BoxUsage|SpotUsage|DedicatedUsage|HostBoxUsage|SchedUsage)\b")
# Record types that are usage or commitment fees, in lower case without spaces. AWS has two names
# for some: DiscountedUsage is "Reservation applied usage" in the console.
LINE_TYPES = {
    "usage",
    "discountedusage",
    "reservationappliedusage",
    "fee",
    "rifee",
    "recurring",
    "recurringreservationfee",
    "upfront",
    "upfrontreservationfee",
    "savingsplancoveredusage",
    "savingsplannegation",
    "savingsplanrecurringfee",
    "savingsplanupfrontfee",
    "support",
    "supportfee",
    "other",
    "otherout-of-cyclecharges",
}
ADJUSTMENT_TYPES = {"credit", "refund", "tax"}  # and every type that ends in "discount"
NO_REGION = "NoRegion"  # Cost Explorer's group name for costs without a Region


def is_line(record_type):
    return record_type.lower().replace(" ", "") in LINE_TYPES


def is_known_adjustment(record_type):
    name = record_type.lower().replace(" ", "")
    return name in ADJUSTMENT_TYPES or name.endswith("discount")


def one_of(dimension, values):
    return {"Dimensions": {"Key": dimension, "Values": sorted(values)}}


class CostReader:
    def __init__(self, aws, account, now):
        self.aws = aws
        self.account = account
        end = now.date().replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
        self.month = start.strftime("%Y-%m")
        self.period = {"Start": start.isoformat(), "End": end.isoformat()}
        self.requests = 0
        self.estimated = False

    def request(self, **params):
        """One page. Every attempt counts, because AWS may charge for each."""
        for retry in range(3):
            if self.requests >= MAX_COST_REQUESTS:
                raise CostProblem("error", f"it needs more than {MAX_COST_REQUESTS} requests")
            self.requests += 1
            try:
                return self.aws.call("ce", "GetCostAndUsage", "us-east-1", **params)
            except ClientError as error:
                if error_code(error) not in THROTTLE_CODES or retry == 2:
                    raise
            except BotoCoreError:
                if retry == 2:
                    raise
            time.sleep(2 ** (retry + 1))

    def groups(self, first, second, *conditions):
        """[(first, second, amortized, net amortized or None, usage)] for two dimensions."""
        # A management account sees its members' costs too, so every query names this account.
        conditions = [one_of("LINKED_ACCOUNT", [self.account]), *conditions]
        params = {
            "TimePeriod": self.period,
            "Granularity": "MONTHLY",
            "Metrics": ["AmortizedCost", "NetAmortizedCost", "UsageQuantity"],
            "GroupBy": [{"Type": "DIMENSION", "Key": key} for key in (first, second)],
            "Filter": {"And": conditions} if len(conditions) > 1 else conditions[0],
        }
        rows = []
        while True:
            page = self.request(**params)
            for result in page["ResultsByTime"]:
                self.estimated = self.estimated or result.get("Estimated", False)
                for group in result["Groups"]:
                    metrics = group["Metrics"]
                    if metrics["AmortizedCost"]["Unit"] != "USD":
                        raise CostProblem("error", "the bill is not in USD")
                    net = metrics.get("NetAmortizedCost")
                    rows.append(
                        (
                            group["Keys"][0] or (NO_REGION if first == "REGION" else "unknown"),
                            group["Keys"][1] or "unknown",
                            Decimal(metrics["AmortizedCost"]["Amount"]),
                            Decimal(net["Amount"]) if net else None,
                            Decimal(metrics["UsageQuantity"]["Amount"]),
                        )
                    )
            if not page.get("NextPageToken"):
                return rows
            params["NextPageToken"] = page["NextPageToken"]

    def read(self):
        totals = self.groups("REGION", "RECORD_TYPE")
        if not totals:
            raise CostProblem("no_data", "there are no costs for last month")
        adjustments = {}
        for _, record_type, amortized, _, _ in totals:
            if not is_line(record_type):
                adjustments[record_type] = adjustments.get(record_type, 0) + amortized
        for name, amount in adjustments.items():
            if not is_known_adjustment(name):
                # Kept apart under its own name, so that it is neither lost nor taken for usage.
                shown = clean(name, self.account)
                say(f'  This version does not know this kind of cost: "{shown}", {amount} USD.')
                say("  It is listed as an adjustment and is not in the cost of any service.")
        charges = [row for row in totals if row[1] not in adjustments]
        no_adjustments = [{"Not": one_of("RECORD_TYPE", adjustments)}] if adjustments else []

        lines = []
        regions = {row[0] for row in charges}
        for region in sorted(regions):
            condition = [one_of("REGION", [region])]
            if region == NO_REGION:
                # May not work as a value to filter on: ask for all that is in no other Region.
                others = regions - {region}
                condition = [{"Not": one_of("REGION", others)}] if others else []
            rows = self.groups("SERVICE", "USAGE_TYPE", *condition, *no_adjustments)
            lines += [(region, *row) for row in rows]
        check_total("the lines", [row[3] for row in lines], [row[2] for row in charges])

        return {
            "status": "available",
            "month": self.month,
            "currency": "USD",
            "lines": [
                {
                    "region": region,
                    "service": service,
                    "usage_type": usage_type,
                    "amortized": decimal_text(amortized),
                    "net_amortized": None if net is None else decimal_text(net),
                    "usage": decimal_text(usage),
                }
                for region, service, usage_type, amortized, net, usage in lines
            ],
            "adjustments": [
                {"type": name, "amount": decimal_text(amount)}
                for name, amount in sorted(adjustments.items())
            ],
            "servers_by_payment": self.breakdown(lines, no_adjustments),
        }

    def breakdown(self, lines, no_adjustments):
        """An extra. Without it the costs are still complete, so a problem does not lose them."""
        try:
            return self.servers_by_payment(lines, no_adjustments)
        except Stop:
            raise
        except Exception as error:
            say("  The costs are complete, but not the part on how servers were paid for:")
            say(f"  {cost_problem(error).reason}")
            return []

    def servers_by_payment(self, lines, no_adjustments):
        """Instance hours by operating system and by how they were paid for."""
        regions = {}  # The usage type names the Region, so the Region needs no query of its own.
        for region, service, usage_type, *_ in lines:
            if service == EC2_SERVICE and INSTANCE_HOURS.search(usage_type):
                regions.setdefault(usage_type, set()).add(region)
        if not regions:
            return []
        if any(len(found) > 1 for found in regions.values()):
            raise CostProblem(
                "error", "Cost Explorer lists the same server hours in more than one Region"
            )

        conditions = [one_of("SERVICE", [EC2_SERVICE]), *no_adjustments]
        by_purchase = self.groups("USAGE_TYPE", "PURCHASE_TYPE", *conditions)
        by_purchase = [row for row in by_purchase if row[0] in regions]
        found = []
        for purchase in sorted({row[1] for row in by_purchase}):
            paid_so = one_of("PURCHASE_TYPE", [purchase])
            rows = self.groups("USAGE_TYPE", "OPERATION", *conditions, paid_so)
            found += [(purchase, *row) for row in rows if row[0] in regions]
        check_total("the server hours", [row[5] for row in found], [row[4] for row in by_purchase])
        return [
            {
                "region": next(iter(regions[usage_type])),
                "usage_type": usage_type,
                "operation": operation,
                "purchase": purchase,
                "amortized": decimal_text(amortized),
                "usage": decimal_text(usage),
            }
            for purchase, usage_type, operation, amortized, _, usage in found
        ]


def check_total(what, parts, whole):
    """A query that misses something must not give a total that is silently too low."""
    if abs(sum(parts) - sum(whole)) > max(Decimal("0.01"), abs(sum(whole)) / 1000):
        raise CostProblem("error", f"{what} do not add up to the total")


def cost_problem(error):
    if isinstance(error, CostProblem):
        return error
    code = error_code(error)
    if code == "DataUnavailableException":
        return CostProblem("no_data", "Cost Explorer has no data for last month yet")
    if code.startswith("AccessDenied"):
        # The code is the same for both, so AWS's text decides. It is not shown.
        if "not enabled for cost explorer" in str(error).lower():
            return CostProblem("not_enabled", "Cost Explorer was never opened in this account")
        return CostProblem("denied", "you may not use ce:GetCostAndUsage")
    return CostProblem("error", code)


def read_cost(aws, account, now):
    try:
        reader = CostReader(aws, account, now)
        cost = reader.read()
        if reader.estimated:
            say("  AWS says that last month's costs are still an estimate. They can change.")
        return cost
    except Stop:
        raise
    except Exception as error:
        problem = cost_problem(error)
        say(f"  Costs could not be read: {problem.reason}")
        return {
            "status": problem.status,
            "month": None,
            "currency": None,
            "lines": [],
            "adjustments": [],
            "servers_by_payment": [],
        }


# --- Files ------------------------------------------------------------------------------------


def check_limit(what, items, limit):
    if len(items) > limit:
        raise Stop(
            f"This account has {len(items)} {what}, more than the {limit} the file can hold. "
            "Nothing was written. Please contact MigrateIQ."
        )


def check_limits(lists, limits):
    for name, limit in limits.items():
        check_limit(name.replace("_", " "), lists[name], limit)


def write_private(path, value):
    """Write JSON in one step, readable only by this user."""
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_FILE_BYTES:
        raise Stop("The result is larger than 10 MiB, the most that MigrateIQ accepts.")
    handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path))  # creates it with mode 0600
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


class Cache:
    """Finished Regions, so that a run that was cut off can continue."""

    def __init__(self, folder, account, now):
        self.folder = folder
        self.now = now
        self.owner = hashlib.sha256(f"migrateiq:{account}".encode()).hexdigest()
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            found = os.lstat(folder)
            private = stat.S_ISDIR(found.st_mode) and not found.st_mode & 0o077
            if not private or found.st_uid != os.getuid():
                raise Stop(
                    f"The folder {os.path.basename(folder)} is not private. "
                    "Delete it and run the collector again."
                ) from None

    def save(self, region, data):
        value = {
            "owner": self.owner,
            "version": VERSION,
            "saved_at": time_text(self.now),
            "data": data,
        }
        write_private(os.path.join(self.folder, region + ".json"), value)

    def load(self, region):
        try:
            with open(os.path.join(self.folder, region + ".json"), encoding="utf-8") as file:
                saved = json.load(file)
            if saved["owner"] != self.owner or saved["version"] != VERSION:
                return None
            at = datetime.strptime(saved["saved_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            data = {name: list(saved["data"][name]) for name in LIMITS}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        fresh = timedelta(0) <= self.now - at < timedelta(hours=CACHE_HOURS)
        return data if fresh else None

    def remove(self):
        shutil.rmtree(self.folder, ignore_errors=True)


# --- Main -------------------------------------------------------------------------------------


def label_text(text):
    text = text.strip()
    if not 1 <= len(text) <= SHORT_TEXT or visible(text) != text:
        raise argparse.ArgumentTypeError("use 1 to 64 ordinary characters")
    return text


def usd(amount):
    return format(amount.quantize(Decimal("0.01"), rounding=ROUND_UP), "f")


def confirm(ask):
    cost, metrics = MAX_COST_REQUESTS * COST_REQUEST_USD, MAX_METRICS * METRIC_USD
    say("This only reads. Nothing in your AWS account is changed.")
    # Not "at most": boto3 repeats failed CloudWatch requests, and those are not counted.
    say(f"AWS charges for some of the reads: about {usd(cost + metrics)} USD at most for one run,")
    say(f"which is {usd(cost)} for Cost Explorer and {usd(metrics)} for CloudWatch.")
    if not ask:
        return
    try:
        answer = input("Continue? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise Stop("Stopped. Nothing was read.")


def summary(inventory):
    unread = [one for one in inventory["regions"] if one["unread"]]
    running = sum(one["state"] == "running" for one in inventory["servers"])
    cost = inventory["cost"]
    say()
    say(f"Regions:     {len(inventory['regions'])}, {len(unread)} not fully read")
    say(f"Servers:     {len(inventory['servers'])}, {running} running")
    for name in ("disks", "databases", "buckets", "commitments"):
        say(f"{name.capitalize() + ':':<13}{len(inventory[name])}")
    others = ("load_balancers", "nat_gateways", "addresses", "file_systems")
    say(f"Others:      {sum(len(inventory[name]) for name in others)} network and file services")
    say(f"Snapshots:   {sum(one['count'] for one in inventory['snapshots'])}")
    say(f"Costs:       {cost['status'].replace('_', ' ')} {cost['month'] or ''}".rstrip())
    for one in unread:
        say(f"Not read in {one['region']}: {', '.join(one['unread']).replace('_', ' ')}")
    if all("servers" in one["unread"] for one in inventory["regions"]):
        say("EC2 could not be read in any Region, so the file has no servers.")
        say("Check that you may use ec2:DescribeInstances, then run the collector again.")
    say()
    say(f"Written: {OUTPUT}")
    say("Next: Download the file (Actions > Download file) and upload it to MigrateIQ.")


def run(label, ask):
    confirm(ask)
    # The only clock reading: the cost month must be the one before `collected_at`.
    now = datetime.now(UTC).replace(microsecond=0)
    folder = os.getcwd()
    aws = Aws()
    account = read_identity(aws)
    cache = Cache(os.path.join(folder, CACHE_FOLDER), account, now)
    say("Reading Regions")
    found = read_inventory(aws, account, cache, now)
    # Checked before the costs, which are charged for.
    check_limits(found, LIMITS)
    for one in found["disks"]:
        check_limit("servers on one disk", one["attached_to"], MAX_ATTACHMENTS)
    for one in found["buckets"]:
        check_limit("storage classes in one bucket", one["storage"], MAX_STORAGE_CLASSES)
    say("Reading costs")
    cost = read_cost(aws, account, now)
    check_limits(cost, COST_LIMITS)
    inventory = clean(
        {
            "format": "migrateiq-aws-inventory",
            "version": 3,
            "collector_version": VERSION,
            "label": label,
            "collected_at": time_text(now),
            **found,
            "cost": cost,
        },
        account,
    )
    write_private(os.path.join(folder, OUTPUT), inventory)
    cache.remove()
    summary(inventory)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write an inventory of this AWS account.")
    parser.add_argument("--label", required=True, type=label_text, help="a name for this account")
    parser.add_argument("--yes", action="store_true", help="do not ask before starting")
    arguments = parser.parse_args(argv)
    try:
        run(arguments.label, ask=not arguments.yes)
    except Stop as stop:
        say(str(stop))
        return 1
    except KeyboardInterrupt:
        say("\nStopped. Run the same command to continue.")
        return 130
    except Exception as error:  # never a traceback: it could show AWS's messages
        say(f"The collector stopped because of an unexpected problem ({error_code(error)}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
