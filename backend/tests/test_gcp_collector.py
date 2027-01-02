"""collector/migrateiq_collect_gcp.py, run against a fake Google. Never against the real one.

The fake sits at the network boundary: it stands in for http.client's connection and for the gcloud
CLI, so all of the collector's own code runs unchanged. It holds full resources, secrets included,
and applies the `fields` of each request to them, so a list of fields that is too wide shows.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import random
import re
import shutil
import ssl
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import test_gcp_move as gcp_move_tests
from migrateiq.core import gcp_inventory, gcp_move

SCRIPT = Path(__file__).resolve().parents[2] / "collector" / "migrateiq_collect_gcp.py"
_spec = importlib.util.spec_from_file_location("migrateiq_collect_gcp", SCRIPT)
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)
REAL_WAIT = collect.Google.wait  # the fixture replaces it

# All made up.
PROD, PROD_NUMBER = "shop-prod-417", "481516234200"
TEST, TEST_NUMBER = "shop-test-9", "481516234201"
LAB, LAB_NUMBER = "zebra-lab-7", "481516234202"  # without billing
ACCOUNT = "01AB23-45CD67-89EF01"
GUID = "0ddba110-1111-4222-8333-444455556666"
PERSON = "alice@example.com"
IP = "203.0.113.7"
TOKEN = "fake.token-SECRET_"
SECRET_TEXT = f"{PERSON} has no access to {PROD} ({PROD_NUMBER}). {TOKEN}0"
NOW = datetime(2026, 3, 15, 10, 7, 30, tzinfo=UTC)
END = NOW.replace(minute=0, second=0)
PRIVATE = {
    "description": "DESCRIPTION-SECRET",
    "labels": {"password": "LABEL-SECRET"},
    "tags": {"items": ["TAG-SECRET"]},
    "metadata": {"items": [{"key": "startup-script", "value": "METADATA-SECRET"}]},
    "selfLink": f"https://SECRET/{PROD}",
}

# --- An estate --------------------------------------------------------------------------------

ZONE = "asia-south1-a"
REGION = "asia-south1"


def url(kind: str, name: str, place: str = ZONE, project: str = PROD) -> str:
    where = "zones" if re.search("-[a-z]$", place) else "regions"
    base = "https://www.googleapis.com/compute/v1/projects"
    return f"{base}/{project}/{where}/{place}/{kind}/{name}"


def zone_url(zone: str = ZONE) -> str:
    return f"https://www.googleapis.com/compute/v1/projects/{PROD}/zones/{zone}"


def region_url(region: str = REGION) -> str:
    return f"https://www.googleapis.com/compute/v1/projects/{PROD}/regions/{region}"


def licence(project: str, name: str) -> str:
    return f"https://www.googleapis.com/compute/v1/projects/{project}/global/licenses/{name}"


def boot(*licences: str, **more: Any) -> dict[str, Any]:
    return {
        "type": "PERSISTENT",
        "boot": True,
        "diskSizeGb": "20",
        "licenses": list(licences),
        "diskEncryptionKey": {"rawKey": "DISK-SECRET"},
        **more,
    }


DEBIAN = licence("debian-cloud", "debian-12-bookworm")


def vm(name: str, number: str, size: str = "n2-standard-4", **more: Any) -> dict[str, Any]:
    zone = more.pop("zone", ZONE)
    return {
        **PRIVATE,
        "id": number,
        "name": name,
        "zone": zone_url(zone),
        "status": "RUNNING",
        "machineType": url("machineTypes", size, zone),
        "creationTimestamp": "2025-03-04T05:06:07.123-07:00",
        "disks": [boot(DEBIAN)],
        "scheduling": {"provisioningModel": "STANDARD", "preemptible": False},
        "networkInterfaces": [{"networkIP": IP}],
        "serviceAccounts": [{"email": PERSON}],
        **more,
    }


def disk(name: str, *users: str, **more: Any) -> dict[str, Any]:
    return {
        **PRIVATE,
        "name": name,
        "zone": zone_url(),
        "type": url("diskTypes", "pd-balanced"),
        "sizeGb": "100",
        "status": "READY",
        "users": list(users),
        "creationTimestamp": "2025-03-04T05:06:07Z",
        "sourceImage": "SECRET",
        **more,
    }


def sql(name: str, tier: str = "db-custom-2-7680", **more: Any) -> dict[str, Any]:
    settings = {
        "tier": tier,
        "edition": "ENTERPRISE",
        "activationPolicy": "ALWAYS",
        "dataDiskType": "PD_SSD",
        "dataDiskSizeGb": "50",
        "availabilityType": "REGIONAL",
        "userLabels": {"a": "LABEL-SECRET"},
        "ipConfiguration": {"authorizedNetworks": [IP]},
        **more.pop("settings", {}),
    }
    return {
        "name": name,
        "region": REGION,
        "databaseVersion": "POSTGRES_16",
        "instanceType": "CLOUD_SQL_INSTANCE",
        "state": "RUNNABLE",
        "createTime": "2025-01-02T03:04:05.67Z",
        "settings": settings,
        "rootPassword": "ROOT-SECRET",
        "ipAddresses": [{"ipAddress": IP}],
        "connectionName": f"{PROD}:SECRET",
        **more,
    }


CLUSTER = f"projects/{PROD}/locations/{REGION}/clusters/ledger"
EVERYTHING: dict[str, list[dict[str, Any]]] = {
    "instances": [
        vm(
            f"web-{PROD}", "11",
            disks=[
                boot(
                    licence("windows-cloud", "windows-server-2022-dc"),
                    licence("windows-sql-cloud", "sql-server-2022-standard"),
                    guestOsFeatures=[{"type": "WINDOWS"}],
                ),
                {"type": "SCRATCH", "diskSizeGb": "375"},
                {"type": "SCRATCH", "diskSizeGb": "375"},
            ],
        ),
        vm("old", "12", "e2-medium", status="TERMINATED", scheduling={"preemptible": True}),
        vm(
            "gpu", "13", "n1-custom-4-8192",
            guestAccelerators=[
                {"acceleratorType": url("acceleratorTypes", "nvidia-tesla-t4"),
                 "acceleratorCount": 2},
            ],
            disks=[boot(licence(PROD, "own"), licence("elsewhere", "x"))],
            scheduling={
                "provisioningModel": "SPOT",
                "nodeAffinities": [{"key": "SECRET", "operator": "IN", "values": ["SECRET"]}],
            },
        ),
        vm("node", "14", "a2-highgpu-1g", labels={"goog-gke-node": "", "x": "LABEL-SECRET"}),
        vm("strange", "15", "zz-made-up-2", status="REPAIRING", creationTimestamp="soon"),
    ],
    "disks": [
        disk(f"web-{PROD}", url("instances", f"web-{PROD}")),
        disk(
            "shared", url("instances", "old"), url("instances", "gone"),
            zone=None, region=region_url(),
            replicaZones=[zone_url("asia-south1-b"), zone_url("asia-south1-a")],
            type=url("diskTypes", "hyperdisk-balanced-high-availability", REGION),
            provisionedIops="3000", provisionedThroughput="140",
        ),
        disk("pooled", storagePool=url("storagePools", "pool-1")),
    ],
    "instanceGroupManagers": [
        {**PRIVATE, "name": "nodes", "zone": zone_url(), "instanceTemplate": "SECRET"},
        {**PRIVATE, "name": f"front-{PROD_NUMBER}", "region": region_url()},
    ],
    "commitments": [
        {
            **PRIVATE,
            "name": "one-year", "region": region_url(), "status": "ACTIVE",
            "category": "MACHINE", "type": "GENERAL_PURPOSE_N2", "plan": "TWELVE_MONTH",
            "resources": [
                {"type": "VCPU", "amount": "32"},
                {"type": "MEMORY", "amount": "131072"},
            ],
            "autoRenew": True,
            "startTimestamp": "2025-06-01T00:00:00.000-07:00",
            "endTimestamp": "2026-06-01T00:00:00.000-07:00",
        },
        {
            "name": "licences", "region": region_url(), "status": "NOT_YET_ACTIVE",
            "category": "LICENSE", "plan": "THIRTY_SIX_MONTH",
            "licenseResource": {"license": "SECRET", "amount": "3"},
        },
        {"name": "finished", "region": region_url(), "status": "EXPIRED"},
    ],
    "nodeGroups": [
        {
            **PRIVATE, "name": "licensed", "zone": ZONE, "status": "READY", "size": 2,
            "nodeTemplate": url("nodeTemplates", "big", REGION),
            "creationTimestamp": "2025-03-04T05:06:07Z",
        },
    ],
    "nodeTemplates": [
        {**PRIVATE, "name": "big", "region": region_url(), "nodeType": "n2-node-80-640"},
    ],
    "sql": [
        sql("orders", settings={"dataDiskProvisionedIops": "4000"}),
        sql(
            "orders-copy", "db-custom-N4-2-4096", instanceType="READ_REPLICA_INSTANCE",
            masterInstanceName=f"{PROD}:orders",
        ),
        sql(
            "pool", "db-perf-optimized-N-8", instanceType="READ_POOL_INSTANCE", nodeCount=3,
            masterInstanceName="orders", settings={"edition": "ENTERPRISE_PLUS"},
        ),
        sql(
            "tiny", "db-f1-micro", databaseVersion="MYSQL_8_0",
            settings={"activationPolicy": "NEVER", "availabilityType": "ZONAL"},
        ),
        sql("outside", instanceType="ON_PREMISES_INSTANCE"),
    ],
    "clusters": [
        {
            **PRIVATE, "name": CLUSTER, "databaseVersion": "POSTGRES_16", "state": "READY",
            "clusterType": "PRIMARY", "subscriptionType": "STANDARD",
            "createTime": "2025-01-02T03:04:05Z", "initialUser": {"password": "SECRET"},
        },
    ],
    "alloydb": [
        {
            **PRIVATE, "name": f"{CLUSTER}/instances/main", "instanceType": "PRIMARY",
            "state": "READY", "ipAddress": IP, "createTime": "2025-01-02T03:04:05Z",
            "machineConfig": {"cpuCount": 4, "machineType": "n2-highmem-4"},
        },
        {
            "name": f"{CLUSTER}/instances/readers", "instanceType": "READ_POOL",
            "state": "STOPPED", "machineConfig": {"cpuCount": 2},
            "readPoolConfig": {"nodeCount": 3},
        },
    ],
    "spanner": [
        {
            **PRIVATE, "name": f"projects/{PROD}/instances/world", "displayName": "SECRET",
            "config": f"projects/{PROD}/instanceConfigs/regional-asia-south1",
            "processingUnits": 100, "edition": "STANDARD", "state": "READY",
            "autoscalingConfig": {"autoscalingLimits": {"minProcessingUnits": 100}},
        },
        {
            "name": f"projects/{PROD}/instances/own", "nodeCount": 2, "state": "READY",
            "config": f"projects/{PROD}/instanceConfigs/custom-{PROD}-nam3",
            "instanceType": "PROVISIONED",
        },
    ],
    "buckets": [
        {
            **PRIVATE, "name": f"{LAB}-backups", "location": "ASIA-SOUTH1",
            "locationType": "region", "storageClass": "STANDARD",
            "autoclass": {"enabled": True}, "timeCreated": "2025-01-02T03:04:05.678Z",
            "owner": {"entity": PERSON}, "projectNumber": PROD_NUMBER,
        },
        {
            "name": "new", "location": "US", "locationType": "multi-region",
            "storageClass": "NEARLINE",
        },
    ],
}  # fmt: skip
SMALL = {"instances": [vm("web", "21")]}
GROUPS = {"nodes": ["node"], f"front-{PROD_NUMBER}": [f"web-{PROD}"]}
SIZES: dict[str, dict[str, Any]] = {
    "n2-standard-4": {"guestCpus": 4, "memoryMb": 16384, "architecture": "X86_64"},
    "n2-highmem-4": {"guestCpus": 4, "memoryMb": 32768, "architecture": "X86_64"},
    "e2-medium": {"guestCpus": 2, "memoryMb": 4096, "isSharedCpu": True},
    "n1-custom-4-8192": {"guestCpus": 4, "memoryMb": 8192, "architecture": "X86_64"},
    "a2-highgpu-1g": {
        "guestCpus": 12,
        "memoryMb": 87040,
        "architecture": "X86_64",
        "accelerators": [{"guestAcceleratorType": "nvidia-tesla-a100", "guestAcceleratorCount": 1}],
    },
}
TIERS = [
    {"tier": "db-perf-optimized-N-8", "RAM": str(64 * 1024**3), "DiskQuota": "1"},
    {"tier": "db-f1-micro", "RAM": "644245094"},
]


def point(value: Any, end: datetime = END, kind: str = "doubleValue") -> dict[str, Any]:
    return {
        "interval": {
            "startTime": collect.time_text(end - timedelta(minutes=15)),
            "endTime": collect.time_text(end),
        },
        "value": {kind: value},
    }


def quarters(values: list[Any], kind: str = "doubleValue") -> list[dict[str, Any]]:
    return [point(one, END - timedelta(minutes=15 * n), kind) for n, one in enumerate(values)]


def series(resource: dict[str, str], points: list[Any], **metric: str) -> dict[str, Any]:
    return {
        "resource": {"type": "x", "labels": {"project_id": PROD, "secret": "SECRET", **resource}},
        "metric": {"type": "x", "labels": {"instance_name": "SECRET", **metric}},
        "metricKind": "GAUGE",
        "points": points,
    }


def server_series(server: str, values: list[Any], kind: str = "doubleValue") -> dict[str, Any]:
    return series({"instance_id": server}, quarters(values, kind))


BUCKET = {"bucket_name": f"{LAB}-backups"}
FIGURES: dict[tuple[str, str], list[dict[str, Any]]] = {
    (collect.CPU, "ALIGN_MEAN"): [server_series("11", [n / 100 for n in range(1, 21)])],
    (collect.CPU, "ALIGN_MAX"): [server_series("11", [0.1, 1.2])],
    (collect.AGENT_MEMORY, "ALIGN_MEAN"): [server_series("11", [40, 60])],
    (collect.AGENT_MEMORY, "ALIGN_MAX"): [server_series("11", [70])],
    (collect.E2_MEMORY_SIZE, "ALIGN_MEAN"): [server_series("12", ["4000", "4000"], "int64Value")],
    (collect.E2_MEMORY_USED, "ALIGN_MEAN"): [server_series("12", [1000.0, 2000.0])],
    (collect.E2_MEMORY_USED, "ALIGN_MAX"): [server_series("12", [1000.0, 3000.0])],
    (collect.SQL_STORAGE, "ALIGN_MEAN"): [
        series({"database_id": f"{PROD}:orders"}, [point(7e9), point(1, END - timedelta(hours=1))])
    ],
    (collect.ALLOYDB_STORAGE, "ALIGN_MEAN"): [
        series({"location": REGION, "cluster_id": "ledger"}, [point("123456", END, "int64Value")])
    ],
    (collect.SPANNER_STORAGE, "ALIGN_MEAN"): [series({"instance_id": "world"}, [point(99.6)])],
    (collect.BUCKET_SIZES, "ALIGN_MEAN"): [
        series(BUCKET, [point(2048.0)], storage_class="STANDARD", type="live-object"),
        series(BUCKET, [point(5.0)], storage_class="STANDARD", type="something-new"),
        series(BUCKET, [point(6.0)], storage_class="STANDARD", type="something-newer"),
        series(
            BUCKET, [point(9.0, END - timedelta(days=2))],
            storage_class="NEARLINE", type="live-object",
        ),
    ],
}  # fmt: skip


# --- A bill -----------------------------------------------------------------------------------

EXPORT = "gcp_billing_export_resource_v1_01AB23_45CD67_89EF01"
STANDARD = "gcp_billing_export_v1_01AB23_45CD67_89EF01"
COMPUTE_ENGINE = "6F81-5844-456A"
CORE = ("0001-AAAA-0001", "N2 Instance Core running in Mumbai")


def cost(amount: float, name: str = "", project: str | None = PROD, **more: Any) -> dict[str, Any]:
    """A row of the export, as Google's page describes it."""
    sku, text = more.pop("sku", CORE)
    service, title = more.pop("service", (COMPUTE_ENGINE, "Compute Engine"))
    place = {"location": REGION, "country": "IN", "region": REGION, "zone": ZONE}
    return {
        "billing_account_id": ACCOUNT,
        "invoice": {"month": "202602"},
        "cost_type": "regular",
        "service": {"id": service, "description": title},
        "sku": {"id": sku, "description": text},
        "usage_start_time": datetime(2026, 2, 10, 5, tzinfo=UTC),
        "project": {"id": project, "number": "1", "name": "SECRET", "labels": ["LABEL-SECRET"]},
        "resource": {"name": more.pop("title", "SECRET" if name else ""), "global_name": name},
        "labels": ["LABEL-SECRET"],
        "location": {**place, **more.pop("location", {})},
        "cost": amount,
        "currency": "INR",
        "currency_conversion_rate": 83.5,
        "credits": more.pop("credits", []),
        **more,
    }


def credit(amount: float, kind: str | None = "SUSTAINED_USAGE_DISCOUNT") -> dict[str, Any]:
    return {"name": "SECRET", "amount": amount, "type": kind, "id": "SECRET"}


def of_compute(kind: str, name: str, scope: str = f"zones/{ZONE}", project: str = PROD) -> str:
    return f"//compute.googleapis.com/projects/{project}/{scope}/{kind}/{name}"


SQL_SERVICE = ("9662-B51E-5089", "Cloud SQL")
RUN_SERVICE = ("152E-C115-5142", "Cloud Run")
SUPPORT = ("0009-0000-0001", "Support")
FIRST = datetime(2026, 2, 1, 8, tzinfo=UTC)  # midnight in Los Angeles
LAST = datetime(2026, 3, 1, 7, tzinfo=UTC)
BILL = [
    # The same server by its number and by its name, in two hours.
    cost(100.1234567891, of_compute("instances", "11"), credits=[credit(-10.5), credit(-1, None)]),
    cost(50, of_compute("instances", f"web-{PROD}"), usage_start_time=FIRST,
         credits=[credit(-5), credit(-2.25, "PROMOTION")]),
    cost(7, of_compute("disks", f"web-{PROD}"), sku=("0002-AAAA-0001", "Balanced PD Capacity")),
    cost(8, of_compute("disks", "shared", f"regions/{REGION}"),
         sku=("0002-AAAA-0001", "Balanced PD Capacity in Mumbai")),
    cost(9, "", title="old", usage_start_time=LAST),  # only the short name
    cost(3, of_compute("instances", "99999"), location={"zone": "asia-south1-b"}),  # deleted
    cost(20, f"//cloudsql.googleapis.com/projects/{PROD}/instances/orders", service=SQL_SERVICE,
         sku=("0003-AAAA-0001", "Cloud SQL for PostgreSQL")),
    cost(21, f"//alloydb.googleapis.com/{CLUSTER}/instances/main",
         sku=("0004-AAAA-0001", "AlloyDB"), service=("0004-0000-0001", "AlloyDB")),
    cost(22, f"//alloydb.googleapis.com/{CLUSTER}",
         sku=("0004-AAAA-0002", "AlloyDB storage"), service=("0004-0000-0001", "AlloyDB")),
    cost(23, f"//spanner.googleapis.com/projects/{PROD}/instances/own",
         sku=("0005-AAAA-0001", "Spanner"), service=("0005-0000-0001", "Spanner")),
    cost(24, f"//storage.googleapis.com/{LAB}-backups", location={"zone": None},
         sku=("0006-AAAA-0001", "Standard Storage"), service=("0006-0000-0001", "Storage")),
    cost(30, "//run.googleapis.com/a", sku=("0007-AAAA-0001", "CPU"), service=RUN_SERVICE),
    cost(31, "//run.googleapis.com/b", sku=("0007-AAAA-0002", "Memory"), service=RUN_SERVICE),
    cost(40, of_compute("commitments", "one-year", f"regions/{REGION}"),
         sku=("0008-AAAA-0001", "Commitment v1: N2 in Mumbai"), location={"zone": None}),
    cost(5, of_compute("instances", "11"), usage_start_time=FIRST - timedelta(hours=1)),
    cost(-4, of_compute("instances", "11"), cost_type="adjustment"),
    cost(18, of_compute("instances", "11"), cost_type="tax"),
    cost(0.01, "", None, cost_type="rounding_error"),
    cost(60, "", None, sku=("0009-AAAA-0001", f"Support {GUID}"),
         service=("0009-0000-0001", "Support"),
         location={"location": "global", "region": None, "zone": None}),
    cost(0, "", TEST, sku=("0010-AAAA-0001", "Free")),  # left out
    cost(1.5, of_compute("instances", "21", project=TEST), TEST),
    cost(999, of_compute("instances", f"{LAB}-SECRET", project=LAB), LAB),  # not chosen
    cost(888, invoice={"month": "202601"}),
]  # fmt: skip


