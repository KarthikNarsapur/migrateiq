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
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from migrateiq.core import gcp_inventory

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

    def look(self, host: str, method: str, target: str, headers: dict[str, str]) -> Any:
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
        return SimpleNamespace(
            kind=kind,
            host=host,
            method=method,
            path=unquote(parts.path),
            query=query,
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
            assert body is None
            self.asked = checked(made.look, self.host, method, target, headers)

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
    assert len(collect.ALLOWED_CALLS) == len(CALLS) == 23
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
    assert {one.kind for one in world.requests} == set(CALLS)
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
        collect.Google()._send(call, target.format(path=path, query=query))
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
        "__future__", "argparse", "array", "collections", "contextlib", "datetime", "hashlib",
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

    def write(path: str, data: bytes) -> None:
        original(path, data)
        written[path] = Path(path).name + data.decode()

    monkeypatch.setattr(collect, "write_private", write)
    world.rules.append(failing("LIST_DISKS", refusal(), TEST))
    assert world.run() == 0
    file = written.pop(str(world.output))
    assert len(written) == 4  # two projects, the sizes and the time of the start
    shown = capsys.readouterr()
    assert "SECRET" in str(EVERYTHING)  # it was there to be read
    for text in (file, shown.out, shown.err, *written.values()):
        for secret in ("SECRET", TOKEN, PERSON, "alice", IP, "startup", ACCOUNT, "goog-gke"):
            place = text.lower().find(secret.lower())
            assert place < 0, text[max(place - 80, 0) : place + 80]
    for known in (PROD, TEST, LAB, PROD_NUMBER, TEST_NUMBER, LAB_NUMBER):
        assert known not in file
    # The screen names each project once with its ID, and never the number.
    assert shown.out.count(PROD) == shown.out.count(TEST) == 1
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
    assert [one["status"] for one in data["billing_accounts"]] == ["not_asked"]
    assert data["price_items"] == []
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
            lists = collect.build(readers, names, {}, {})
            accounts, items = collect.read_bills([("b1", ACCOUNT)])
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


def test_without_monitoring_there_are_no_figures_and_nothing_is_missing(world: World) -> None:
    world.rules.append(failing("READ_PERCENTAGES", switched_off(PROD_NUMBER)))
    assert world.run("--project", PROD) == 0
    assert world.about()["unread"] == ["sizes"]
    assert world.one("servers", "old")["memory"] is None
    assert world.one("buckets", "PROJECT-backups")["sizes"] == []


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
    assert {one.kind for one in world.requests} - {"READ_MACHINE_TYPE"} == {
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

    def write(path: str, data: bytes) -> None:
        if collect.CACHE_FOLDER in path:
            raise OSError(28, SECRET_TEXT)
        original(path, data)

    monkeypatch.setattr(collect, "write_private", write)
    assert world.run() == 0
    shown = capsys.readouterr().out
    assert shown.count("cannot be kept") == 1
    assert "Not everything that was read is kept" in shown
    assert world.data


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