def exactly(value: float) -> Decimal:
    """CAST(… AS NUMERIC): 9 decimals, half away from zero."""
    return Decimal(repr(value)).quantize(Decimal("1e-9"), ROUND_HALF_UP)


def answered(rows: list[Any], month: str, projects: list[str], detailed: bool) -> list[Any]:
    """What the question means, written a second time, with rows as BigQuery's API gives them."""
    year, number = int(month[:4]), int(month[4:])
    start = datetime(year, number, 1, 8, tzinfo=UTC)
    end = datetime(year + number // 12, number % 12 + 1, 1, 8, tzinfo=UTC)
    groups: dict[Any, list[Any]] = {}
    in_month = [one for one in rows if one["invoice"]["month"] == month]
    for row in in_month:
        project, kind = row["project"]["id"] or "", (row["cost_type"] or "").lower()
        kind = {"rounding_error": "rounding"}.get(kind, kind)
        if kind not in ("regular", "tax", "rounding", "adjustment"):
            kind = "other"
        if kind == "regular":
            text = (row["sku"]["description"] or "").lower()
            fee = "commitment_fee" if text.startswith("commitment") else "usage"
            kind = "earlier_month" if row["usage_start_time"] < start else fee
        named = detailed and kind not in ("tax", "rounding", "other")
        full = (row["resource"]["global_name"] or "") if named else ""
        short = (row["resource"]["name"] or "") if named and not full else ""
        where = row["location"]
        rate = 1 if row["currency"] == "USD" else row["currency_conversion_rate"]
        parts = [("", row["cost"])]
        parts += [(one["type"] or "UNKNOWN", one["amount"]) for one in row["credits"]]
        for name, amount in parts:
            key = (
                project, full, short, (where["zone"] or "") if named and not full else "",
                where["region"] or where["location"] or "", row["service"]["id"] or "",
                row["sku"]["id"] or "", kind, name,
            )  # fmt: skip
            groups.setdefault(key, []).append(
                {
                    "chosen": project == "" or project in projects,
                    "service": row["service"]["description"] or "",
                    "sku": row["sku"]["description"] or "",
                    "amount": exactly(amount),
                    "usd": exactly(amount / rate) if rate and rate > 0 else Decimal(0),
                    "unrated": bool(amount) and not (rate and rate > 0),
                    "currency": row["currency"],
                    "used": row["usage_start_time"]
                    if start <= row["usage_start_time"] < end
                    else None,
                }
            )

    def facts(found: list[Any]) -> list[Any]:
        ours = [one for one in found if one["chosen"]]
        used = [one["used"] for one in found if one["used"]]
        money = [one["currency"] for one in ours]
        text = "%Y-%m-%dT%H:%M:%SZ"
        return [
            min((one["service"] for one in ours), default=None),
            min((one["sku"] for one in ours), default=None),
            f"{sum((one['amount'] for one in ours), Decimal(0)).normalize():f}" if found else None,
            f"{sum((one['usd'] for one in ours), Decimal(0)).normalize():f}" if found else None,
            str(any(one["unrated"] for one in ours)).lower() if found else None,
            min(money, default=None),
            max(money, default=None),
            str(len(ours) < len(found)).lower() if found else None,
            min(used).strftime(text) if used else None,
            max(used).strftime(text) if used else None,
        ]

    made = [["0", *key, *facts(found)] for key, found in groups.items() if found[0]["chosen"]]
    made.append(["1", *[None] * 9, *facts([one for found in groups.values() for one in found])])
    return [{"f": [{"v": value} for value in one]} for one in made]


# --- The fake Google --------------------------------------------------------------------------


def split_fields(text: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for place, letter in enumerate(text):
        depth += {"(": 1, ")": -1}.get(letter, 0)
        if letter == "," and depth == 0:
            parts.append(text[start:place])
            start = place + 1
    return [*parts, text[start:]]


def merged(old: Any, new: Any) -> Any:
    """Two parts of the same value, because `a/b,a/c` asks for both."""
    if isinstance(old, dict) and isinstance(new, dict):
        return {**old, **{key: merged(old.get(key), one) for key, one in new.items()}}
    return new


def mask(value: Any, text: str) -> Any:
    """A partial answer, as Google makes it from `fields`."""
    if isinstance(value, list):
        return [mask(one, text) for one in value]
    if not isinstance(value, dict):
        return value
    found: dict[str, Any] = {}
    for part in split_fields(text):
        name, sign, rest = re.fullmatch(r"([\w*]+)(?:([/(])(.*))?", part).groups()
        rest = rest[:-1] if sign == "(" else rest
        for key in list(value) if name == "*" else [name]:
            if value.get(key) is None:
                continue
            new = mask(value[key], rest) if rest else value[key]
            found[key] = merged(found.get(key), new)
    return found


def refusal(status: int = 403, code: str = "forbidden", **details: Any):
    """An answer of Google with an error. Its text names a person and holds a token."""
    error = {
        "code": status,
        "message": details.pop("message", SECRET_TEXT),
        "errors": [{"reason": code, "message": SECRET_TEXT}],
        **details,
    }
    return status, {}, {"error": error}


def pick(parameter: dict[str, Any]) -> dict[str, Any]:
    return {"parameterValue": parameter["parameterValue"]}


def switched_off(consumer: str) -> Any:
    about = {"reason": "SERVICE_DISABLED", "metadata": {"consumer": f"projects/{consumer}"}}
    return refusal(403, "accessNotConfigured", details=[{"@type": "x"}, about])


Answer = Any
Rule = Callable[[SimpleNamespace], Answer]
CALLS = {name: value for name, value in vars(collect).items() if isinstance(value, collect.Call)}


class World:
    """Google as the collector sees it, a clock that nobody waits for, and a record of both."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.RLock()
        self.clock = 1_000.0
        self.now = NOW
        self.requests: list[SimpleNamespace] = []
        self.programs: list[list[str]] = []
        self.wrong: list[str] = []  # what the fake refused. The collector would only say "unread"
        self.person = PERSON
        self.rules: list[Rule] = []  # the first that gives an answer wins
        self.projects = [
            self.project(TEST, TEST_NUMBER, "Test"),
            self.project(PROD, PROD_NUMBER, "Production"),
            self.project(LAB, LAB_NUMBER, "Lab"),
            self.project("gone-55", "481516234203", "Gone", state="DELETE_REQUESTED"),
        ]
        self.accounts = {PROD: ACCOUNT, TEST: ACCOUNT, LAB: ""}
        self.estates = {PROD: EVERYTHING, TEST: SMALL}
        self.figures = {PROD: FIGURES, TEST: {}}
        self.tree: dict[str, tuple[list[str], list[str]]] = {}  # parent: (projects, folders)
        self.page = 1000
        # The export of the bill. Google also has a view and other tables there.
        self.exports: dict[tuple[str, str], dict[str, list[Any]]] = {
            (PROD, "costs"): {EXPORT: BILL, STANDARD: BILL, "other": [], "gcp_billing_export": []}
        }
        self.tables: dict[str, Any] = {}  # what differs for a table
        self.size = 3 * collect.GIB
        self.recent_size: Any = None  # of the question with a limit on the time of loading
        self.jobs: dict[str, tuple[str, list[Any]]] = {}
        self.delay: Callable[[SimpleNamespace], Any] = lambda seen: None

    @staticmethod
    def project(name: str, number: str, title: str, state: str = "ACTIVE") -> dict[str, Any]:
        return {
            **PRIVATE,
            "name": f"projects/{number}",
            "projectId": name,
            "displayName": title,
            "state": state,
            "parent": "organizations/SECRET",
        }

    def sleep(self, seconds: float) -> None:
        with self.lock:
            self.clock += seconds

    # The gcloud CLI

    def program(self, command: list[str], **options: Any) -> Any:
        assert not options.get("shell")
        assert options["timeout"] == 120
        with self.lock:
            tokens = self.programs.count(collect.TOKEN_COMMAND)
            self.programs.append(command)
        text = f"{TOKEN}{tokens}\n" if command == collect.TOKEN_COMMAND else f"{self.person}\n"
        return subprocess.CompletedProcess(command, 0, text.encode(), SECRET_TEXT.encode())

    # The network

    def look(self, host: str, method: str, target: str, body: Any, headers: Any) -> Any:
        parts = urlsplit(target)
        assert target.startswith("/")
        assert headers["Authorization"].startswith(f"Bearer {TOKEN}")
        assert "SECRET" not in target
        query = {name: value[0] for name, value in parse_qs(parts.query).items()}
        (kind,) = [
            name
            for name, call in CALLS.items()
            if (call.method, call.host, call.fields) == (method, host, query["fields"])
            and collect.path_pattern(call.path).fullmatch(parts.path)
            and call.fixed.items() <= query.items()
        ]
        found = re.search("/projects/([^/]+)", unquote(parts.path))
        assert (body is None) == (kind not in ("CHECK_QUESTION", "START_QUESTION"))
        assert ("Content-Type" in headers) == (body is not None)
        return SimpleNamespace(
            kind=kind,
            host=host,
            method=method,
            path=unquote(parts.path),
            query=query,
            body=json.loads(body) if body else None,
            project=found[1] if found else query.get("project"),
            token=headers["Authorization"].removeprefix("Bearer "),
        )

    def answer(self, seen: Any) -> Answer:
        with self.lock:
            seen.at = self.clock
            self.requests.append(seen)
            for rule in self.rules:
                answer = rule(seen)
                if answer is not None:
                    return answer
            return mask(self.full(seen), seen.query["fields"])

    def rows(self, seen: Any, name: str) -> list[Any]:
        return self.estates.get(seen.project, {}).get(name, [])

    def paged(self, seen: Any, name: str, rows: list[Any]) -> Answer:
        start = int(seen.query.get("pageToken", "0"))
        answer = {name: rows[start : start + self.page], "kind": "SECRET"}
        if start + self.page < len(rows):
            answer["nextPageToken"] = str(start + self.page)
        return answer

    def everywhere(self, seen: Any, name: str, rows: list[Any]) -> Answer:
        found = self.paged(seen, name, rows)
        empty = {"warning": {"code": "NO_RESULTS_ON_PAGE", "message": "SECRET"}}
        return {**found, "items": {"zones/x": {name: found[name]}, "zones/y": empty}}

    def full(self, seen: Any) -> Answer:
        """The whole answer, from which the fields are taken."""
        kind = seen.kind
        if kind == "SEARCH_PROJECTS":
            return self.paged(seen, "projects", self.projects)
        if kind in ("LIST_PROJECTS", "LIST_FOLDERS"):
            inside, folders = self.tree[seen.query["parent"]]
            if kind == "LIST_FOLDERS":
                rows = [
                    {"name": one, "state": "ACTIVE", "displayName": "SECRET"} for one in folders
                ]
                return self.paged(seen, "folders", rows)
            rows = [one for one in self.projects if one["projectId"] in inside]
            return self.paged(seen, "projects", rows)
        if kind == "READ_BILLING_INFO":
            account = self.accounts[seen.project]
            return {
                "name": "SECRET",
                "projectId": seen.project,
                "billingEnabled": bool(account),
                "billingAccountName": f"billingAccounts/{account}" if account else "",
            }
        if kind == "LIST_KUBERNETES_SERVERS":
            rows = [
                one
                for one in self.rows(seen, "instances")
                if "goog-gke-node" in one.get("labels", {})
            ]
            return self.everywhere(seen, "instances", rows)
        if kind == "READ_MACHINE_TYPE":
            size = SIZES.get(seen.path.split("/")[-1])
            return {**size, "zone": ZONE} if size else refusal(404, "notFound")[2]
        if kind == "FIND_MACHINE_TYPE":
            name = re.fullmatch('name = "(.+)"', seen.query["filter"])[1]
            rows = [{**SIZES[name], "zone": one} for one in (ZONE, "asia-south1-b")]
            return self.everywhere(seen, "machineTypes", rows)
        if seen.host == collect.BIGQUERY_HOST:
            return self._bigquery(seen)
        if kind.startswith("LIST_SERVERS_OF_"):
            name = seen.path.split("/")[-2]
            rows = [{"instance": url("instances", one), "id": "1"} for one in GROUPS[name]]
            return self.paged(seen, "managedInstances", rows)
        if kind.startswith("READ_"):
            return self._figures(seen)
        if kind == "LIST_SQL_TIERS":
            return {"items": TIERS}
        for name, (key, rows) in {
            "LIST_SQL_INSTANCES": ("items", "sql"),
            "LIST_ALLOYDB_CLUSTERS": ("clusters", "clusters"),
            "LIST_ALLOYDB_INSTANCES": ("instances", "alloydb"),
            "LIST_SPANNER_INSTANCES": ("instances", "spanner"),
            "LIST_BUCKETS": ("items", "buckets"),
        }.items():
            if kind == name:
                return self.paged(seen, key, self.rows(seen, rows))
        name = seen.path.split("/")[-1]
        return self.everywhere(seen, name, self.rows(seen, name))

    def _bigquery(self, seen: Any) -> Answer:
        parts = seen.path.split("/")
        if seen.kind == "LIST_DATASETS":
            rows = [
                {"datasetReference": {"datasetId": name, "projectId": "SECRET"}, "labels": "SECRET"}
                for project, name in self.exports
                if project == seen.project
            ]
            return self.paged(seen, "datasets", rows)
        if seen.kind == "LIST_TABLES":
            tables = self.exports[seen.project, parts[6]]
            rows = [{"tableReference": {"tableId": one}, "labels": "SECRET"} for one in tables]
            return self.paged(seen, "tables", rows)
        if seen.kind == "READ_TABLE":
            if parts[8] not in self.exports.get((seen.project, parts[6]), {}):
                return refusal(404, "notFound")
            found = {"type": "TABLE", "location": "EU", "lastModifiedTime": "5", "schema": "SECRET"}
            return {**found, **self.tables.get(parts[8], {})}
        if seen.kind == "CANCEL_QUESTION":
            return {"job": {"status": {"state": "DONE"}}}
        if seen.kind == "READ_ROWS":
            place, rows = self.jobs[parts[6]]
            assert seen.query["location"] == place
            start = int(seen.query.get("pageToken", "0"))
            answer = {"jobComplete": True, "totalRows": str(len(rows))}
            answer["rows"] = rows[start : start + self.page]
            if start + self.page < len(rows):
                answer["pageToken"] = str(start + self.page)
            return answer
        table, month, projects = self.asked(seen)
        assert seen.body["jobReference"]["projectId"] == seen.project
        if seen.kind == "CHECK_QUESTION":
            query = {
                "statementType": "SELECT",
                "referencedTables": [
                    {"projectId": table[0], "datasetId": table[1], "tableId": table[2]}
                ],
            }
            recent = "_PARTITIONTIME" in seen.body["configuration"]["query"]["query"]
            size = self.recent_size if recent else self.size
            return {"statistics": {"totalBytesProcessed": str(size), "query": query}}
        rows = self.exports[table[:2]][table[2]]
        job = seen.body["jobReference"]
        self.jobs[job["jobId"]] = (
            job["location"],
            answered(rows, month, projects, "_resource_" in table[2]),
        )
        return {"jobReference": job}

    @staticmethod
    def asked(seen: Any) -> tuple[tuple[str, ...], str, list[str]]:
        """(table, month, projects) of a question, after a check of all the rest."""
        job, query = seen.body["jobReference"], seen.body["configuration"].pop("query")
        assert seen.body["configuration"] == {
            "dryRun": seen.kind == "CHECK_QUESTION", "jobTimeoutMs": "600000",
        }  # fmt: skip
        assert ("jobId" in job) == (seen.kind == "START_QUESTION")
        seen.body["configuration"]["query"] = query
        (name,) = re.findall(r"FROM `([^`]+)`", query["query"])
        table = tuple(name.rsplit(".", 2))
        text = collect.DETAILED_BILL if "_resource_" in table[2] else collect.STANDARD_BILL
        if "_PARTITIONTIME" in query["query"]:
            assert "_resource_" in table[2]
            text = collect.RECENT_BILL
        month, projects = query["queryParameters"]
        assert query == {
            "query": text.replace("TABLE_NAME", f"`{name}`"),
            "useLegacySql": False,
            "useQueryCache": False,
            "maximumBytesBilled": str(100 * 1024**3),
            "parameterMode": "NAMED",
            "queryParameters": [
                {"name": "month", "parameterType": {"type": "STRING"}, **pick(month)},
                {
                    "name": "projects",
                    "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
                    **pick(projects),
                },
            ],
        }
        values = [one["value"] for one in projects["parameterValue"]["arrayValues"]]
        return table, month["parameterValue"]["value"], values

    def _figures(self, seen: Any) -> Answer:
        query = seen.query
        found = re.fullmatch(
            r'metric\.type = "([^"]+)" AND project = "([^"]+)"'
            r'( AND metric\.labels\.state = "used")?',
            query["filter"],
        )
        assert found[2] == seen.project
        assert bool(found[3]) == (found[1] == collect.AGENT_MEMORY)
        start, end = (
            datetime.fromisoformat(query[f"interval.{one}"]) for one in ("startTime", "endTime")
        )
        servers = "instance/" in found[1] and "spanner" not in found[1] or "agent." in found[1]
        days = 14 if servers or found[1] == collect.SQL_STORAGE else 3
        assert end == END
        assert end - start in (timedelta(days=days), timedelta(days=1))
        assert query["aggregation.alignmentPeriod"] == ("900s" if servers else "3600s")
        group = query.get("aggregation.groupByFields")
        assert (group is not None) == (found[1] == collect.SPANNER_STORAGE)
        reducer = query.get("aggregation.crossSeriesReducer")
        assert reducer == ("REDUCE_SUM" if group else None)
        rows = self.figures.get(seen.project, {})
        rows = rows.get((found[1], query["aggregation.perSeriesAligner"]), [])
        return self.paged(seen, "timeSeries", rows)

    # The collector

    def run(self, *arguments: str) -> int:
        return collect.main(["--label", "Contoso", "--yes", *arguments])

    @property
    def output(self) -> Path:
        return self.folder / collect.OUTPUT

    @property
    def cache(self) -> Path:
        return self.folder / collect.CACHE_FOLDER

    @property
    def data(self) -> dict[str, Any]:
        """The file, after the check by the strict reader."""
        content = self.output.read_bytes()
        found = gcp_inventory.parse_gcp_inventory(content)
        assert isinstance(found, gcp_inventory.GcpInventory), found
        return json.loads(content)

    def about(self, name: str = "Production") -> dict[str, Any]:
        return next(one for one in self.data["projects"] if one["name"] == name)

    def one(self, part: str, name: str) -> dict[str, Any]:
        (found,) = [one for one in self.data[part] if one["name"] == name]
        return found

    def sent(self, kind: str, project: str | None = None) -> list[SimpleNamespace]:
        return [
            one
            for one in self.requests
            if one.kind == kind and (project is None or one.project == project)
        ]

    def change(self, part: str, place: int = 0, **values: Any) -> None:
        """Changes one resource of the first project."""
        rows = list(self.estates[PROD][part])
        rows[place] = {**rows[place], **values}
        self.estates[PROD] = {**self.estates[PROD], part: rows}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    made = World(tmp_path)

    def checked(work: Callable[..., Any], *values: Any) -> Any:
        try:
            return work(*values)
        except Exception as error:
            made.wrong.append(repr(error))
            raise

    class Connection:
        def __init__(self, host: str, *, timeout: float, context: ssl.SSLContext) -> None:
            assert timeout == collect.TIMEOUT
            assert context.verify_mode == ssl.CERT_REQUIRED
            assert context.check_hostname
            self.host = host

        def request(self, method, target, body=None, headers=None) -> None:
            self.asked = checked(made.look, self.host, method, target, body, headers)

        def getresponse(self) -> Any:
            made.delay(self.asked)  # without the lock, so that others can be faster
            answer = checked(made.answer, self.asked)
            status, headers, content = answer if isinstance(answer, tuple) else (200, {}, answer)
            if self.asked.kind == "READ_MACHINE_TYPE" and content == {}:
                status, headers, content = refusal(404, "notFound")
            if not isinstance(content, bytes):
                content = json.dumps(content).encode()
            return SimpleNamespace(status=status, headers=headers, read=io.BytesIO(content).read)

        def close(self) -> None:
            pass

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return made.now.astimezone(tz)

    def wait(google: Any, seconds: float) -> None:
        if google.stopped.is_set():
            raise collect.Stop("Stopped.")
        made.sleep(seconds)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(collect.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(collect.subprocess, "run", made.program)
    monkeypatch.setattr(collect, "datetime", FixedDatetime)
    monkeypatch.setattr(collect.Google, "wait", wait)
    monkeypatch.setattr(collect, "time", SimpleNamespace(monotonic=lambda: made.clock))
    yield made
    assert made.wrong == []


def failing(kind: str, answer: Any, project: str | None = None) -> Rule:
    return lambda seen: answer if seen.kind == kind and project in (None, seen.project) else None


# --- The calls --------------------------------------------------------------------------------

TEXT_OF_SCRIPT = SCRIPT.read_text(encoding="utf-8")
# Must run on an old Python, because Cloud Shell's version is not known.
TREE = ast.parse(TEXT_OF_SCRIPT, feature_version=(3, 9))
COMPUTE = "/compute/v1/projects/{project}"
BIGQUERY = "/bigquery/v2/projects/{project}"
SERVERS_OF_GROUP = "/instanceGroupManagers/{name}/listManagedInstances"


def uses(name: str) -> list[ast.AST]:
    return [
        node
        for node in ast.walk(TREE)
        if (isinstance(node, ast.Attribute) and node.attr == name)
        or (isinstance(node, ast.Name) and node.id == name)
    ]


def inside(owner: str) -> list[ast.AST]:
    (found,) = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == owner
    ]
    return list(ast.walk(found))


def test_the_list_of_calls() -> None:
    """Written out a second time, so that nobody adds a call without noticing."""
    assert list(CALLS.values()) == list(collect.ALLOWED_CALLS)
    assert len(collect.ALLOWED_CALLS) == len(CALLS) == 30
    found = [(one.method, one.host.split(".")[0], one.path) for one in CALLS.values()]
    assert set(found) == {
        ("GET", "cloudresourcemanager", "/v3/projects:search"),
        ("GET", "cloudresourcemanager", "/v3/projects"),
        ("GET", "cloudresourcemanager", "/v3/folders"),
        ("GET", "cloudbilling", "/v1/projects/{project}/billingInfo"),
        ("GET", "compute", COMPUTE + "/aggregated/instances"),
        ("GET", "compute", COMPUTE + "/zones/{place}/machineTypes/{name}"),
        ("GET", "compute", COMPUTE + "/aggregated/machineTypes"),
        ("GET", "compute", COMPUTE + "/aggregated/disks"),
        ("GET", "compute", COMPUTE + "/aggregated/instanceGroupManagers"),
        ("POST", "compute", COMPUTE + "/zones/{place}" + SERVERS_OF_GROUP),
        ("POST", "compute", COMPUTE + "/regions/{place}" + SERVERS_OF_GROUP),
        ("GET", "compute", COMPUTE + "/aggregated/commitments"),
        ("GET", "compute", COMPUTE + "/aggregated/nodeGroups"),
        ("GET", "compute", COMPUTE + "/aggregated/nodeTemplates"),
        ("GET", "sqladmin", "/v1/projects/{project}/instances"),
        ("GET", "sqladmin", "/v1/projects/{project}/tiers"),
        ("GET", "alloydb", "/v1/projects/{project}/locations/-/clusters"),
        ("GET", "alloydb", "/v1/projects/{project}/locations/-/clusters/-/instances"),
        ("GET", "spanner", "/v1/projects/{project}/instances"),
        ("GET", "storage", "/storage/v1/b"),
        ("GET", "monitoring", "/v3/projects/{project}/timeSeries"),
        ("GET", "bigquery", BIGQUERY + "/datasets"),
        ("GET", "bigquery", BIGQUERY + "/datasets/{dataset}/tables"),
        ("GET", "bigquery", BIGQUERY + "/datasets/{dataset}/tables/{table}"),
        ("POST", "bigquery", BIGQUERY + "/jobs"),
        ("GET", "bigquery", BIGQUERY + "/queries/{job}"),
        ("POST", "bigquery", BIGQUERY + "/jobs/{job}/cancel"),
    }  # fmt: skip
    assert {one.host for one in CALLS.values()} == set(collect.PACES)


def test_every_request_in_the_script_is_on_the_list_and_the_other_way_round() -> None:
    table = next(
        node
        for node in TREE.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "ALLOWED_CALLS"
    )
    definitions = {id(node) for node in ast.walk(table)}
    used = {
        node.id
        for node in ast.walk(TREE)
        if isinstance(node, ast.Name)
        and node.id in CALLS
        and isinstance(node.ctx, ast.Load)
        and id(node) not in definitions
    }
    assert used == set(CALLS)
    # Nothing else makes a call, and only `pages` sends one.
    assert [ast.unparse(node) for node in uses("_send")] == ["self._send"]
    assert all(node in inside("pages") for node in uses("_send"))


def test_a_full_run_sends_only_requests_on_the_list(world: World) -> None:
    world.tree = {"folders/5": ([PROD, TEST], [])}
    assert world.run("--folder", "5") == 0
    assert {one.kind for one in world.requests} == set(CALLS) - {"CANCEL_QUESTION"}
    for one in world.requests:
        call = CALLS[one.kind]
        always = {**call.fixed, "fields": call.fields, "prettyPrint": "false"}
        assert always.items() <= one.query.items()
        assert one.query.keys() - always.keys() <= {*call.chosen, "pageToken"}


def test_the_fields_are_single_and_nothing_private() -> None:
    for name, call in CALLS.items():
        words = set(re.findall(r"\w+", call.fields))
        assert call.fields
        if name in ("SEARCH_PROJECTS", "LIST_PROJECTS"):
            words.remove("displayName")
        assert not words & {
            "metadata", "networkInterfaces", "networkIP", "natIP", "tags", "description",
            "serviceAccounts", "email", "rootPassword", "initialUser", "ipAddresses", "ipAddress",
            "ipConfiguration", "userLabels", "selfLink", "owner", "acl", "projectNumber", "parent",
            "diskEncryptionKey", "connectionName", "displayName",
        }, name  # fmt: skip
        if "labels" in words:
            assert call.host == collect.MONITORING_HOST
            # Never all labels of a resource or a metric, only the named ones.
            assert not re.search(r"labels([,)]|$)", call.fields)
    # A wildcard only stands for the zones and regions of Compute Engine.
    for call in CALLS.values():
        assert call.fields.count("*") == 2 * call.fields.startswith("items/*/")


@pytest.mark.parametrize(
    "change",
    [
        {"method": "DELETE"},
        {"method": "POST"},
        {"host": "example.com"},
        {"path": COMPUTE + "/aggregated/instances/x"},
        {"fields": "*"},
        {"fixed": {}},
        {"chosen": ("filter",)},
    ],
)
def test_a_request_that_is_not_on_the_list_is_refused(world: World, change: Any) -> None:
    google = collect.Google()
    call = collect.LIST_SERVERS._replace(**change)
    with pytest.raises(collect.Stop, match="not on its list"):
        google.call(call, {"project": PROD})
    assert world.requests == []
    assert world.programs == []


@pytest.mark.parametrize(
    "target",
    [
        "{path}",
        "{path}?{query}&filter=x",
        "{path}?{query}&maxResults=500",
        "{path}?{query}&key=x",
        "{path}/x?{query}",
        "/{path}?{query}",
        "https://example.com{path}?{query}",
    ],
)
def test_a_target_with_anything_else_is_refused(world: World, target: str) -> None:
    call = collect.LIST_SERVERS
    query = f"maxResults=500&returnPartialSuccess=true&fields={call.fields}&prettyPrint=false"
    path = call.path.format(project=PROD)
    assert collect.is_allowed(call, f"{path}?{query}")
    with pytest.raises(collect.Stop, match="not on its list"):
        collect.Google()._send(call, target.format(path=path, query=query), None, 1)
    assert world.requests == []


@pytest.mark.parametrize("project", ["", "..", "a/b", "shop-prod?x=1", "UPPER-case", "shop\r\nx"])
def test_a_strange_place_in_a_path_is_refused(world: World, project: str) -> None:
    with pytest.raises(collect.Stop, match="not on its list"):
        collect.Google().call(collect.LIST_SERVERS, {"project": project})
    assert world.requests == []


def test_a_project_with_a_domain_in_its_id(world: World) -> None:
    old = "example.com:shop-old-1"
    world.projects.append(world.project(old, "481516234209", "Old shop"))
    world.accounts[old] = ACCOUNT
    world.estates[old] = {"instances": [vm("web-shop-old-1", "31")]}
    assert world.run("--project", old) == 0
    assert world.sent("LIST_SERVERS", old)
    assert world.data["servers"][0]["name"] == "web-PROJECT"


def test_there_is_no_other_way_out() -> None:
    imports = set()
    for node in ast.walk(TREE):
        if isinstance(node, ast.Import):
            imports |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module)
    assert imports == {
        "__future__", "argparse", "array", "collections", "contextlib", "datetime",
        "decimal", "hashlib",
        "http.client", "json", "math", "os", "re", "shutil", "ssl", "stat", "subprocess", "sys",
        "tempfile", "threading", "time", "unicodedata", "urllib.parse",
    }  # fmt: skip
    for name in ("subprocess", "http", "ssl", "HTTPSConnection", "_exchange", "_token"):
        assert uses(name), name
        assert all(node in inside("Google") for node in uses(name)), f"{name} outside Google"
    (start,) = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("subprocess.")
    ]
    assert ast.unparse(start.func) == "subprocess.run"
    assert ast.unparse(start.args[0]) == "command"
    assert "shell" not in [one.arg for one in start.keywords]
    commands = [
        ast.unparse(node.args[0])
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "self._ask_gcloud"
    ]
    assert sorted(commands) == ["ACCOUNT_COMMAND", "TOKEN_COMMAND"]
    assert len(uses("_ask_gcloud")) == 2
    assert collect.TOKEN_COMMAND == ["gcloud", "auth", "print-access-token"]
    assert collect.ACCOUNT_COMMAND == [
        "gcloud", "auth", "list", "--filter=status:ACTIVE", "--format=value(account)",
    ]  # fmt: skip
    for name in (
        "Popen", "check_output", "HTTPConnection", "urlopen", "socket", "eval", "exec",
        "__import__", "import_module", "system", "popen", "spawn", "execv", "fork", "getenv",
        "environ", "globals", "vars", "getattr", "__dict__", "set_debuglevel", "traceback",
        "print_exc", "_create_unverified_context", "verify_mode", "check_hostname", "write_text",
        "write_bytes",
    ):  # fmt: skip
        assert uses(name) == [], f"{name} is used"
    assert all(ast.unparse(node) == "re.compile" for node in uses("compile"))


def test_files_are_written_only_by_the_helper() -> None:
    for name in ("os.fdopen", "tempfile.mkstemp", "os.replace"):
        (writer,) = [node for node in ast.walk(TREE) if ast.unparse(node) == name]
        assert writer in inside("write_private")
    opened = [
        ast.unparse(node)
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "open"
    ]
    assert sorted(opened) == [
        "cache.open(' '.join(['bill', account, month, *(named or ()), *chosen]))",
        "cache.open('sizes')",
        "cache.open(project.id)",
        "open(os.path.join(self._folder, name), encoding='utf-8')",
    ]


def test_there_is_one_exception_for_the_scanner() -> None:
    lines = TEXT_OF_SCRIPT.splitlines()
    (place,) = [number for number, one in enumerate(lines) if "nosemgrep" in one]
    rule = "python.lang.security.audit.httpsconnection-detected.httpsconnection-detected"
    assert lines[place].strip() == f"# nosemgrep: {rule}"
    assert "http.client.HTTPSConnection(call.host" in lines[place + 1]
    assert "context=self._tls" in lines[place + 1]


def test_every_connection_checks_the_certificate(monkeypatch) -> None:
    """The reason why the script may have an exception for a rule of semgrep."""
    made: list[tuple[str, ssl.SSLContext]] = []

    def connection(host: str, *, timeout: int, context: ssl.SSLContext) -> SimpleNamespace:
        made.append((host, context))
        answer = SimpleNamespace(status=200, headers={}, read=lambda _: b"")
        return SimpleNamespace(
            request=lambda *_, **__: None, getresponse=lambda: answer, close=lambda: None
        )

    monkeypatch.setattr(collect.http.client, "HTTPSConnection", connection)
    collect.Google()._exchange(collect.LIST_SERVERS, "/x", "token")
    [(host, context)] = made
    assert host == "compute.googleapis.com"
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_an_answer_is_read_in_pieces(monkeypatch) -> None:
    """On Python 3.9, read(limit) takes the memory for the whole limit, in each thread."""
    asked: list[int] = []
    content = io.BytesIO(b"x" * 200_000)

    def read(limit: int) -> bytes:
        asked.append(limit)
        return content.read(limit)

    answer = SimpleNamespace(status=200, headers={}, read=read)
    connection = SimpleNamespace(
        request=lambda *_, **__: None, getresponse=lambda: answer, close=lambda: None
    )
    monkeypatch.setattr(collect.http.client, "HTTPSConnection", lambda *_, **__: connection)
    assert collect.Google()._exchange(collect.LIST_SERVERS, "/x", "t")[2] == b"x" * 200_000
    assert set(asked) == {64 * 1024}


def test_an_answer_that_is_too_large_is_not_used(world: World, monkeypatch) -> None:
    world.rules.append(failing("LIST_DISKS", (200, {}, b" " * 200_000)))
    monkeypatch.setattr(collect, "MAX_ANSWER_BYTES", 100_000)
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["disks", "sizes"]


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(world: World, status: int) -> None:
    there = (status, {"Location": "https://example.com/x"}, b"")
    world.rules.append(failing("LIST_DISKS", there))
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 1


@pytest.mark.parametrize("token", [["x"], 5, "x" * 9_000])
def test_a_strange_token_for_the_next_page_is_not_used(world: World, token: Any) -> None:
    world.rules.append(failing("LIST_DISKS", {"items": {}, "nextPageToken": token}))
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 1


def test_a_token_of_a_page_is_only_a_parameter_of_the_same_call(world: World) -> None:
    strange = "https://example.com/?a=1&fields=*#x\r\nHost: y"
    world.rules.append(
        lambda seen: (
            {"items": {}, "nextPageToken": strange}
            if seen.kind == "LIST_DISKS" and "pageToken" not in seen.query
            else None
        )
    )
    google = collect.Google()
    rows = google.pages(collect.LIST_DISKS, {"project": PROD})
    next(rows)
    world.rules.append(failing("LIST_DISKS", {}))
    next(rows)
    first, second = world.requests
    assert second.query == {**first.query, "pageToken": strange}
    assert (second.host, second.path) == (first.host, first.path)


def test_a_list_without_an_end_is_unread(world: World, monkeypatch) -> None:
    world.rules.append(failing("LIST_DISKS", {"nextPageToken": "same"}))
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 2


def test_a_list_with_too_many_pages_is_unread(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_PAGES", 3)

    def rule(seen: Any) -> Any:
        if seen.kind != "LIST_DISKS":
            return None
        return {"nextPageToken": str(len(world.requests))}

    world.rules.append(rule)
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 4


def test_pages_of_all_lists_are_joined(world: World) -> None:
    assert world.run() == 0
    expected = world.output.read_bytes()
    shutil.rmtree(world.cache)
    world.requests.clear()
    world.page = 1
    assert world.run() == 0
    assert world.output.read_bytes() == expected
    assert len(world.sent("LIST_SERVERS", PROD)) == 5
    assert len(world.sent("SEARCH_PROJECTS")) == 4


# --- Private data -----------------------------------------------------------------------------


def test_nothing_private_reaches_the_file_the_cache_or_the_screen(
    world: World, monkeypatch, capsys
) -> None:
    original = collect.write_private
    written: dict[str, str] = {}

    def write(path: str, parts: Any) -> None:
        original(path, parts)
        written[path] = Path(path).name + Path(path).read_text()

    monkeypatch.setattr(collect, "write_private", write)
    world.rules.append(failing("LIST_DISKS", refusal(), TEST))
    assert world.run() == 0
    file = written.pop(str(world.output))
    assert len(written) == 5  # the bill, two projects, the sizes and the time of the start
    shown = capsys.readouterr()
    assert "SECRET" in str(EVERYTHING)  # it was there to be read
    for text in (file, shown.out, shown.err, *written.values()):
        for secret in ("SECRET", TOKEN, PERSON, "alice", IP, "startup", ACCOUNT, "goog-gke"):
            place = text.lower().find(secret.lower())
            assert place < 0, text[max(place - 80, 0) : place + 80]
    for known in (PROD, TEST, LAB, PROD_NUMBER, TEST_NUMBER, LAB_NUMBER):
        assert known not in file
    # The screen names each project once with its ID, and never the number.
    # Once more the one in whose history the query is.
    assert (shown.out.count(PROD), shown.out.count(TEST)) == (2, 1)
    assert PROD_NUMBER not in shown.out


def replaced(text: str, *known: str) -> str:
    return collect.Names(known).replace(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("web-shop-prod-417-a", "web-PROJECT-a"),
        ("WEBSHOP-PROD-417x", "WEBPROJECTx"),
        ("shop-prod-417-eu", "PROJECT"),  # the longest first
        ("481516234200", "PROJECT"),
        ("shop-shop-prod-417prod-417", "shop-PROJECTprod-417"),  # once, not again
        ("alice@example.com", "EMAIL"),
        ("müller@exämple.de x", "EMAIL x"),
        ("नमस्ते@उदाहरण.भारत", "EMAIL"),
        ("a@b.c%x@d.e", "EMAILEMAIL"),
        ("a@b", "a@b"),
        (f"x{GUID}y", "xIDy"),
        ("01AB23-45CD67-89EF01", "ID"),
        ("bill_01ab23_45cd67_89ef01", "bill_ID"),
        ("x01AB23-45CD67-89EF01", "x01AB23-45CD67-89EF01"),
        ("İshop-prod-417", "İPROJECT"),
        ("a\u200bb\x00c\u2028d", "abcd"),
    ],
)
def test_replacements(text: str, expected: str) -> None:
    known = ("shop-prod-417", "shop-prod-417-eu", "481516234200")
    assert replaced(text, *known) == expected


def test_the_reader_finds_nothing_that_the_script_left() -> None:
    for text in ("müller@exämple.de", "a@b.c%x@d.e", f"x{GUID}", f"a_{ACCOUNT}", "x@y@z.de"):
        found = replaced(text)
        assert gcp_inventory._redact(found) == found


def test_many_names_and_projects_do_not_take_long() -> None:
    names = collect.Names(f"project-number-{number}" for number in range(5_000))
    before = time.perf_counter()
    for number in range(20_000):
        names.replace(f"disk-{number}-of-project-number-{number % 5_000}-with-a-long-name")
    assert time.perf_counter() - before < 10


def test_equal_ids_get_the_next_number_that_is_not_in_use() -> None:
    ids = collect.Ids(collect.Names([PROD, TEST]))
    # In the order of the original names: both projects, and a name that has the number already.
    names = [f"pvc-{PROD}", f"pvc-{TEST}", "pvc-project-2"]
    ids.add("disks", "p1", [(ZONE, one) for one in names])
    assert ids.get("disks", "p1", ZONE, names[0]) == f"p1/{ZONE}/pvc-PROJECT"
    assert ids.get("disks", "p1", ZONE, names[1]) == f"p1/{ZONE}/pvc-PROJECT-2"
    ids = collect.Ids(collect.Names([PROD, TEST, "a-a-a-a"]))
    names = ["pvc-a-a-a-a-2", f"pvc-{PROD}", f"pvc-{TEST}"]
    ids.add("disks", "p1", [(ZONE, one) for one in names])
    assert [ids.get("disks", "p1", ZONE, one).split("/")[-1] for one in names] == [
        "pvc-PROJECT-2",
        "pvc-PROJECT",
        "pvc-PROJECT-3",
    ]


def test_many_equal_names_do_not_take_long() -> None:
    ids = collect.Ids(collect.Names([]))
    names = [f"pvc-{number:08x}{GUID[8:]}" for number in range(20_000)]
    ids.add("disks", "p1", [(ZONE, one) for one in names])
    assert ids.get("disks", "p1", ZONE, names[-1]) == f"p1/{ZONE}/pvc-ID-20000"


# --- A full run -------------------------------------------------------------------------------


def test_a_full_run(world: World, capsys) -> None:
    assert world.run() == 0
    data = world.data
    assert [(one["key"], one["name"], one["billing_account"]) for one in data["projects"]] == [
        ("p1", "Production", "b1"),
        ("p2", "Test", "b1"),
    ]
    assert world.about("Test")["unread"] == []
    assert world.about()["unread"] == ["sizes"]  # zz-made-up-2
    assert [one["status"] for one in data["billing_accounts"]] == ["available"]
    assert data["collected_at"] == "2026-03-15T10:07:30Z"
    assert (world.output.stat().st_mode & 0o777) == 0o600

    web = world.one("servers", "web-PROJECT")
    assert web == {
        "id": f"p1/{ZONE}/web-PROJECT",
        "name": "web-PROJECT",
        "region": REGION,
        "zone": ZONE,
        "state": "running",
        "machine_type": "n2-standard-4",
        "vcpus": 4,
        "memory_gib": 16.0,
        "custom": False,
        "shared_core": False,
        "architecture": "x64",
        "gpus": 0,
        "gpu_type": None,
        "local_ssd_gib": 750,
        "os": "windows",
        "licences": [
            "windows-cloud/windows-server-2022-dc",
            "windows-sql-cloud/sql-server-2022-standard",
        ],
        "spot": False,
        "sole_tenant": False,
        "managed_group": f"p1/{REGION}/front-PROJECT",
        "kubernetes": False,
        "created_at": "2025-03-04T12:06:07Z",
        "cpu": {"hours": 5, "average": 10.5, "p95": 19.0, "maximum": 100.0},
        "memory": {"hours": 1, "average": 50.0, "p95": 60.0, "maximum": 70.0},
    }
    old = world.one("servers", "old")
    assert (old["state"], old["spot"], old["shared_core"]) == ("stopped", True, True)
    assert old["memory"] == {"hours": 1, "average": 37.5, "p95": 50.0, "maximum": 75.0}
    assert old["cpu"] is None
    gpu = world.one("servers", "gpu")
    assert (gpu["gpus"], gpu["gpu_type"], gpu["custom"]) == (2, "nvidia-tesla-t4", True)
    assert (gpu["spot"], gpu["sole_tenant"], gpu["os"]) == (True, True, "unknown")
    assert gpu["licences"] == ["PROJECT/own", "elsewhere/x"]
    node = world.one("servers", "node")
    assert (node["kubernetes"], node["managed_group"]) == (True, f"p1/{ZONE}/nodes")
    assert (node["gpus"], node["gpu_type"], node["os"]) == (1, "nvidia-tesla-a100", "linux")
    strange = world.one("servers", "strange")
    assert (strange["vcpus"], strange["memory_gib"], strange["architecture"]) == (None, None, None)
    assert (strange["state"], strange["created_at"]) == ("other", None)

    shown = capsys.readouterr().out
    assert "Not read, because they have no billing: Lab" in shown
    assert "p1  Production (shop-prod-417)" in shown
    assert "Gone" not in shown
    assert "Servers:            6, 4 running" in shown
    assert "Without CPU figures: 3 of 4 running servers" in shown


def test_disks_databases_and_storage(world: World) -> None:
    assert world.run() == 0
    assert world.one("disks", "web-PROJECT")["attached_to"] == [f"p1/{ZONE}/web-PROJECT"]
    shared = world.one("disks", "shared")
    assert shared["id"] == f"p1/{REGION}/shared"
    assert shared["zones"] == ["asia-south1-a", "asia-south1-b"]
    assert shared["type"] == "hyperdisk-balanced-high-availability"
    assert (shared["size_gib"], shared["iops"], shared["throughput_mibps"]) == (100, 3000, 140)
    assert shared["attached_to"] == [f"p1/{ZONE}/gone", f"p1/{ZONE}/old"]
    pooled = world.one("disks", "pooled")
    assert (pooled["in_storage_pool"], pooled["iops"], pooled["attached_to"]) == (True, None, [])

    orders = world.one("sql_instances", "orders")
    assert (orders["vcpus"], orders["memory_gib"], orders["standby"]) == (2, 7.5, True)
    assert (orders["engine"], orders["edition"], orders["role"]) == (
        "postgresql",
        "enterprise",
        "primary",
    )
    assert (orders["storage_used_bytes"], orders["iops"]) == (7_000_000_000, 4000)
    copy = world.one("sql_instances", "orders-copy")
    assert (copy["vcpus"], copy["memory_gib"], copy["primary_id"]) == (2, 4.0, orders["id"])
    pool = world.one("sql_instances", "pool")
    assert (pool["vcpus"], pool["memory_gib"], pool["nodes"]) == (8, 64.0, 3)
    assert (pool["role"], pool["primary_id"]) == ("read_pool", orders["id"])
    tiny = world.one("sql_instances", "tiny")
    assert (tiny["state"], tiny["shared_core"], tiny["vcpus"]) == ("stopped", True, None)
    assert tiny["memory_gib"] == 0.6
    assert len(world.data["sql_instances"]) == 4

    cluster = world.one("alloydb_clusters", "ledger")
    assert cluster["id"] == f"p1/{REGION}/ledger"
    assert (cluster["storage_used_bytes"], cluster["trial"]) == (123456, False)
    main = world.one("alloydb_instances", "main")
    assert main["id"] == f"p1/{REGION}/ledger/main"
    assert (main["vcpus"], main["memory_gib"], main["standby"]) == (4, 32.0, True)
    readers = world.one("alloydb_instances", "readers")
    assert (readers["nodes"], readers["standby"], readers["state"]) == (3, False, "stopped")

    spanner = world.one("spanner_instances", "world")
    assert (spanner["config"], spanner["region"]) == ("regional-asia-south1", REGION)
    assert (spanner["processing_units"], spanner["autoscaling"]) == (100, True)
    assert spanner["storage_used_bytes"] == 100
    own = world.one("spanner_instances", "own")
    assert (own["config"], own["region"]) == ("custom-PROJECT-nam3", None)
    assert (own["id"], own["processing_units"]) == ("p1/custom-PROJECT-nam3/own", 2000)

    bucket = world.one("buckets", "PROJECT-backups")
    assert (bucket["location"], bucket["autoclass"]) == (REGION, True)
    assert bucket["sizes"] == [  # and not the class that was emptied two days ago
        {"storage_class": "STANDARD", "kind": "live", "size_bytes": 2048},
        {"storage_class": "STANDARD", "kind": "other", "size_bytes": 11},
    ]
    assert world.one("buckets", "new")["sizes"] == []


def test_commitments_and_nodes(world: World) -> None:
    assert world.run() == 0
    machine = world.one("commitments", "one-year")
    assert (machine["months"], machine["vcpus"], machine["memory_gib"]) == (12, 32, 128.0)
    assert (machine["state"], machine["auto_renew"]) == ("active", True)
    assert machine["ends_at"] == "2026-06-01T07:00:00Z"
    other = world.one("commitments", "licences")
    assert (other["category"], other["licences"], other["months"]) == ("licence", 3, 36)
    assert (other["type"], other["starts_at"]) == ("TYPE_UNSPECIFIED", None)
    assert len(world.data["commitments"]) == 2
    nodes = world.one("node_groups", "licensed")
    assert (nodes["node_type"], nodes["nodes"]) == ("n2-node-80-640", 2)


def test_an_empty_project_asks_for_no_figures(world: World) -> None:
    world.estates[TEST] = {}
    assert world.run("--project", TEST) == 0
    assert world.about("Test")["unread"] == []
    assert all(not world.data[name] for name in collect.LIMITS)
    assert not [one for one in world.requests if one.host == collect.MONITORING_HOST]


def test_each_type_of_machine_is_read_once(world: World) -> None:
    assert world.run() == 0
    asked = [one.path.split("/")[-1] for one in world.sent("READ_MACHINE_TYPE")]
    assert len(asked) == len(set(asked)) == 5


@pytest.mark.parametrize(
    ("tier", "vcpus", "memory"),
    [
        ("db-custom-2-7680", 2, 7.5),
        ("db-custom-N4-16-65536", 16, 64.0),
        ("db-custom-N4-made-up", None, None),
        ("db-n1-standard-2", 2, None),
        ("db-g1-small", None, None),
    ],
)
def test_tiers(world: World, tier: str, vcpus: int | None, memory: float | None) -> None:
    world.estates[PROD] = {"sql": [sql("orders", tier)]}
    assert world.run("--project", PROD) == 0
    orders = world.one("sql_instances", "orders")
    assert (orders["vcpus"], orders["memory_gib"]) == (vcpus, memory)
    assert world.about()["unread"] == ([] if memory else ["sizes"])


def test_usage_rules() -> None:
    assert collect.usage([], 5) is None
    found = collect.usage([1.0] * 95 + [9.0] * 5, 3.0)
    assert found == {"hours": 25, "average": 1.4, "p95": 1.0, "maximum": 3.0}
    assert collect.usage([200.0, -5.0], 900.0) == {
        "hours": 1,
        "average": 50.0,
        "p95": 100.0,
        "maximum": 100.0,
    }
    assert collect.usage([1.0] * 5_000, 1.0)["hours"] == 336


# --- Odd values -------------------------------------------------------------------------------


def paths_of(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    inside = (
        value.items()
        if isinstance(value, dict)
        else enumerate(value)
        if isinstance(value, list)
        else ()
    )
    return [path, *(one for key, part in inside for one in paths_of(part, (*path, key)))]


def with_value(value: Any, path: tuple[Any, ...], new: Any) -> Any:
    if not path:
        return new
    copy = dict(value) if isinstance(value, dict) else list(value)
    copy[path[0]] = with_value(value[path[0]], path[1:], new)
    return copy


@pytest.mark.parametrize(
    "odd", [None, "", "x" * 2_000, "\u202e/..", -1, 10**30, 1.5, True, [], {}, [None], ["x"]]
)
def test_odd_values_never_break_the_format(world: World, odd: Any) -> None:
    """Each value of each resource in turn. The strict reader accepts every file."""
    for part, rows in EVERYTHING.items():
        for path in paths_of(rows[0]):
            if not path or path[0] in PRIVATE:
                continue
            estate = {**EVERYTHING, part: [with_value(rows[0], path, odd), *rows[1:]]}
            readers = [
                SimpleNamespace(
                    project=collect.Project("p1", PROD, PROD_NUMBER, "Shop", ACCOUNT),
                    unread=set(),
                    failed=set(),
                    note=lambda *_: None,
                    found={
                        "servers": estate["instances"],
                        "disks": estate["disks"],
                        "commitments": estate["commitments"],
                        "node_groups": estate["nodeGroups"],
                        "node_templates": [one for one in estate["nodeTemplates"] if one],
                        "sql_instances": [one for one in estate["sql"] if one],
                        "tiers": TIERS,
                        "alloydb_clusters": estate["clusters"],
                        "alloydb_instances": estate["alloydb"],
                        "spanner_instances": estate["spanner"],
                        "buckets": estate["buckets"],
                    },
                )
            ]
            names = collect.Names([PROD, PROD_NUMBER])
            ids = collect.Ids(names)
            lists = collect.build(readers, names, ids, {}, {})
            resources = collect.Resources(readers, names, ids, lists)
            found = answered(BILL, "202602", [PROD], True)
            bill = [collect.Row(*(cell["v"] for cell in one["f"])) for one in found]
            projects = [one.project for one in readers]
            accounts, items, _ = collect.build_bills(
                {"b1": ("available", bill, False)},
                "202602",
                projects,
                resources,
                names,
                60_000,
                print,
            )
            assert accounts[0]["status"] == "available"
            file = {
                "format": "migrateiq-gcp-inventory",
                "version": 1,
                "collector_version": "1.0.0",
                "label": "x",
                "collected_at": "2026-03-15T10:07:30Z",
                "projects": [{"key": "p1", "name": "Shop", "billing_account": "b1", "unread": []}],
                "billing_accounts": accounts,
                "price_items": items,
                **lists,
            }
            found = gcp_inventory.parse_gcp_inventory(collect.encoded(file))
            assert isinstance(found, gcp_inventory.GcpInventory), (part, path, found)


@pytest.mark.parametrize("odd", ["", "NaN", "x", None, [], {}, True, 10**30, float(10**18), -5])
def test_odd_figures_and_sizes_never_break_the_format(world: World, monkeypatch, odd: Any) -> None:
    world.figures[PROD] = {
        key: [
            {**one, "points": [{**each, "value": {"doubleValue": odd}} for each in one["points"]]}
            for one in rows
        ]
        for key, rows in FIGURES.items()
    }
    for name, size in SIZES.items():
        monkeypatch.setitem(SIZES, name, {**size, "memoryMb": odd, "accelerators": odd})
    assert world.run() == 0
    assert world.data


@pytest.mark.parametrize("odd", [None, "x", 5, [], {}])
def test_rows_that_are_no_objects_are_left_out_and_marked(world: World, odd: Any) -> None:
    world.estates[PROD] = {part: [odd, *rows] for part, rows in EVERYTHING.items()}
    world.rules.append(failing("LIST_KUBERNETES_SERVERS", {}))
    assert world.run("--project", PROD) == 0
    assert len(world.data["servers"]) == 5
    assert {"servers", "disks", "alloydb", "buckets"} <= set(world.about()["unread"])


def test_a_strange_number_of_a_server_does_not_end_the_run(world: World) -> None:
    world.change("instances", 1, id=["12"])
    assert world.run("--project", PROD) == 0
    assert "servers" in world.about()["unread"]
    assert len(world.data["servers"]) == 4


def test_a_resource_that_cannot_be_described_is_left_out_and_marked(world: World, capsys) -> None:
    world.change("disks", 0, sizeGb="many")
    world.change("sql", 0, databaseVersion="ORACLE_23")
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["disks", "sizes", "sql_instances"]
    assert len(world.data["disks"]) == 2
    assert "1 left out: a value is not usable" in capsys.readouterr().out


# --- What could not be read -------------------------------------------------------------------

PARTS = {
    "LIST_SERVERS": ["servers"],
    "LIST_KUBERNETES_SERVERS": ["kubernetes", "sizes"],
    "READ_MACHINE_TYPE": ["sizes"],
    "FIND_MACHINE_TYPE": ["sizes"],
    "LIST_DISKS": ["disks", "sizes"],
    "LIST_MANAGED_GROUPS": ["managed_groups", "sizes"],
    "LIST_SERVERS_OF_ZONE_GROUP": ["managed_groups", "sizes"],
    "LIST_SERVERS_OF_REGION_GROUP": ["managed_groups", "sizes"],
    "LIST_COMMITMENTS": ["commitments", "sizes"],
    "LIST_NODE_GROUPS": ["node_groups", "sizes"],
    "LIST_NODE_TEMPLATES": ["sizes"],
    "LIST_SQL_INSTANCES": ["sizes", "sql_instances"],
    "LIST_SQL_TIERS": ["sizes"],
    "LIST_ALLOYDB_CLUSTERS": ["alloydb", "sizes"],
    "LIST_ALLOYDB_INSTANCES": ["alloydb", "sizes"],
    "LIST_SPANNER_INSTANCES": ["sizes", "spanner_instances"],
    "LIST_BUCKETS": ["buckets", "sizes"],
    "READ_PERCENTAGES": ["sizes", "usage"],
    "READ_FIGURES": ["sizes", "storage_used", "usage"],
    "READ_BILLING_INFO": ["billing_account", "sizes"],
}


@pytest.mark.parametrize("kind", PARTS)
def test_one_part_denied_in_one_project_does_not_stop_the_run(
    world: World, capsys, kind: str
) -> None:
    world.rules.append(failing(kind, refusal(), PROD))
    assert world.run() == 0
    assert world.about()["unread"] == PARTS[kind]
    assert world.about("Test")["unread"] == []
    assert SECRET_TEXT not in capsys.readouterr().out


def test_without_the_billing_account_the_project_is_still_read(world: World) -> None:
    world.rules.append(failing("READ_BILLING_INFO", refusal(), LAB))
    assert world.run() == 0
    lab = world.about("Lab")
    assert (lab["billing_account"], lab["unread"]) == (None, ["billing_account"])


@pytest.mark.parametrize("consumer", [PROD, PROD_NUMBER])
def test_a_service_that_is_switched_off_means_nothing_there(
    world: World, capsys, consumer: str
) -> None:
    world.rules.append(
        lambda seen: (
            switched_off(consumer)
            if seen.project == PROD and seen.host != collect.BILLING_HOST
            else None
        )
    )
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == []
    assert all(not world.data[name] for name in collect.LIMITS)
    # Once for each service, and not again.
    assert len(world.sent("LIST_SERVERS") + world.sent("LIST_DISKS")) == 1
    assert "Could not read" not in capsys.readouterr().out


def test_monitoring_that_is_switched_off_is_a_gap(world: World, capsys) -> None:
    """Other services then have nothing. Here, servers and buckets exist without their figures."""
    for kind in ("READ_PERCENTAGES", "READ_FIGURES"):
        world.rules.append(failing(kind, switched_off(PROD_NUMBER)))
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["sizes", "storage_used", "usage"]
    assert world.one("servers", "old")["memory"] is None
    assert world.one("buckets", "PROJECT-backups")["sizes"] is None
    assert len(world.sent("READ_PERCENTAGES") + world.sent("READ_FIGURES")) == 1
    shown = capsys.readouterr().out
    assert shown.count("Could not read all of usage (Cloud Monitoring is switched off") == 1
    assert shown.count("Could not read all of storage used (Cloud Monitoring is switched off") == 1


@pytest.mark.parametrize(
    "answer",
    [
        switched_off("32555940559"),
        refusal(403, "accessNotConfigured"),
        refusal(403, "accessNotConfigured", message="API of project 5 before or it is disabled"),
    ],
)
def test_a_service_that_is_off_in_another_project_says_nothing(world: World, answer: Any) -> None:
    """Such as the project of gcloud itself, for which a request can be counted."""
    world.rules.append(failing("LIST_SPANNER_INSTANCES", answer))
    assert world.run("--project", PROD) == 0
    assert "spanner_instances" in world.about()["unread"]


def test_the_project_can_also_be_named_in_the_message(world: World) -> None:
    text = f"Cloud Spanner API has not been used in project {PROD_NUMBER} before or it is disabled."
    world.rules.append(
        failing("LIST_SPANNER_INSTANCES", refusal(403, "accessNotConfigured", message=text))
    )
    assert world.run("--project", PROD) == 0
    assert "spanner_instances" not in world.about()["unread"]


@pytest.mark.parametrize(
    ("kind", "more"),
    [
        ("LIST_DISKS", {"unreachables": ["SECRET"]}),
        ("LIST_DISKS", {"items": {"zones/x": {"warning": {"code": "UNREACHABLE"}}}}),
        ("LIST_DISKS", {"warning": {"code": "LIST_OVERHEAD_QUOTA_EXCEED"}}),
        ("LIST_KUBERNETES_SERVERS", {"unreachables": ["SECRET"]}),
        ("LIST_MANAGED_GROUPS", {"unreachables": ["SECRET"]}),
        ("LIST_COMMITMENTS", {"unreachables": ["SECRET"]}),
        ("LIST_SQL_INSTANCES", {"warnings": [{"code": "REGION_UNREACHABLE"}]}),
        ("LIST_ALLOYDB_CLUSTERS", {"unreachable": ["SECRET"]}),
        ("LIST_SPANNER_INSTANCES", {"unreachable": ["SECRET"]}),
        ("LIST_BUCKETS", {"unreachable": ["SECRET"]}),
        ("READ_PERCENTAGES", {"unreachable": ["SECRET"]}),
        ("READ_FIGURES", {"executionErrors": [{"code": 5}]}),
    ],
)
def test_a_list_with_a_gap_is_used_but_marked_and_not_kept(
    world: World, capsys, kind: str, more: Any
) -> None:
    def rule(seen: Any) -> Any:
        if seen.kind != kind:
            return None
        full = mask(world.full(seen), seen.query["fields"])
        if "items" in more:
            full["items"] = {**full["items"], **{"zones/z": more["items"]["zones/x"]}}
            return full
        return {**full, **more}

    world.rules.append(rule)
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == PARTS[kind]
    assert len(world.data["disks"]) == 3
    assert len(world.data["buckets"]) == 2
    assert "SECRET" not in capsys.readouterr().out
    world.requests.clear()
    world.rules.clear()
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["sizes"]
    groups = {"LIST_SERVERS_OF_ZONE_GROUP", "LIST_SERVERS_OF_REGION_GROUP"}
    again = {"READ_MACHINE_TYPE", *(groups if kind == "LIST_MANAGED_GROUPS" else ())}
    assert {one.kind for one in world.requests} - again == {
        "SEARCH_PROJECTS", "READ_BILLING_INFO", kind,
    }  # fmt: skip


def test_bucket_sizes_that_could_not_be_read_are_null(world: World) -> None:
    world.rules.append(failing("READ_FIGURES", refusal()))
    assert world.run("--project", PROD) == 0
    assert [one["sizes"] for one in world.data["buckets"]] == [None, None]


def test_a_failure_for_databases_does_not_make_bucket_sizes_unknown(world: World) -> None:
    world.rules.append(
        lambda seen: refusal() if collect.SQL_STORAGE in seen.query.get("filter", "") else None
    )
    assert world.run("--project", PROD) == 0
    assert world.one("buckets", "new")["sizes"] == []
    assert "storage_used" in world.about()["unread"]


def test_a_figure_that_google_does_not_know_is_no_data(world: World) -> None:
    world.rules.append(failing("READ_PERCENTAGES", refusal(404, "notFound")))
    assert world.run("--project", PROD) == 0
    assert "usage" not in world.about()["unread"]


def test_a_primary_in_another_project_is_not_named(world: World) -> None:
    world.change("sql", 1, masterInstanceName=f"{TEST}:orders")
    assert world.run("--project", PROD) == 0
    assert world.one("sql_instances", "orders-copy")["primary_id"] is None


def test_a_group_that_was_deleted_in_the_meantime(world: World) -> None:
    world.rules.append(failing("LIST_SERVERS_OF_ZONE_GROUP", refusal(404, "notFound")))
    assert world.run("--project", PROD) == 0
    assert "managed_groups" not in world.about()["unread"]
    assert world.one("servers", "node")["managed_group"] is None


def test_many_groups_without_an_answer_are_given_up(world: World) -> None:
    rows = [{"name": f"g{n}", "zone": zone_url()} for n in range(200)]
    first = EVERYTHING["instanceGroupManagers"]
    world.estates[PROD] = {**EVERYTHING, "instanceGroupManagers": [*first, *rows]}
    world.rules.append(lambda seen: refusal() if "/g" in seen.path.split("Managers")[-1] else None)
    assert world.run("--project", PROD) == 0
    assert "managed_groups" in world.about()["unread"]
    assert len(world.sent("LIST_SERVERS_OF_ZONE_GROUP")) <= collect.MAX_FAILURES + 9
    # Which ones were read depends on chance, so none is used.
    assert {one["managed_group"] for one in world.data["servers"]} == {None}


@pytest.mark.parametrize("aligner", ["ALIGN_MEAN", "ALIGN_MAX"])
@pytest.mark.parametrize("metric", [collect.CPU, collect.AGENT_MEMORY])
def test_a_gap_in_one_of_two_figures_is_marked(world: World, aligner: str, metric: str) -> None:
    def rule(seen: Any) -> Any:
        query = seen.query
        if metric not in query.get("filter", "") or aligner != query.get(
            "aggregation.perSeriesAligner"
        ):
            return None
        return {**mask(world.full(seen), query["fields"]), "unreachable": ["SECRET"]}

    world.rules.append(rule)
    assert world.run("--project", PROD) == 0
    assert "usage" in world.about()["unread"]


def test_a_type_of_alloydb_with_a_gap_is_read_again(world: World) -> None:
    def rule(seen: Any) -> Any:
        if seen.kind != "FIND_MACHINE_TYPE":
            return None
        return {**mask(world.full(seen), seen.query["fields"]), "unreachables": ["SECRET"]}

    world.rules.append(rule)
    assert world.run("--project", PROD) == 0
    assert world.one("alloydb_instances", "main")["memory_gib"] == 32  # what is there is used
    world.rules.pop()
    world.requests.clear()
    assert world.run("--project", PROD) == 0
    assert len(world.sent("FIND_MACHINE_TYPE")) == 1
    assert not world.sent("READ_MACHINE_TYPE")[1:]  # only the one that Google does not know
    world.requests.clear()
    assert world.run("--project", PROD) == 0
    assert not world.sent("FIND_MACHINE_TYPE")


def test_everything_denied_in_every_project(world: World, capsys) -> None:
    world.rules.append(lambda seen: refusal() if seen.kind != "SEARCH_PROJECTS" else None)
    assert world.run() == 0
    assert "The servers could not be read in any project." in capsys.readouterr().out
    assert len(world.data["projects"]) == 3


def test_no_list_of_projects_ends_the_run(world: World, capsys) -> None:
    world.rules.append(failing("SEARCH_PROJECTS", refusal()))
    assert world.run() == 1
    shown = capsys.readouterr().out
    assert "did not give the list of projects (HTTP 403 forbidden)" in shown
    assert not world.output.exists()


def test_strange_error_codes_are_not_shown() -> None:
    odd = {"error": {"status": f"{PERSON}", "errors": [None, {"reason": 5}, "x"], "details": 4}}
    for answer in (None, {}, {"error": "x"}, {"error": []}, odd):
        assert collect.error_codes(answer) == []
        assert collect.switched_off_in(answer) == ""


def test_an_unexpected_error_shows_no_traceback(world: World, monkeypatch, capsys) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError(SECRET_TEXT)

    monkeypatch.setattr(collect, "build", broken)
    assert world.run() == 1
    shown = capsys.readouterr()
    assert "unexpected problem (RuntimeError)" in shown.out
    assert "SECRET" not in shown.out + shown.err


# --- Limits of Google -------------------------------------------------------------------------


def most_in(requests: list[SimpleNamespace], seconds: float) -> int:
    times = sorted(one.at for one in requests)
    return max(sum(start <= at < start + seconds for at in times) for start in times)


def test_the_paces_stay_below_the_limits_of_google() -> None:
    google = {
        collect.PROJECTS_HOST: {1: 4, 60: 240},
        collect.BILLING_HOST: {60: 300},
        collect.SQL_HOST: {60: 180},
        collect.ALLOYDB_HOST: {60: 180},
        collect.SPANNER_HOST: {1: 5},
    }
    for host, limits in google.items():
        pace = collect.Pace(collect.PACES[host])
        chance = random.Random(4)  # noqa: S311 - not for a secret
        now, late = 0.0, []
        original = collect.time
        collect.time = SimpleNamespace(monotonic=lambda: now)  # noqa: B023
        try:
            for _ in range(500):
                now += pace.reserve()
                late.append(SimpleNamespace(at=now + chance.uniform(0, 0.2)))
        finally:
            collect.time = original
        for seconds, most in limits.items():
            assert most_in(late, seconds) <= most, host


@pytest.mark.parametrize("reason", ["rateLimitExceeded", "userRateLimitExceeded"])
def test_too_many_requests_is_not_the_same_as_no_permission(world: World, reason: str) -> None:
    times = iter(range(3))
    world.rules.append(
        lambda seen: (
            refusal(403, reason)
            if seen.kind == "LIST_DISKS" and next(times, None) is not None
            else None
        )
    )
    assert world.run("--project", PROD) == 0
    assert "disks" not in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 4


@pytest.mark.parametrize(
    ("status", "code", "headers", "seconds"),
    [
        (500, "backendError", {}, 0),
        (0, "", {}, 0),
        (429, "x", {}, 2),
        (403, "rateLimitExceeded", {}, 2),
        (503, "x", {"Retry-After": "9"}, 9),
        (429, "x", {"retry-after": "40"}, 40),
    ],
)
def test_the_others_wait_only_if_google_asked_for_it(
    world: World, monkeypatch, status: int, code: str, headers: dict[str, str], seconds: int
) -> None:
    google = collect.Google()
    pace = google._paces[collect.COMPUTE_HOST]
    held = []
    body = json.dumps(refusal(status, code)[2]).encode()
    answers = iter([(status, headers, body), (200, {}, b"{}")])

    def wait(_: Any, seconds: float) -> None:
        held.append(pace.held())
        world.sleep(seconds)

    monkeypatch.setattr(collect.Google, "wait", wait)
    monkeypatch.setattr(collect.Google, "_exchange", lambda *_: next(answers))
    google.call(collect.LIST_DISKS, {"project": PROD})
    assert held == [0, seconds, 0]


def test_after_the_last_try_the_others_still_wait(world: World) -> None:
    google = collect.Google()
    world.rules.append(failing("LIST_DISKS", refusal(429)))
    with pytest.raises(collect.Problem, match="HTTP 429"):
        google.call(collect.LIST_DISKS, {"project": PROD})
    assert len(world.requests) == collect.MAX_TRIES
    assert google._paces[collect.COMPUTE_HOST].held() == 64
    assert google._paces[collect.SQL_HOST].held() == 0


@pytest.mark.parametrize("seconds", [400, 3600])
def test_after_a_wait_that_is_too_long_nobody_sends_or_hangs(world: World, seconds: int) -> None:
    busy = (429, {"Retry-After": str(seconds)}, b"")
    world.rules.append(lambda seen: busy if seen.host == collect.COMPUTE_HOST else None)
    before = world.clock
    assert world.run() == 0
    assert world.clock - before < 60
    sent = [one for one in world.requests if one.host == collect.COMPUTE_HOST]
    assert len(sent) <= collect.PROJECTS_AT_ONCE
    assert all("servers" in one["unread"] for one in world.data["projects"])


def test_a_request_that_waits_when_google_becomes_busy_waits_longer(
    world: World, monkeypatch
) -> None:
    google = collect.Google()
    pace = google._paces[collect.COMPUTE_HOST]
    held = []

    def wait(_: Any, seconds: float) -> None:
        world.sleep(seconds)
        if len(held) < 2:  # each time it waits, another thread is told to wait
            held.append(True)
            pace.hold(25, None)

    monkeypatch.setattr(collect.Google, "wait", wait)
    google.call(collect.LIST_DISKS, {"project": PROD})
    assert [one.at for one in world.requests] == [1050]


@pytest.mark.parametrize("error", [ConnectionResetError(SECRET_TEXT), TimeoutError()])
def test_network_errors_are_tried_again(world: World, capsys, error: Exception) -> None:
    times = iter(range(2))

    def delay(seen: Any) -> None:
        if seen.kind == "LIST_DISKS" and next(times, None) is not None:
            raise error

    world.delay = delay
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["sizes"]
    assert "SECRET" not in capsys.readouterr().out


@pytest.mark.parametrize("content", [b"[]", b"{", b'{"a": NaN}', b"[" * 100_000, b"\xff"])
def test_an_answer_that_is_no_object_is_not_used(world: World, content: bytes) -> None:
    world.rules.append(failing("LIST_DISKS", (200, {}, content)))
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == collect.MAX_TRIES


# --- The sign-in ------------------------------------------------------------------------------


def test_one_token_is_enough_for_a_short_run(world: World) -> None:
    assert world.run() == 0
    assert world.programs == [collect.TOKEN_COMMAND, collect.ACCOUNT_COMMAND]


def test_a_refused_token_is_replaced_once(world: World) -> None:
    world.rules.append(
        lambda seen: refusal(401) if seen.token[-1] == "0" and len(world.requests) > 9 else None
    )
    assert world.run() == 0
    assert world.about("Test")["unread"] == []
    assert world.programs.count(collect.TOKEN_COMMAND) == 2


def in_threads(count: int, work: Callable[[], Any]) -> list[Any]:
    """What `work` gives in each of `count` threads that start together."""
    start = threading.Barrier(count, timeout=10)
    found: list[Any] = []

    def run() -> None:
        start.wait()
        found.append(work())

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(found) == count
    return found


def test_many_threads_sign_in_once(world: World, monkeypatch) -> None:
    google = collect.Google()
    original = world.program

    def slow(command: list[str], **options: Any) -> Any:
        threading.Event().wait(0.02)
        return original(command, **options)

    monkeypatch.setattr(collect.subprocess, "run", slow)
    (token,) = set(in_threads(16, google._current_token))
    (new,) = set(in_threads(16, lambda: google._current_token(token)))
    assert new != token
    assert len(world.programs) == 2


def test_two_threads_never_get_the_same_place(world: World) -> None:
    class Limits:
        def __iter__(self) -> Any:
            yield 1, 1
            # Time for the other threads, which would show if there were no lock.
            threading.Event().wait(0.002)
            yield 1000, 1

    assert sorted(in_threads(16, collect.Pace(Limits()).reserve)) == list(range(16))


def test_a_part_that_always_refuses_the_token_is_unread(world: World) -> None:
    world.rules.append(failing("LIST_DISKS", refusal(401)))
    assert world.run("--project", PROD) == 0
    assert "disks" in world.about()["unread"]
    assert len(world.sent("LIST_DISKS")) == 2


@pytest.mark.parametrize(
    ("result", "text"),
    [
        (FileNotFoundError(SECRET_TEXT), "The gcloud CLI was not found"),
        (subprocess.TimeoutExpired("gcloud", 1, output=SECRET_TEXT.encode()), "did not answer"),
        ((1, b"", SECRET_TEXT.encode()), "gcloud auth login"),
        ((0, b"", b""), "gcloud auth login"),
        ((0, b"a\r\nHost: SECRET", b""), "gcloud auth login"),
    ],
)
def test_without_a_sign_in_the_text_is_clear(
    world: World, monkeypatch, capsys, result: Any, text: str
) -> None:
    def program(command: list[str], **_: Any) -> Any:
        if isinstance(result, Exception):
            raise result
        return subprocess.CompletedProcess(command, *result)

    monkeypatch.setattr(collect.subprocess, "run", program)
    assert world.run() == 1
    shown = capsys.readouterr()
    assert text in shown.out
    assert "SECRET" not in shown.out + shown.err
    assert world.requests == []


def test_a_sign_in_that_ends_keeps_what_is_finished(world: World, monkeypatch, capsys) -> None:
    original = world.program

    def program(command: list[str], **options: Any) -> Any:
        if command == collect.TOKEN_COMMAND and world.programs:
            return subprocess.CompletedProcess(command, 1, b"", b"SECRET")
        return original(command, **options)

    monkeypatch.setattr(collect.subprocess, "run", program)
    world.rules.append(failing("LIST_BUCKETS", refusal(401)))
    assert world.run("--project", PROD) == 1
    shown = capsys.readouterr().out
    assert "Your Google sign-in has expired" in shown
    assert "is kept until" in shown
    monkeypatch.setattr(collect.subprocess, "run", original)
    world.rules.clear()
    world.requests.clear()
    assert world.run("--project", PROD) == 0
    assert not world.sent("LIST_SERVERS")
    assert world.sent("LIST_BUCKETS")


# --- Choosing projects ------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["", "n", "no", EOFError()])
def test_without_a_yes_only_the_names_are_read(
    world: World, monkeypatch, capsys, answer: Any
) -> None:
    def ask(_: str) -> str:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", ask)
    assert collect.main(["--label", "Contoso"]) == 1
    assert "Nothing was read" in capsys.readouterr().out
    assert {one.kind for one in world.requests} == {"SEARCH_PROJECTS", "READ_BILLING_INFO"}
    assert list(world.folder.iterdir()) == []


@pytest.mark.parametrize("label", ["", " ", "x" * 65, PERSON, f"a {GUID}", "a\nb"])
def test_bad_labels_are_refused(world: World, label: str) -> None:
    with pytest.raises(SystemExit):
        collect.main(["--label", label, "--yes"])
    assert world.requests == []


def test_a_label_with_the_id_of_a_project_is_refused(world: World, capsys) -> None:
    assert collect.main(["--label", f"Our {PROD}", "--yes"]) == 1
    assert "The label has the ID of a project" in capsys.readouterr().out


@pytest.mark.parametrize("wanted", [PROD, PROD_NUMBER, "production", " Shop-Prod-417 "])
def test_projects_can_be_chosen(world: World, wanted: str) -> None:
    assert world.run("--project", wanted) == 0
    assert [one["name"] for one in world.data["projects"]] == ["Production"]
    # Also the ID of a project that was not chosen is replaced.
    assert world.one("buckets", "PROJECT-backups")


def test_a_project_that_cannot_be_chosen_ends_the_run(world: World, capsys) -> None:
    assert world.run("--project", "nothing") == 1
    assert 'cannot see a project "nothing"' in capsys.readouterr().out
    world.projects[0]["displayName"] = "Production"
    assert world.run("--project", "Production") == 1
    assert 'More than one project is called "Production"' in capsys.readouterr().out


def test_folders_and_organisations_are_walked(world: World) -> None:
    world.tree = {
        "organizations/1": ([], ["folders/2", "folders/3"]),
        "folders/2": ([TEST], ["folders/3"]),
        "folders/3": ([PROD], []),
    }
    assert world.run("--organization", "1") == 0
    assert [one["name"] for one in world.data["projects"]] == ["Production", "Test"]
    assert len(world.sent("LIST_PROJECTS")) == 3
    assert world.run("--folder", "3", "--project", "Test") == 0
    assert len(world.data["projects"]) == 2


def test_numbers_of_folders_and_organisations_are_replaced(world: World) -> None:
    organisation, folder, inner = "777000111222", "777000111333", "777000111444"
    world.tree = {
        f"organizations/{organisation}": ([], [f"folders/{folder}"]),
        f"folders/{folder}": ([TEST], [f"folders/{inner}"]),
        f"folders/{inner}": ([PROD], []),
    }
    rows = [vm(f"web-{one}", str(n)) for n, one in enumerate((organisation, folder, inner), 91)]
    world.estates[PROD] = {"instances": rows}
    assert world.run("--organization", organisation) == 0
    names = {one["name"] for one in world.data["servers"] if one["id"].startswith("p1/")}
    assert names == {"web-PROJECT"}
    assert "777000111" not in world.output.read_text()


def test_a_short_number_of_a_folder_does_not_change_other_names(world: World) -> None:
    world.tree = {"folders/1": ([PROD], [])}
    world.change("disks", 2, name="data-1")
    assert world.run("--folder", "1") == 0
    assert world.one("disks", "data-1")


@pytest.mark.parametrize(
    ("name", "text"), [("MAX_FOLDERS", "1 folders"), ("MAX_LOOKED_AT", "1 projects")]
)
def test_too_much_to_look_at_ends_the_run(
    world: World, monkeypatch, capsys, name: str, text: str
) -> None:
    monkeypatch.setattr(collect, name, 1)
    world.tree = {"folders/1": ([PROD, TEST], ["folders/2"]), "folders/2": ([], [])}
    assert world.run("--folder", "1") == 1
    assert f"There are more than {text}. Nothing was read." in capsys.readouterr().out
    assert not world.sent("LIST_SERVERS")


def test_a_folder_that_cannot_be_read_ends_the_run(world: World, capsys) -> None:
    world.rules.append(failing("LIST_FOLDERS", refusal()))
    world.tree = {"folders/2": ([PROD], [])}
    assert world.run("--folder", "2") == 1
    assert "you need the role Browser" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        world.run("--folder", "folders/2")


def test_no_project_with_billing(world: World, capsys) -> None:
    world.accounts = dict.fromkeys(world.accounts, "")
    assert world.run() == 1
    assert "no active project with billing" in capsys.readouterr().out


def test_strange_names_are_shown_and_written_safely(world: World, capsys) -> None:
    world.projects[0]["displayName"] = f"\u202eTest\x1b[31m {PERSON}"
    world.projects[1]["displayName"] = "\u200b"
    assert world.run() == 0
    assert [one["name"] for one in world.data["projects"]] == ["p1", "Test[31m EMAIL"]
    shown = capsys.readouterr().out
    assert "\x1b" not in shown
    assert "\u202e" not in shown


# --- Several projects at a time ---------------------------------------------------------------


def many_projects(world: World, count: int = 12) -> list[str]:
    """Each has its ID in names, and some parts are refused."""
    ids = [f"shop-number-{number:03}" for number in range(count)]
    world.projects = [
        world.project(one, str(481516000000 + place), f"Shop {place // 2}")
        for place, one in enumerate(ids)
    ]
    world.accounts = {one: f"01AB23-45CD67-89EF{place % 3:02}" for place, one in enumerate(ids)}
    world.estates = {
        one: {
            "instances": [
                *(vm(f"web-{ids[n]}", f"{place}{n}") for n in range(1 + place % 3)),
                vm("own", f"{place}9", f"n2-standard-{4 if place % 2 else 5}"),
            ],
            "disks": [disk(f"pvc-{ids[0]}"), disk(f"pvc-{one}")],
            "buckets": EVERYTHING["buckets"],
        }
        for place, one in enumerate(ids)
    }
    world.figures = dict.fromkeys(ids, FIGURES)
    world.rules += [
        failing("LIST_DISKS", refusal(), ids[3]),
        failing("READ_PERCENTAGES", refusal(), ids[5]),
        failing("READ_MACHINE_TYPE", refusal(), ids[0]),
        failing("READ_BILLING_INFO", refusal(), ids[7]),
    ]
    return ids


def test_the_file_does_not_depend_on_which_project_is_the_fastest(world: World, capsys) -> None:
    ids = many_projects(world)
    assert world.run() == 0
    expected = world.output.read_bytes()
    screen = sorted(capsys.readouterr().out.splitlines())
    assert world.data["projects"][3]["unread"] == ["disks"]
    chance = random.Random(4)  # noqa: S311 - not for a secret
    delays = [
        {one: 0.0 for one in ids} | {ids[0]: 0.01},  # the first is the last to end
        *({one: chance.uniform(0, 0.004) for one in ids} for _ in range(4)),
    ]
    for places in delays:
        shutil.rmtree(world.cache)
        world.output.unlink()
        world.delay = lambda seen, places=places: time.sleep(places.get(seen.project, 0))
        assert world.run() == 0
        assert world.output.read_bytes() == expected
        # The lines of the projects can come in another order, but none is lost or mixed.
        assert sorted(capsys.readouterr().out.splitlines()) == screen


def test_four_projects_are_read_at_a_time(world: World, monkeypatch) -> None:
    many_projects(world)
    together = threading.Barrier(4, timeout=10)
    lock = threading.Lock()
    now, most = [0], [0]

    def read(*_: Any) -> None:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        together.wait()
        with lock:
            now[0] -= 1

    monkeypatch.setattr(collect.Reader, "read", read)
    assert world.run() == 0
    assert most == [4]


def no_thread_is_left() -> bool:
    ours = [one for one in threading.enumerate() if one.daemon and "(run)" in one.name]
    for thread in ours:
        thread.join(5)
    return not any(thread.is_alive() for thread in ours)


def test_a_stop_in_one_project_ends_the_others_and_says_why(
    world: World, monkeypatch, capsys
) -> None:
    ids = many_projects(world)
    monkeypatch.setitem(collect.LIMITS, "servers", 6)
    world.estates[ids[3]] = {"instances": [vm(f"v{n}", str(n)) for n in range(7)]}
    world.delay = lambda seen: time.sleep(0 if seen.project == ids[3] else 0.02)
    assert world.run() == 1
    shown = capsys.readouterr().out
    assert "There are more than 6 servers" in shown
    assert "Stopped." not in shown
    assert not world.output.exists()
    assert no_thread_is_left()


def test_ctrl_c_ends_all_projects_at_once_and_keeps_what_was_read(
    world: World, monkeypatch, capsys
) -> None:
    ids = many_projects(world)
    world.rules.clear()
    waiting = threading.Semaphore(0)

    def wait(google: Any, seconds: float) -> None:
        """Google is busy for a long time, and the waiting is real."""
        if seconds >= 200:
            waiting.release()
        REAL_WAIT(google, seconds if seconds >= 200 else 0)

    original = threading.Thread.join

    def interrupted(thread: Any, timeout: float | None = None) -> None:
        if threading.current_thread() is threading.main_thread() and timeout == 0.2 and started:
            assert waiting.acquire(timeout=10)
            started.clear()
            raise KeyboardInterrupt
        original(thread, timeout)

    started = [True]
    busy = (429, {"Retry-After": "290"}, b"")
    world.rules.append(
        lambda seen: busy if seen.kind == "READ_PERCENTAGES" and not started.append(1) else None
    )
    started.clear()
    monkeypatch.setattr(collect.Google, "wait", wait)
    monkeypatch.setattr(threading.Thread, "join", interrupted)
    before = time.monotonic()
    assert world.run() == 130
    assert time.monotonic() - before < 5
    assert "Stopped.\nWhat was read is kept until" in capsys.readouterr().out
    assert not world.output.exists()
    monkeypatch.setattr(threading.Thread, "join", original)
    assert no_thread_is_left()

    world.rules.clear()
    world.requests.clear()
    assert world.run() == 0
    assert len(world.sent("LIST_SERVERS")) < len(ids)


def test_threads_cannot_keep_the_program_running() -> None:
    (made,) = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "threading.Thread"
    ]
    assert "daemon=True" in ast.unparse(made)


# --- What is kept for the next run ------------------------------------------------------------


def interrupt(world: World, kind: str = "LIST_BUCKETS") -> None:
    def rule(seen: Any) -> None:
        if seen.kind == kind:
            raise KeyboardInterrupt

    world.rules.append(rule)
    assert world.run() == 130
    world.rules.remove(rule)
    world.requests.clear()


def test_a_run_that_was_cut_off_continues_with_the_same_result(world: World) -> None:
    assert world.run("--project", PROD) == 0
    expected = world.output.read_bytes()
    shutil.rmtree(world.cache)
    interrupt(world)
    assert (world.cache.stat().st_mode & 0o777) == 0o700
    assert all((one.stat().st_mode & 0o777) == 0o600 for one in world.cache.iterdir())
    assert world.run("--project", PROD) == 0
    assert not world.sent("LIST_SERVERS")
    assert world.output.read_bytes() == expected


def test_a_run_that_read_everything_leaves_nothing(world: World) -> None:
    world.estates[PROD] = SMALL
    assert world.run() == 0
    assert not world.cache.exists()


def test_the_data_of_another_account_is_neither_used_nor_deleted(world: World) -> None:
    interrupt(world)
    kept = {one.name for one in world.cache.iterdir()}
    world.person = "bob@example.com"
    world.estates[PROD] = SMALL
    assert world.run() == 0
    assert world.sent("LIST_SERVERS")
    assert {one.name for one in world.cache.iterdir()} == kept


def test_without_a_known_account_nothing_is_kept(world: World, capsys) -> None:
    world.person = ""
    assert world.run() == 0
    assert "cannot be tied to your account" in capsys.readouterr().out
    assert not world.cache.exists()


@pytest.mark.parametrize(
    ("hours", "used"), [(0, True), (23.9, True), (24, False), (48, False), (-1, False)]
)
def test_how_long_the_cache_is_used(world: World, hours: float, used: bool) -> None:
    interrupt(world)
    world.now += timedelta(hours=hours)
    world.rules.append(failing("READ_PERCENTAGES", {}))
    world.rules.append(failing("READ_FIGURES", {}))
    assert world.run() == 0
    assert bool(world.sent("LIST_SERVERS")) != used


def test_the_data_of_another_version_is_not_used(world: World, monkeypatch) -> None:
    interrupt(world)
    monkeypatch.setattr(collect, "VERSION", "1.0.1")
    assert world.run() == 0
    assert world.sent("LIST_SERVERS")


def test_a_resumed_run_has_the_time_of_the_first(world: World) -> None:
    """Its lists are from then, and the use of the servers is that of the 14 days before."""
    interrupt(world)
    world.now += timedelta(hours=20)
    assert world.run() == 0
    assert world.data["collected_at"] == "2026-03-15T10:07:30Z"


def test_the_screen_says_that_cloud_shell_closes(world: World, monkeypatch, capsys) -> None:
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert "closes after 40 minutes without a key press" in shown
    assert "the same command goes on where it stopped" in shown
    world.person = ""  # nothing is kept
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert "closes after 40 minutes" in shown
    assert "goes on where" not in shown


@pytest.mark.parametrize("content", ["", "[]", "{", '{"steps": 5}', '{"version": "0"}'])
def test_a_damaged_file_is_read_again(world: World, content: str) -> None:
    interrupt(world)
    for one in world.cache.iterdir():
        one.write_text(content)
    assert world.run() == 0
    assert world.sent("LIST_SERVERS")
    assert world.data


def without_cache(world: World, capsys) -> None:
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert "cannot be private here" in shown
    assert "is kept until" not in shown
    assert world.data


def test_a_folder_that_others_can_open_is_not_used(world: World, capsys) -> None:
    world.cache.mkdir()
    world.cache.chmod(0o755)
    without_cache(world, capsys)
    assert list(world.cache.iterdir()) == []


def test_a_folder_that_is_a_link_is_not_used(world: World, capsys, tmp_path_factory) -> None:
    target = tmp_path_factory.mktemp("elsewhere")
    target.chmod(0o700)
    world.cache.symlink_to(target)
    without_cache(world, capsys)
    assert list(target.iterdir()) == []


def test_a_folder_of_someone_else_is_not_used(world: World, monkeypatch, capsys) -> None:
    world.cache.mkdir(mode=0o700)
    monkeypatch.setattr(collect.os, "getuid", lambda: -1)
    without_cache(world, capsys)


def test_a_folder_that_cannot_be_written_is_said_at_the_start(
    world: World, monkeypatch, capsys
) -> None:
    def mkdir(*_: Any) -> None:
        raise PermissionError(SECRET_TEXT)

    monkeypatch.setattr(collect.os, "mkdir", mkdir)
    assert world.run() == 1
    assert "cannot write in this folder" in capsys.readouterr().out
    assert not world.sent("LIST_SERVERS")


def test_a_full_disk_does_not_stop_the_run(world: World, monkeypatch, capsys) -> None:
    original = collect.write_private

    def write(path: str, parts: Any) -> None:
        if collect.CACHE_FOLDER in path:
            raise OSError(28, SECRET_TEXT)
        original(path, parts)

    monkeypatch.setattr(collect, "write_private", write)
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert shown.count("cannot be kept") == 1
    assert "Not everything that was read is kept" in shown
    assert world.data


# --- The question about the bill --------------------------------------------------------------

TABLE = collect.Table(PROD, "costs", EXPORT)
QUESTION = collect.Question(TABLE, "202602", [PROD], PROD, "EU", None, False)
JOB = "migrateiq_" + "0a" * 16
JOBS = f"/bigquery/v2/projects/{PROD}/jobs"


def test_the_question_only_reads_one_table() -> None:
    for text in (collect.DETAILED_BILL, collect.STANDARD_BILL, collect.RECENT_BILL):
        assert text.strip().startswith("WITH bill AS (\n  SELECT\n")
        assert ";" not in text
        assert text.count("TABLE_NAME") == text.count("`") + 1 == 1
        assert set(re.findall(r"@\w+", text)) == {"@month", "@projects"}
        assert re.findall(r"(?:FROM|JOIN) (\S+)", text) == [
            "UNNEST(credits)", "TABLE_NAME", "bill,", "amounts",
        ]  # fmt: skip
        words = set(re.findall(r"[A-Z_]+", text))
        assert not words & {
            "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "DROP", "ALTER", "EXPORT", "CALL",
            "EXECUTE", "TRUNCATE", "GRANT", "REVOKE", "LOAD", "DECLARE", "BEGIN", "SET", "JOIN",
            "EXTERNAL_QUERY", "INFORMATION_SCHEMA",
        }  # fmt: skip
        # The answer has the columns in the order in which the script takes them.
        last = text.rpartition("\nSELECT\n")[2].partition("\nFROM amounts")[0]
        names = [one.split(" AS ")[-1].strip() for one in last.split(",\n")]
        assert tuple(names) == collect.Row._fields
        # Rows of other projects only count for the line with the totals, and not in its sums.
        assert text.strip().endswith("HAVING chosen OR GROUPING(kind) = 1")
        for name in ("amount", "usd"):
            assert f"SUM(IF(chosen, {name}, 0)) AS {name}" in last
        # Nothing private is asked for.
        for name in ("project.name", "labels", "ancestors", "tags", "credit.name", "full_name"):
            assert name not in text
    assert "resource." not in collect.STANDARD_BILL
    every = ("DETAILED_BILL", "STANDARD_BILL", "RECENT_BILL")
    texts = [node for name in every for node in uses(name)]
    used = [node for node in texts if node in inside("body_of")]
    assert len(used) == 3
    assert len(texts) == 8  # the three definitions, and two are made from the first


def test_each_word_of_the_question_is_as_expected() -> None:
    """No engine runs the question in the tests, so any change must be checked by hand.

    The file has the text that was compared with docs/gcp-inventory-format.md, part by part.
    """
    expected = (Path(__file__).parent / "fixtures" / "gcp_bill.sql").read_text()
    expected = " ".join(re.sub(r"(?m)^\s*--.*$", "", expected).split())
    found = re.search(r"/\* RECENT_BILL (.*?) \*/ ", expected)
    assert found
    detailed = expected.replace(found[0], "")
    standard = detailed.replace("resource.global_name", "NULL").replace("resource.name", "NULL")
    assert " ".join(collect.DETAILED_BILL.split()) == detailed
    assert " ".join(collect.STANDARD_BILL.split()) == standard
    assert " ".join(collect.RECENT_BILL.split()) == expected.replace(found[0], found[1] + " ")


def test_a_body_is_made_only_when_it_is_sent() -> None:
    (one,) = [node for node in uses("body_of") if isinstance(node.ctx, ast.Load)]
    assert one in inside("_send")
    (sent,) = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "self._exchange"
    ]
    assert ast.unparse(sent) == "self._exchange(call, target, token, body)"


def test_all_input_is_a_parameter() -> None:
    text = json.loads(collect.body_of(collect.CHECK_QUESTION, JOBS, QUESTION))
    other = QUESTION._replace(month="202512", projects=["another-1", "example.com:old-2"])
    changed = json.loads(collect.body_of(collect.CHECK_QUESTION, JOBS, other))
    query, second = (one["configuration"]["query"] for one in (text, changed))
    assert query["query"] == second["query"]
    assert query["queryParameters"] != second["queryParameters"]
    started = json.loads(collect.body_of(collect.START_QUESTION, JOBS, QUESTION._replace(job=JOB)))
    assert started["jobReference"].pop("jobId") == JOB
    assert (text["configuration"].pop("dryRun"), started["configuration"].pop("dryRun")) == (
        True,
        False,
    )
    assert started == text


BAD = "x` WHERE TRUE; DROP TABLE `y"


@pytest.mark.parametrize(
    "change",
    [
        {"table": TABLE._replace(project=BAD)},
        {"table": TABLE._replace(project="Shop")},
        {"table": TABLE._replace(dataset=BAD)},
        {"table": TABLE._replace(dataset="costs.more")},
        {"table": TABLE._replace(dataset="")},
        {"table": TABLE._replace(name=BAD)},
        {"table": TABLE._replace(name="customers")},
        {"table": TABLE._replace(name=EXPORT + "`")},
        {"table": TABLE._replace(name=EXPORT + "\n")},
        {"table": TABLE._replace(name=EXPORT.replace("_45", "-45"))},
        {"month": "2026-02"},
        {"month": "202613"},
        {"month": BAD},
        {"projects": [PROD, BAD]},
        {"projects": [""]},
        {"runs_in": TEST},
        {"runs_in": BAD},
        {"location": "EU/.."},
        {"location": ""},
        {"job": JOB},  # a real run as a test run
        {"table": TABLE._replace(name=STANDARD), "recent": True},  # Google documents no such time
    ],
)
def test_a_strange_question_is_not_sent(world: World, change: Any) -> None:
    question = QUESTION._replace(**change)
    google = collect.Google()
    with pytest.raises(collect.Stop, match="not its own"):
        google.call(collect.CHECK_QUESTION, {"project": PROD}, question=question)
    assert world.requests == world.programs == []


@pytest.mark.parametrize(
    ("call", "question"),
    [
        (collect.START_QUESTION, QUESTION),
        (collect.START_QUESTION, QUESTION._replace(job="mine")),
        (collect.CHECK_QUESTION, None),
        (collect.START_QUESTION, None),
        (collect.LIST_DATASETS, QUESTION),
    ],
)
def test_each_request_has_its_own_body(world: World, call: Any, question: Any) -> None:
    with pytest.raises(collect.Stop, match="Stopped"):
        collect.Google().call(call, {"project": PROD}, question=question)
    assert world.requests == world.programs == []


def test_the_query_is_checked_before_it_runs(world: World) -> None:
    assert world.run() == 0
    kinds = [one.kind for one in world.requests if one.host == collect.BIGQUERY_HOST]
    assert kinds[-3:] == ["CHECK_QUESTION", "START_QUESTION", "READ_ROWS"]
    (check,), (start,) = world.sent("CHECK_QUESTION"), world.sent("START_QUESTION")
    job = start.body["jobReference"].pop("jobId")
    assert re.fullmatch("migrateiq_[0-9a-f]{32}", job)
    assert check.body["configuration"].pop("dryRun") is True
    assert start.body["configuration"].pop("dryRun") is False
    assert check.body == start.body
    # Only the chosen projects are in it.
    assert LAB not in json.dumps(start.body)


def checked(**query: Any) -> Rule:
    """A test run with another answer."""
    size = query.pop("size", "5")
    only = {"projectId": PROD, "datasetId": "costs", "tableId": EXPORT}
    about = {"statementType": "SELECT", "referencedTables": [only], **query}
    return failing("CHECK_QUESTION", {"statistics": {"totalBytesProcessed": size, "query": about}})


ONLY = {"projectId": PROD, "datasetId": "costs", "tableId": EXPORT}


@pytest.mark.parametrize(
    "answer",
    [
        {"statementType": "INSERT"},
        {"statementType": "SCRIPT"},
        {"statementType": None},
        {"referencedTables": []},
        {"referencedTables": None},
        {"referencedTables": [ONLY, {**ONLY, "tableId": "customers"}]},
        {"referencedTables": [{**ONLY, "tableId": STANDARD}]},
        {"size": None},
        {"size": "-1"},
        {"size": "x"},
    ],
)
def test_a_query_that_would_do_something_else_is_not_run(world: World, answer: Any) -> None:
    world.rules.append(checked(**answer))
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    assert not world.sent("START_QUESTION")


def test_the_size_is_shown_and_limited(world: World, capsys) -> None:
    world.size = 100 * collect.GIB
    assert world.run() == 0
    assert "reads 100.00 GiB" in capsys.readouterr().out
    assert the_bill(world)["status"] == "available"
    assert len(world.sent("CHECK_QUESTION")) == 1  # the whole table, so nothing can be missing
    world.size += 1
    world.recent_size = world.size
    world.requests.clear()
    shutil.rmtree(world.cache)
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert "b1: the bill is not read, because the export is too large" in shown
    assert "gcp_billing_export_v1_..." in shown  # what to do
    assert the_bill(world)["status"] == "not_asked"
    assert not world.sent("START_QUESTION")


def test_of_a_table_that_is_too_large_only_the_last_part_is_read(world: World, capsys) -> None:
    world.size, world.recent_size = 900 * collect.GIB, 7 * collect.GIB
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    shown = capsys.readouterr().out
    assert "the whole export has 900 GiB" in shown
    assert "reads 7.00 GiB" in shown
    assert "a few can be missing" in shown
    (start,) = world.sent("START_QUESTION")
    assert "_PARTITIONTIME" in start.body["configuration"]["query"]["query"]
    assert the_bill(world)["notes"] == ["late_costs_missing"]
    # A run that goes on says the same, on the screen and in the file.
    expected = world.output.read_bytes()
    world.requests.clear()
    assert world.run() == 0
    assert "a few can be missing" in capsys.readouterr().out
    assert not world.sent("CHECK_QUESTION")
    assert world.output.read_bytes() == expected


def test_a_table_that_demands_a_limit_gets_one(world: World, capsys) -> None:
    """Its owner can have set that no question may read all of it."""
    world.recent_size = 7 * collect.GIB

    def rule(seen: Any) -> Any:
        whole = seen.kind == "CHECK_QUESTION" and "_PARTITIONTIME" not in str(seen.body)
        return refusal(400, "invalidQuery") if whole else None

    world.rules.append(rule)
    assert world.run() == 0
    bill = the_bill(world)
    assert (bill["status"], bill["notes"]) == ("available", ["late_costs_missing"])
    assert "Google did not accept the query for the whole export" in capsys.readouterr().out


def test_the_standard_export_gets_no_limit(world: World) -> None:
    world.exports = {(PROD, "costs"): {STANDARD: BILL}}
    world.rules.append(failing("CHECK_QUESTION", refusal(400, "invalidQuery")))
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    assert len(world.sent("CHECK_QUESTION")) == 1


def test_the_project_that_worked_is_asked_first_for_the_next_bill(world: World) -> None:
    other = EXPORT.replace("01AB23", "FFFFFF")
    world.exports = {(LAB, "costs"): {EXPORT: BILL}, (LAB, "more"): {other: [cost(5)]}}
    world.rules.append(failing("CHECK_QUESTION", refusal(), LAB))
    world.rules.append(failing("CHECK_QUESTION", refusal(), PROD))
    assert world.run("--billing-table", f"{LAB}.more.{other}") == 0
    assert {one["status"] for one in world.data["billing_accounts"]} == {"available"}
    assert [one.project for one in world.sent("CHECK_QUESTION")] == [LAB, PROD, TEST, TEST]


def test_only_some_projects_are_tried_for_a_query(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_RUNS_IN", 2)
    world.exports = {(LAB, "costs"): {EXPORT: BILL}}
    world.rules.append(failing("CHECK_QUESTION", refusal()))
    assert world.run() == 0
    assert the_bill(world)["status"] == "denied"
    assert [one.project for one in world.sent("CHECK_QUESTION")] == [LAB, PROD]


def test_a_large_table_without_a_time_of_loading_is_not_read(world: World) -> None:
    world.size = 900 * collect.GIB

    def rule(seen: Any) -> Any:
        wrong = seen.kind == "CHECK_QUESTION" and "_PARTITIONTIME" in str(seen.body)
        return refusal(400, "invalidQuery") if wrong else None

    world.rules.append(rule)
    assert world.run() == 0
    assert the_bill(world)["status"] == "not_asked"
    assert not world.sent("START_QUESTION")


def test_a_large_standard_export_is_not_cut(world: World) -> None:
    world.exports = {(PROD, "costs"): {STANDARD: BILL}}
    world.size = 900 * collect.GIB
    assert world.run() == 0
    assert the_bill(world)["status"] == "not_asked"
    assert len(world.sent("CHECK_QUESTION")) == 1


@pytest.mark.parametrize(
    ("gib", "statuses"),
    [
        # A large one that is refused does not stop a small one after it.
        ([101, 101, 9], ["not_asked", "available"]),
        ([6, 5], ["available", "not_asked"]),
        ([6, 4], ["available", "available"]),
    ],
)
def test_only_queries_that_ran_count(
    world: World, monkeypatch, gib: list[int], statuses: list[str]
) -> None:
    monkeypatch.setattr(collect, "FREE_BYTES", 10 * collect.GIB)
    other = EXPORT.replace("01AB23", "FFFFFF")
    world.exports[PROD, "more"] = {other: [cost(5)]}
    world.size = world.recent_size = 0
    sizes = iter(gib)
    original = world.full

    def full(seen: Any) -> Any:
        if seen.kind == "CHECK_QUESTION":
            world.size = world.recent_size = next(sizes) * collect.GIB
        return original(seen)

    monkeypatch.setattr(world, "full", full)
    assert world.run("--billing-table", f"{PROD}.more.{other}") == 0
    assert [one["status"] for one in world.data["billing_accounts"]] == statuses


@pytest.mark.parametrize(
    ("answer", "status"), [("y", "available"), ("", "not_asked"), (None, "not_asked")]
)
def test_above_the_free_amount_it_asks(
    world: World, monkeypatch, capsys, answer: str | None, status: str
) -> None:
    monkeypatch.setattr(collect, "FREE_BYTES", world.size - 1)
    asked = []

    def ask(text: str) -> str:
        asked.append(text)
        return "y" if text.startswith("Continue") else answer

    monkeypatch.setattr("builtins.input", ask)
    yes = ["--yes"] if answer is None else []
    assert collect.main(["--label", "x", *yes]) == 0
    assert "6.25 USD" in capsys.readouterr().out
    assert len(asked) == (0 if answer is None else 2)
    assert the_bill(world)["status"] == status
    assert bool(world.sent("START_QUESTION")) == (status == "available")


def test_before_the_start_the_screen_says_what_the_query_means(world: World, capsys) -> None:
    assert world.run() == 0
    before = capsys.readouterr().out.partition("Looking for the billing export")[0]
    for text in ("one query for each", "query history", "6.25 USD", "100 GiB", "1 TiB of a month"):
        assert text in before


# --- The bill in the file ---------------------------------------------------------------------


def the_bill(world: World, key: str = "b1") -> dict[str, Any]:
    (found,) = [one for one in world.data["billing_accounts"] if one["key"] == key]
    return found


def bill_of(world: World, *rows: Any, **tables: Any) -> dict[str, Any]:
    """The bill with only these rows in the detailed export."""
    world.exports = {(PROD, "costs"): {EXPORT: list(rows), **tables}}
    assert world.run() == 0
    return the_bill(world)


def test_the_lines_of_a_bill(world: World) -> None:
    assert world.run() == 0
    bill = the_bill(world)
    assert (bill["status"], bill["month"], bill["currency"]) == ("available", "2026-02", "INR")
    assert (bill["first_usage"], bill["last_usage"]) == (
        "2026-02-01T08:00:00Z",
        "2026-03-01T07:00:00Z",
    )
    assert bill["other_projects"] is True
    web = [one for one in bill["lines"] if one["id"] == f"p1/{ZONE}/web-PROJECT"]
    assert [(one["list"], one["kind"], one["amount"]) for one in web] == [
        ("disks", "usage", "7"),
        ("servers", "adjustment", "-4"),
        ("servers", "earlier_month", "5"),
        ("servers", "usage", "150.123456789"),
    ]
    assert web[-1]["credits"] == [
        {"type": "PROMOTION", "amount": "-2.25", "usd": "-0.026946108"},
        {"type": "SUSTAINED_USAGE_DISCOUNT", "amount": "-15.5", "usd": "-0.185628743"},
        {"type": "UNKNOWN", "amount": "-1", "usd": "-0.011976048"},
    ]
    assert {one["list"] for one in bill["lines"]} == {
        None, "servers", "disks", "sql_instances", "alloydb_clusters", "alloydb_instances",
        "spanner_instances", "buckets", "commitments",
    }  # fmt: skip
    assert {one["kind"] for one in bill["lines"]} == {
        "usage", "earlier_month", "adjustment", "commitment_fee", "tax", "rounding",
    }  # fmt: skip
    (support,) = [one for one in bill["lines"] if one["price_item"] == "0009-AAAA-0001"]
    assert (support["project"], support["region"], support["amount"]) == (None, "global", "60")
    assert bill["counted"] == [
        {"project": "p1", "service": "Cloud Run", "count": 2},
        {"project": "p1", "service": "Compute Engine", "count": 1},
    ]
    items = {one["id"]: one for one in world.data["price_items"]}
    assert "0010-AAAA-0001" not in items  # its only line is zero and was left out
    assert items["0002-AAAA-0001"]["name"] == "Balanced PD Capacity"  # the first of two
    assert items["0009-AAAA-0001"]["name"] == "Support ID"


def test_the_total_is_that_of_the_chosen_projects(world: World) -> None:
    def total(*projects: str) -> str:
        shutil.rmtree(world.cache, ignore_errors=True)
        assert world.run(*(one for name in projects for one in ("--project", name))) == 0
        return the_bill(world)["total"]

    assert total(PROD, TEST) == "449.883456789"
    assert total(PROD) == "448.383456789"
    assert total(TEST) == "61.51"  # with the costs that have no project


def test_no_other_project_is_named(world: World, capsys) -> None:
    assert world.run("--project", TEST) == 0
    assert the_bill(world)["other_projects"] is True
    text = world.output.read_text() + capsys.readouterr().out
    assert "zebra" not in text
    assert "web-" not in text


def test_without_other_projects_it_says_so(world: World) -> None:
    assert bill_of(world, cost(5))["other_projects"] is False


def test_a_bill_in_usd(world: World) -> None:
    """The rate is always 1, whatever the row says."""
    rows = [
        cost(10.1, currency="USD", currency_conversion_rate=rate, credits=[credit(-1.1)])
        for rate in (1, None, 0, 2)
    ]
    bill = bill_of(world, *rows)
    assert (bill["total"], bill["total_usd"]) == ("36", "36")


@pytest.mark.parametrize("rate", [None, 0, -1])
def test_without_a_rate_there_is_no_usd_at_all(world: World, rate: Any) -> None:
    bill = bill_of(world, cost(10), cost(1, currency_conversion_rate=rate))
    assert (bill["total"], bill["total_usd"]) == ("11", None)
    assert [one["usd"] for one in bill["lines"]] == [None]


def test_a_rate_that_nothing_needs_is_not_missing(world: World) -> None:
    bill = bill_of(
        world,
        cost(10),
        cost(0, currency_conversion_rate=None),
        cost(7, project=LAB, currency_conversion_rate=None),
    )
    assert bill["total_usd"] == "0.119760479"


def test_two_currencies_are_an_error(world: World, capsys) -> None:
    bill = bill_of(world, cost(10), cost(1, currency="USD"))
    assert (bill["status"], bill["lines"]) == ("error", [])
    assert "more than one currency" in capsys.readouterr().out
    assert world.data["price_items"] == []


def test_another_currency_of_other_projects_does_not_count(world: World) -> None:
    assert bill_of(world, cost(10), cost(1, project=LAB, currency="USD"))["currency"] == "INR"


@pytest.mark.parametrize("rows", [[], [cost(5, project=LAB)], [cost(0)], [cost(1, credits=[
    credit(0)], invoice={"month": "202601"})]])  # fmt: skip
def test_a_bill_without_lines_is_no_data(world: World, capsys, rows: Any) -> None:
    bill = bill_of(world, *rows)
    assert (bill["status"], bill["total"]) == ("no_data", None)
    assert "multi-region EU or US" in capsys.readouterr().out


def test_zero_lines_of_a_resource_stay(world: World) -> None:
    name = of_compute("instances", "11")
    bill = bill_of(world, cost(0, name, credits=[credit(0)]), cost(0, "//x.googleapis.com/a"))
    assert [(one["id"], one["amount"], one["credits"]) for one in bill["lines"]] == [
        (f"p1/{ZONE}/web-PROJECT", "0", [])
    ]
    assert bill["total"] == "0"


def test_cost_and_credit_that_cancel_each_other_stay(world: World) -> None:
    bill = bill_of(world, cost(5, credits=[credit(-5)]))
    assert bill["total"] == "0"
    assert bill["lines"][0]["credits"][0]["amount"] == "-5"


def test_odd_ids_and_places_of_the_bill(world: World) -> None:
    bill = bill_of(
        world,
        cost(1, sku=("", ""), service=("", "")),
        cost(2, sku=("x", "y"), location={"region": None, "location": "US"}),
        cost(3, service=("x", "y"), location={"region": None, "location": None}),
        cost(4, cost_type=None, location={"region": "Mumbai (India)!"}),
        cost(5, sku=("0001-AAAA-0009", "\u202e")),
        cost(6, credits=[credit(-1, "odd type"), credit(-1, ""), credit(-1, "A" * 65)]),
    )
    assert [one["price_item"] for one in bill["lines"]].count(None) == 3
    assert {one["region"] for one in bill["lines"]} == {REGION, "us", None}
    assert sum(one["kind"] == "other" for one in bill["lines"]) == 1
    assert [one["credits"] for one in bill["lines"] if one["credits"]] == [
        [{"type": "UNKNOWN", "amount": "-3", "usd": "-0.035928144"}]
    ]
    assert world.data["price_items"][-1]["name"] == "unassigned"


@pytest.mark.parametrize(
    ("row", "found"),
    [
        (cost(1, of_compute("instances", "12")), "servers"),
        (cost(1, of_compute("instances", "12", project=PROD_NUMBER)), "servers"),
        (cost(1, of_compute("instances", "12", project=TEST)), None),
        (cost(1, of_compute("instances", "12", project="unknown-5")), None),
        (cost(1, of_compute("instances", "12"), TEST), None),  # another project pays
        (cost(1, of_compute("instances", "12", "zones/asia-south1-b")), None),
        (cost(1, of_compute("nodeGroups", "licensed")), "node_groups"),
        (cost(1, of_compute("instances", "12") + "/x"), None),
        (cost(1, "x" + of_compute("instances", "12")), None),
        (cost(1, "", title="old"), "servers"),
        (cost(1, "", title="old", location={"zone": "asia-south1-b"}), None),
        (cost(1, "", title="shared", location={"zone": None}), "disks"),
        (cost(1, "", title=f"web-{PROD}"), None),  # a server and a disk have this name
        (cost(1, "//x/y", title="old"), None),
        (cost(1, of_compute("instances", "12"), sku=("0008-AAAA-0001", "Commitment")), None),
        (cost(1, f"//storage.googleapis.com/{LAB}-backups", TEST), None),
        (cost(1, f"//cloudsql.googleapis.com/projects/{PROD}/instances/outside"), None),
    ],
)
def test_which_resource_a_row_is_for(world: World, row: Any, found: str | None) -> None:
    bill = bill_of(world, row)
    assert [one["list"] for one in bill["lines"]] == [found]
    assert bill["total"] == "1"


def test_numbers_of_disks_groups_and_commitments(world: World) -> None:
    for part in ("disks", "nodeGroups", "commitments"):
        world.change(part, id="777")
    place = f"regions/{REGION}"
    bill = bill_of(
        world,
        cost(1, of_compute("disks", "777")),
        cost(1, of_compute("nodeGroups", "777")),
        cost(1, of_compute("commitments", "777", place), sku=("0008-AAAA-0001", "Commitment")),
    )
    assert [one["list"] for one in bill["lines"]] == ["commitments", "disks", "node_groups"]


def test_a_resource_that_was_left_out_of_the_file_is_only_counted(world: World) -> None:
    world.change("instances", 1, machineType="??")
    bill = bill_of(world, cost(1, of_compute("instances", "12")))
    assert bill["lines"][0]["id"] is None
    assert bill["counted"][0]["count"] == 1


def test_the_screen_says_how_much_was_found(world: World, capsys) -> None:
    bill_of(world, cost(3, of_compute("instances", "11")), cost(1, of_compute("instances", "5")))
    shown = capsys.readouterr().out
    assert "Resources that the bill names: 2. In the lists of the file: 1, with 75%" in shown
    assert "Not one was found" not in shown
    shutil.rmtree(world.cache)
    bill_of(world, cost(3, "//compute.googleapis.com/another/form"))
    assert "Not one was found" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("first", "last", "whole"),
    [(FIRST, LAST, True), (FIRST + timedelta(days=1), LAST, False), (FIRST, FIRST, False)],
)
def test_a_month_that_is_not_complete_is_said(
    world: World, capsys, first: datetime, last: datetime, whole: bool
) -> None:
    bill_of(world, cost(1, usage_start_time=first), cost(1, usage_start_time=last))
    assert ("so this is not all" not in capsys.readouterr().out) == whole
    found = gcp_inventory.parse_gcp_inventory(world.output.read_bytes())
    assert ("month_incomplete" in found.billing_accounts[0].warnings) != whole


@pytest.mark.parametrize(("place", "what"), [(12, "total"), (13, "total in USD")])
def test_lines_that_do_not_add_up_are_not_written(
    world: World, capsys, place: int, what: str
) -> None:
    def change(seen: Any) -> Any:
        if seen.kind != "READ_ROWS":
            return None
        rows = world.jobs[seen.path.split("/")[6]][1]
        rows[0]["f"][place]["v"] = "0.000000001"
        return None

    world.rules.append(change)
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    assert f"do not add up to the {what})" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("row", "with_usd"),
    [
        (cost(5, currency_conversion_rate=None), False),
        (cost(0, credits=[credit(-1)], currency_conversion_rate=0), False),
        (cost(0, currency_conversion_rate=None), True),
        (cost(5, None, LAB, currency_conversion_rate=None), True),  # not a chosen project
    ],
)
def test_usd_is_missing_only_when_a_cost_of_ours_has_no_rate(
    world: World, row: Any, with_usd: bool
) -> None:
    bill = bill_of(world, cost(10), row)
    assert (bill["total_usd"] is not None) == with_usd
    assert all((one["usd"] is not None) == with_usd for one in bill["lines"])


def test_an_unclear_answer_about_the_rate_gives_no_usd(world: World) -> None:
    def change(seen: Any) -> Any:
        if seen.kind == "READ_ROWS":
            world.jobs[seen.path.split("/")[6]][1][-1]["f"][14]["v"] = None
        return None

    world.rules.append(change)
    assert bill_of(world, cost(10))["total_usd"] is None


def test_random_bills_are_accepted_by_the_reader(world: World) -> None:
    pick_one = random.Random(5)  # noqa: S311
    names = [one["resource"]["global_name"] for one in BILL] + ["", "//x", None]
    for _ in range(25):
        rate = pick_one.choice([83.5, 0.91, None])
        rows = [
            cost(
                pick_one.choice([0, 1e-10, -3.3, 1234567.123456789, 0.0000000005, 7]),
                pick_one.choice(names),
                pick_one.choice([PROD, TEST, LAB, None, ""]),
                title=pick_one.choice(["old", "", None]),
                cost_type=pick_one.choice(["regular", "Regular", "regular", "tax", "", None, "x"]),
                currency_conversion_rate=pick_one.choice([83.5, rate]),
                usage_start_time=FIRST + timedelta(hours=pick_one.randrange(-90, 800)),
                location=pick_one.choice([{}, {"zone": None}, {"region": None, "location": None}]),
                sku=(pick_one.choice(["0001-AAAA-0001", "0001-AAAA-0002", ""]), "x"),
                credits=[
                    credit(pick_one.choice([0, -1, 2.5]), pick_one.choice(["A", "B", "", None]))
                    for _ in range(pick_one.randrange(4))
                ],
            )
            for _ in range(60)
        ]
        shutil.rmtree(world.cache, ignore_errors=True)
        bill = bill_of(world, *rows)
        assert bill["status"] == "available"
        ours = [one for one in rows if one["project"]["id"] != LAB]
        parts = [one["cost"] for one in ours]
        parts += [each["amount"] for one in ours for each in one["credits"]]
        assert Decimal(bill["total"]) == sum(map(exactly, parts))


def test_the_file_can_be_mapped_to_aws(world: World) -> None:
    """core/gcp_move.py takes the file, and finds the cost of each resource in it."""
    world.run()
    content = world.output.read_bytes()
    inventory = gcp_inventory.parse_gcp_inventory(content)
    prices = gcp_move_tests.committed.__wrapped__()
    plan = gcp_move.plan_gcp_move(
        inventory, prices["prices"], prices["sizes"], gcp_move_tests.MUMBAI
    )
    assert gcp_move.has_usable_bill(inventory)
    gcp_move_tests.check(plan)
    assert sum(bool(one.today) for one in plan.items) > 3
    assert sum(one.total for one in plan.totals) > 0


# --- Where the bill is ------------------------------------------------------------------------


def test_only_the_standard_export(world: World, capsys) -> None:
    world.exports = {(PROD, "costs"): {STANDARD: BILL}}
    assert world.run() == 0
    bill = the_bill(world)
    assert (bill["status"], bill["total"]) == ("standard_only", "449.883456789")
    assert {one["id"] for one in bill["lines"]} == {None}
    assert bill["counted"] == []
    shown = capsys.readouterr().out
    assert "no server has its own cost" in shown
    assert "Billing Account Costs Manager" in shown
    assert "multi-region EU or US" in shown


def test_a_new_detailed_export_without_the_month(world: World) -> None:
    march = cost(1, invoice={"month": "202603"})
    assert bill_of(world, march, **{STANDARD: BILL})["status"] == "standard_only"


def test_an_old_detailed_export_is_used_after_the_new_one(world: World) -> None:
    world.exports = {(PROD, "new"): {EXPORT: []}, (PROD, "old"): {EXPORT: BILL, STANDARD: BILL}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert len(world.sent("START_QUESTION")) == 2


def test_the_table_with_the_newest_data_is_used(world: World) -> None:
    other = EXPORT.replace("_01AB23_45CD67_", "_01AB23-45CD67-")
    world.exports = {(PROD, "a"): {EXPORT: [cost(1)]}, (PROD, "b"): {other: [cost(2)]}}
    world.tables = {other: {"lastModifiedTime": "1700000000000"}}
    assert world.run() == 0
    assert the_bill(world)["total"] == "2"


def test_without_an_export_the_screen_says_how_to_get_it(world: World, capsys) -> None:
    world.exports = {}
    assert world.run() == 0
    assert the_bill(world)["status"] == "no_export"
    shown = capsys.readouterr().out
    for text in ("Billing export", "detailed", "multi-region EU or US", "five days", "--billing-t"):
        assert text in shown


def test_the_export_of_another_billing_account_is_not_used(world: World) -> None:
    other = EXPORT.replace("01AB23", "FFFFFF")
    world.exports = {(PROD, "costs"): {other: BILL}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "no_export"


def test_the_export_can_be_in_a_project_that_is_not_read(world: World) -> None:
    world.exports = {(LAB, "costs"): {EXPORT: BILL}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert world.sent("LIST_DATASETS", "gone-55") == []


def test_other_projects_are_not_searched_without_need(world: World) -> None:
    assert world.run() == 0
    assert not world.sent("LIST_DATASETS", LAB)


def test_the_search_goes_on_without_a_project(world: World, capsys) -> None:
    world.exports = {(TEST, "costs"): {EXPORT: BILL}}
    world.rules.append(failing("LIST_DATASETS", refusal(), PROD))
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    world.exports = {}
    shutil.rmtree(world.cache)
    capsys.readouterr()
    assert world.run() == 0
    assert "Could not look for the billing export in all of 1 projects" in capsys.readouterr().out


def test_one_dataset_that_cannot_be_read_does_not_hide_the_next(world: World, capsys) -> None:
    world.exports = {(PROD, "a"): {}, (PROD, "b"): {EXPORT: BILL}}
    world.rules.append(lambda seen: refusal() if seen.path.endswith("/datasets/a/tables") else None)
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert "Could not look for the billing export" not in capsys.readouterr().out


def test_bigquery_can_be_switched_off(world: World, capsys) -> None:
    for project, number in ((PROD, PROD_NUMBER), (TEST, TEST_NUMBER), (LAB, LAB_NUMBER)):
        world.rules.append(failing("LIST_DATASETS", switched_off(number), project))
    assert world.run() == 0
    assert the_bill(world)["status"] == "no_export"
    assert "Could not look" not in capsys.readouterr().out


def test_the_search_ends_at_its_limit(world: World, monkeypatch, capsys) -> None:
    monkeypatch.setattr(collect, "MAX_SEARCHED", 1)
    world.exports = {(PROD, "a"): {}, (PROD, "b"): {EXPORT: BILL}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "no_export"
    assert "Could not look for the billing export in all" in capsys.readouterr().out
    assert len(world.sent("LIST_TABLES")) <= 2


@pytest.mark.parametrize("form", ["{0}.{1}.{2}", "{0}:{1}.{2}", "`{0}.{1}.{2}`"])
def test_a_table_can_be_named(world: World, form: str) -> None:
    world.exports = {(LAB, "costs"): {EXPORT: BILL}}
    assert world.run("--billing-table", form.format(LAB, "costs", EXPORT)) == 0
    assert the_bill(world)["status"] == "available"
    assert not world.sent("LIST_DATASETS")


def test_a_table_of_another_billing_account_can_be_named(world: World) -> None:
    other = EXPORT.replace("01AB23", "FFFFFF")
    world.exports[PROD, "more"] = {other: [cost(5)]}
    assert world.run("--billing-table", f"{PROD}.more.{other}") == 0
    assert [(one["key"], one["status"]) for one in world.data["billing_accounts"]] == [
        ("b1", "available"),
        ("b2", "available"),
    ]
    assert the_bill(world, "b2")["total"] == "5"


@pytest.mark.parametrize(
    "text", ["", EXPORT, f"costs.{EXPORT}", f"{PROD}.costs.customers", f"{PROD}.a b.{EXPORT}", BAD]
)
def test_a_strange_table_name_is_refused(world: World, text: str) -> None:
    with pytest.raises(SystemExit):
        world.run("--billing-table", text)
    assert world.requests == []


def test_one_table_for_each_billing_account(world: World) -> None:
    table = ["--billing-table", f"{PROD}.costs.{EXPORT}"]
    with pytest.raises(SystemExit):
        world.run(*table, "--billing-table", f"{PROD}.costs.{STANDARD}")


@pytest.mark.parametrize(
    ("kind", "answer", "status"),
    [
        ("READ_TABLE", refusal(), "denied"),
        ("READ_TABLE", refusal(404, "notFound"), "no_export"),
        ("READ_TABLE", {"type": "VIEW", "location": "EU"}, "error"),
        ("READ_TABLE", {"type": "TABLE", "location": "EU/.."}, "error"),
        ("READ_TABLE", {"type": "TABLE"}, "error"),
        ("CHECK_QUESTION", refusal(), "denied"),
        ("CHECK_QUESTION", refusal(404, "notFound"), "error"),
        ("CHECK_QUESTION", refusal(400, "invalidQuery"), "error"),
        ("START_QUESTION", refusal(), "denied"),
        ("READ_ROWS", refusal(), "denied"),
        ("READ_ROWS", refusal(400, "bytesBilledLimitExceeded"), "error"),
    ],
)
def test_a_bill_that_cannot_be_read(
    world: World, capsys, kind: str, answer: Any, status: str
) -> None:
    world.rules.append(failing(kind, answer))
    assert world.run() == 0
    assert the_bill(world)["status"] == status
    shown = capsys.readouterr().out
    assert "SECRET" not in shown
    assert ("BigQuery Data Viewer on the table" in shown) == (status == "denied")
    assert ("To try again, run the same command" in shown) or status == "no_export"
    # Never the standard export instead: the detailed one is there.
    assert not [one for one in world.sent("START_QUESTION") if STANDARD in str(one.body)]


def test_another_project_to_ask_from(world: World) -> None:
    """Who may read only the table has the right to ask in a project of their own."""
    world.exports = {(LAB, "costs"): {EXPORT: BILL}}
    world.rules.append(failing("CHECK_QUESTION", refusal(), LAB))
    world.rules.append(failing("CHECK_QUESTION", refusal(), PROD))
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert [one.project for one in world.sent("CHECK_QUESTION")] == [LAB, PROD, TEST]
    assert [one.project for one in world.sent("START_QUESTION")] == [TEST]


# --- While the query runs ---------------------------------------------------------------------


def test_a_query_that_takes_a_while(world: World) -> None:
    left = [1] * 5

    def rule(seen: Any) -> Any:
        return {"jobComplete": False} if seen.kind == "READ_ROWS" and left and left.pop() else None

    world.rules.append(rule)
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert not world.sent("CANCEL_QUESTION")


def test_a_query_that_never_ends_is_cancelled(world: World) -> None:
    world.rules.append(failing("READ_ROWS", {"jobComplete": False}))
    world.delay = lambda seen: world.sleep(45) if seen.kind == "READ_ROWS" else None
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    assert 10 <= len(world.sent("READ_ROWS")) <= 15
    (cancel,) = world.sent("CANCEL_QUESTION")
    (job,) = world.jobs
    assert cancel.path.endswith(f"/jobs/{job}/cancel")
    assert cancel.query["location"] == "EU"


@pytest.mark.parametrize("kind", ["START_QUESTION", "READ_ROWS"])
@pytest.mark.parametrize("answer", [None, refusal(503, "backendError"), refusal(404, "notFound")])
def test_ctrl_c_cancels_the_query(world: World, capsys, kind: str, answer: Any) -> None:
    def rule(seen: Any) -> None:
        if seen.kind == kind:
            raise KeyboardInterrupt

    world.rules += [rule, failing("CANCEL_QUESTION", answer)]
    assert world.run() == 130
    assert len(world.sent("CANCEL_QUESTION")) == 1
    assert "Traceback" not in capsys.readouterr().out
    assert not world.output.exists()


def test_a_start_whose_answer_was_lost(world: World) -> None:
    """The job has our own name, so that it never runs twice."""
    lost = [1]

    def rule(seen: Any) -> Any:
        if seen.kind != "START_QUESTION":
            return None
        if lost:
            lost.pop()
            world.full(seen)
            return refusal(503, "backendError")
        return refusal(409, "duplicate")

    world.rules.append(rule)
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"
    assert len(world.jobs) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"totalRows": "3"},
        {"totalRows": None},
        {"rows": None},
        {"rows": [{"f": [{"v": "1"}]}], "totalRows": "1"},
        {"rows": [{"f": [{"v": 5}] * 20}], "totalRows": "1"},
        {"rows": ["x"], "totalRows": "1"},
    ],
)
def test_strange_rows_are_not_used(world: World, change: Any) -> None:
    def rule(seen: Any) -> Any:
        return {**world.full(seen), **change} if seen.kind == "READ_ROWS" else None

    world.rules.append(rule)
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"


def test_a_bill_with_too_many_rows(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_BILL_ROWS", 5)
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    assert world.sent("CANCEL_QUESTION")


@pytest.mark.parametrize("name", ["MAX_LINES", "MAX_COUNTED", "MAX_PRICE_ITEMS"])
def test_a_bill_above_a_limit_of_the_file(world: World, monkeypatch, capsys, name: str) -> None:
    """Only this bill is left out."""
    other = EXPORT.replace("01AB23", "FFFFFF")
    world.exports[PROD, "more"] = {other: [cost(5)]}
    world.exports[PROD, "costs"][EXPORT] = [
        *BILL, cost(1, "//x.googleapis.com/a", service=SUPPORT),
    ]  # fmt: skip
    monkeypatch.setattr(collect, name, 1)
    command = ("--billing-table", f"{PROD}.more.{other}")
    assert world.run(*command) == 0
    shown = capsys.readouterr().out
    assert "b1: the bill is left out (the file has no room for it)" in shown
    assert "Choose fewer projects" in shown
    assert [one["status"] for one in world.data["billing_accounts"]] == ["error", "available"]
    assert len(world.data["price_items"]) == 1
    assert world.data["servers"]
    # The same command would give the same, so it does not ask Google again.
    world.requests.clear()
    assert world.run(*command) == 0
    assert not world.sent("CHECK_QUESTION")
    assert [one["status"] for one in world.data["billing_accounts"]] == ["error", "available"]


def many_items(servers: int = 3, items: int = 6) -> list[Any]:
    return [
        cost(10 ** (item - 3) * (1 + server), of_compute("instances", number),
             sku=(f"0001-AAAA-{item:04}", f"Item {item}"), credits=[credit(-0.0001)])
        for server, number in enumerate(["11", "12", "13"][:servers])
        for item in range(items)
    ]  # fmt: skip


def test_small_costs_are_added_up_when_there_are_too_many(
    world: World, monkeypatch, capsys
) -> None:
    rows = many_items()
    whole = bill_of(world, *rows)
    assert len(whole["lines"]) == 18
    monkeypatch.setattr(collect, "MAX_LINES", 12)
    shutil.rmtree(world.cache, ignore_errors=True)
    capsys.readouterr()
    bill = bill_of(world, *rows)
    assert (bill["total"], bill["total_usd"]) == (whole["total"], whole["total_usd"])
    assert bill["status"] == "available"
    assert len(bill["lines"]) <= 12
    shown = capsys.readouterr().out
    # The items 0 to 2 of each server: 0.006, 0.06 and 0.6, less nine credits.
    assert "9 small costs of resources, together" in shown
    assert "0.666 INR before credits" in shown
    assert (whole["notes"], bill["notes"]) == ([], ["small_costs_merged"])
    # The large ones still have their server, and the small ones their price item.
    assert sum(one["id"] is not None for one in bill["lines"]) == 9
    rest = [one for one in bill["lines"] if one["id"] is None]
    assert [one["price_item"] for one in rest] == [f"0001-AAAA-{one:04}" for one in range(3)]
    assert [one["amount"] for one in rest] == ["0.006", "0.06", "0.6"]


def test_each_resource_keeps_its_largest_cost(world: World, monkeypatch) -> None:
    fees = [
        cost(0.001, of_compute("commitments", "one-year", f"regions/{REGION}"),
             sku=(f"0008-AAAA-000{one}", "Commitment v1"))
        for one in (1, 2)
    ]  # fmt: skip
    # The largest cost of three servers, the rest of two price items, and the two fees.
    monkeypatch.setattr(collect, "MAX_LINES", 7)
    bill = bill_of(world, *many_items(items=3), *fees)
    assert len({one["id"] for one in bill["lines"] if one["list"] == "servers"}) == 3
    assert [one["list"] for one in bill["lines"]].count("commitments") == 2
    monkeypatch.setattr(collect, "MAX_LINES", 6)
    shutil.rmtree(world.cache, ignore_errors=True)
    assert bill_of(world, *many_items(items=3), *fees)["status"] == "error"


def test_free_items_need_no_room(world: World, monkeypatch) -> None:
    """Each server can have many price items that cost nothing."""
    numbers = ["11", "12", "13"]
    free = [
        cost(0, of_compute("instances", one), sku=(f"0001-BBBB-{item:04}", "Free"))
        for one in numbers
        for item in range(6)
    ]
    monkeypatch.setattr(collect, "MAX_LINES", 9)
    bill = bill_of(world, *[cost(5, of_compute("instances", one)) for one in numbers], *free)
    assert (bill["status"], bill["total"]) == ("available", "15")
    assert bill["notes"] == []  # no cost has lost its server
    assert sum(one["amount"] == "5" and one["id"] is not None for one in bill["lines"]) == 3


def test_a_free_amount_is_not_taken_for_no_cost(world: World, monkeypatch) -> None:
    """What a free trial pays is a cost. So the size of a cost is the one before credits."""
    monkeypatch.setattr(collect, "MAX_LINES", 5)
    server, other = of_compute("instances", "11"), of_compute("instances", "12")
    bill = bill_of(
        world,
        cost(900, server, sku=("0001-AAAA-0001", "x"), credits=[credit(-900, "PROMOTION")]),
        *(cost(one, server, sku=(f"0001-AAAA-000{one}", "x")) for one in (2, 3, 4)),
        *(cost(one, other, sku=(f"0001-AAAA-000{one}", "x")) for one in (2, 3, 4, 5)),
    )
    kept = {one["price_item"] for one in bill["lines"] if one["id"]}
    assert kept == {"0001-AAAA-0001", "0001-AAAA-0005"}


def test_a_discount_on_a_line_of_its_own_keeps_its_resource(world: World, monkeypatch) -> None:
    """Without it, the discount would count for the whole project."""
    monkeypatch.setattr(collect, "MAX_LINES", 4)
    server, other = of_compute("instances", "11"), of_compute("instances", "12")
    large, small, discount = (f"0001-AAAA-000{one}" for one in (1, 2, 3))
    rows = [cost(5, one, sku=(large, "x")) for one in (server, other)]
    rows += [cost(1, one, sku=(small, "x")) for one in (server, other)]
    rows += [cost(0, server, sku=(discount, "x"), credits=[credit(-1)])]
    bill = bill_of(world, *rows)
    assert bill["status"] == "available"
    assert {one["price_item"] for one in bill["lines"] if one["id"]} == {large, discount}


def test_a_bill_gets_the_room_that_is_left(world: World, monkeypatch) -> None:
    rows = many_items()
    whole = bill_of(world, *rows)
    monkeypatch.setattr(collect, "MAX_LINES", 24)
    monkeypatch.setattr(collect, "MAX_FILE_BYTES", world.output.stat().st_size - 1)
    shutil.rmtree(world.cache, ignore_errors=True)
    bill = bill_of(world, *rows)
    assert (bill["status"], bill["total"]) == ("available", whole["total"])
    assert len(bill["lines"]) <= 12
    empty = len(collect.encoded({**world.data, "billing_accounts": [], "price_items": []}))
    monkeypatch.setattr(collect, "MAX_FILE_BYTES", empty + 400)
    shutil.rmtree(world.cache, ignore_errors=True)
    assert bill_of(world, *rows)["status"] == "error"
    assert world.data["servers"]


@pytest.mark.parametrize(("day", "said"), [(1, True), (5, True), (6, False)])
def test_in_the_first_days_the_bill_can_still_change(
    world: World, capsys, day: int, said: bool
) -> None:
    world.now = datetime(2026, 3, day, 12, tzinfo=UTC)
    world.rules += [failing("READ_PERCENTAGES", {}), failing("READ_FIGURES", {})]
    assert world.run() == 0
    assert ("Google can still change the costs of last month" in capsys.readouterr().out) == said
    found = gcp_inventory.parse_gcp_inventory(world.output.read_bytes())
    warnings = gcp_inventory.summarise(found).warnings["b1"]
    assert ("month_not_final" in warnings) == said


# --- The bill in the cache --------------------------------------------------------------------


def test_the_bill_is_read_once(world: World, capsys) -> None:
    assert world.run() == 0  # one size is not known, so the cache stays
    expected = world.output.read_bytes()
    world.requests.clear()
    capsys.readouterr()
    assert world.run() == 0
    assert "read by an earlier run" in capsys.readouterr().out
    assert not [one for one in world.requests if one.host == collect.BIGQUERY_HOST]
    assert world.output.read_bytes() == expected


@pytest.mark.parametrize(
    "more", [("--project", PROD), ("--billing-table", f"{PROD}.costs.{STANDARD}")]
)
def test_another_choice_asks_again(world: World, more: tuple[str, str]) -> None:
    assert world.run() == 0
    world.requests.clear()
    assert world.run(*more) == 0
    assert world.sent("START_QUESTION")


def test_a_failure_is_not_kept(world: World) -> None:
    world.rules.append(failing("CHECK_QUESTION", refusal()))
    assert world.run() == 0
    world.rules.pop()
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"


def test_a_bill_that_is_not_usable_is_read_again(world: World) -> None:
    world.exports = {(PROD, "costs"): {EXPORT: [cost(1), cost(1, currency="USD")]}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "error"
    world.exports = {(PROD, "costs"): {EXPORT: [cost(1)]}}
    assert world.run() == 0
    assert the_bill(world)["status"] == "available"


def test_names_of_projects_that_were_not_chosen_are_not_kept(world: World) -> None:
    rows = [cost(5), cost(1, None, LAB, sku=("0000-AAAA-0001", "AAA private"),
                          service=("0000-0000-0001", "AAA private"))]  # fmt: skip
    assert bill_of(world, *rows)["other_projects"] is True
    kept = "".join(one.read_text() for one in world.cache.iterdir())
    assert "Compute Engine" in kept
    assert "AAA private" not in kept


def test_a_large_bill_is_kept_in_parts(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "ROWS_TOGETHER", 3)
    assert world.run() == 0
    expected = world.output.read_bytes()
    world.requests.clear()
    assert world.run() == 0
    assert not world.sent("START_QUESTION")
    assert world.output.read_bytes() == expected


def test_the_cache_ends_with_the_month(world: World, capsys) -> None:
    world.now = datetime(2026, 3, 31, 20, tzinfo=UTC)
    world.rules += [failing("READ_PERCENTAGES", {}), failing("READ_FIGURES", {})]
    interrupt(world)
    assert "kept until 2026-04-01 00:00 UTC" in capsys.readouterr().out
    world.now = datetime(2026, 4, 1, tzinfo=UTC)
    assert world.run() == 0
    assert world.sent("LIST_SERVERS")
    assert the_bill(world)["status"] == "no_data"  # of March


def test_the_month_of_the_bill(world: World) -> None:
    world.now = datetime(2026, 1, 1, tzinfo=UTC)
    world.rules += [failing("READ_PERCENTAGES", {}), failing("READ_FIGURES", {})]
    december = datetime(2025, 12, 10, tzinfo=UTC)
    bill = bill_of(world, cost(1, invoice={"month": "202512"}, usage_start_time=december))
    assert bill["month"] == "2025-12"


# --- Limits of the file -----------------------------------------------------------------------


@pytest.mark.parametrize("name", [*collect.LIMITS, "projects", "billing accounts"])
def test_over_a_limit_nothing_is_written(world: World, monkeypatch, capsys, name: str) -> None:
    world.output.write_text("earlier file")
    if name in collect.LIMITS:
        monkeypatch.setitem(collect.LIMITS, name, 0)
    else:
        monkeypatch.setattr(collect, f"MAX_{name.upper().replace(' ', '_')}", 0)
    assert world.run() == 1
    shown = capsys.readouterr().out
    assert f"There are more than 0 {name.replace('_', ' ')}" in shown
    assert "Choose fewer projects" in shown
    assert world.output.read_text() == "earlier file"


@pytest.mark.parametrize("name", ["MAX_FILE_BYTES", "MAX_CONTAINERS", "MAX_COMMAS"])
def test_a_file_that_is_too_large_is_not_written(
    world: World, monkeypatch, capsys, name: str
) -> None:
    monkeypatch.setattr(collect, name, 50)
    assert world.run() == 1
    assert "larger than MigrateIQ accepts" in capsys.readouterr().out
    assert not world.output.exists()


def test_the_limits_are_those_of_the_reader() -> None:
    reader = vars(gcp_inventory)
    for name, limit in collect.LIMITS.items():
        assert limit == reader[f"MAX_{name.upper()}"]
    for ours, theirs in (
        ("MAX_PROJECTS", "MAX_PROJECTS"),
        ("MAX_BILLING_ACCOUNTS", "MAX_BILLING_ACCOUNTS"),
        ("MAX_PRICE_ITEMS", "MAX_PRICE_ITEMS"),
        ("MAX_LINES", "MAX_LINES"),
        ("MAX_CREDITS", "MAX_CREDITS"),
        ("MAX_COUNTED", "MAX_COUNTED"),
        ("MAX_ATTACHMENTS", "MAX_ATTACHMENTS"),
        ("MAX_LICENCES", "MAX_LICENCES"),
        ("MAX_SIZES", "MAX_BUCKET_SIZES"),
        ("MAX_VCPUS", "MAX_VCPUS"),
        ("MAX_RATE", "MAX_RATE"),
        ("MAX_GIB", "MAX_GIB"),
        ("MAX_GIB", "MAX_COMMITTED"),
        ("MAX_STORED", "MAX_BYTES_STORED"),
        ("MAX_FILE_BYTES", "MAX_BYTES"),
        ("MAX_CONTAINERS", "MAX_CONTAINERS"),
        ("MAX_COMMAS", "MAX_COMMAS"),
        ("SHORT_TEXT", "SHORT_TEXT"),
        ("LONG_TEXT", "LONG_TEXT"),
        ("ID_TEXT", "ID_TEXT"),
    ):
        assert vars(collect)[ours] == reader[theirs], ours


def test_entries_are_counted_as_the_reader_counts_them(world: World) -> None:
    assert world.run() == 0
    skeleton = re.sub(r'"(?:[^"\\]|\\.)*"', "", world.output.read_text())
    found = collect.count_parts(world.data)
    assert found == (skeleton.count("{") + skeleton.count("["), skeleton.count(","))
