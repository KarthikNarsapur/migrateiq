"""collector/migrateiq_collect_azure.py, run against a fake Azure. Never against the real one.

The fake sits at the network boundary: it stands in for http.client's connection and for the
Azure CLI, so all of the collector's own code runs unchanged. Its Resource Graph evaluates the
collector's queries on full resources, secrets included, so a wrong or too wide query shows.
"""

from __future__ import annotations

import ast
import base64
import contextlib
import importlib.util
import io
import json
import random
import re
import shutil
import ssl
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from migrateiq.core import azure_inventory

SCRIPT = Path(__file__).resolve().parents[2] / "collector" / "migrateiq_collect_azure.py"
_spec = importlib.util.spec_from_file_location("migrateiq_collect_azure", SCRIPT)
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)
REAL_WAIT = collect.Azure.wait  # the fixture replaces it

TENANT = "7e4a7000-0000-4000-8000-00000000000a"
PROD = "5b000000-0000-4000-8000-000000000001"
TEST = "5b000000-0000-4000-8000-000000000002"
OTHER_GUID = "0ddba110-1111-4222-8333-444455556666"
TOKEN = "fake.token-SECRET_"
ACCOUNT = "acc00000-0000-4000-8000-00000000000b"
IP = "203.0.113.7"
SECRET_TEXT = f"The client 'alice@example.com' has no access to {PROD}. {TOKEN}0"
NOW = datetime(2026, 3, 15, 10, 7, 30, tzinfo=UTC)
MONTH_END = NOW.date().replace(day=1) - timedelta(days=1)
HOST = "https://management.azure.com"


# --- An estate --------------------------------------------------------------------------------


def azure_id(kind: str, name: str, group: str = "Shop", subscription: str = PROD) -> str:
    space, *types = kind.split("/")
    path = "".join(f"/{a}/{b}" for a, b in zip(types, name.split("/"), strict=True))
    return f"/subscriptions/{subscription}/resourceGroups/{group}/providers/{space}{path}"


def resource(kind: str, name: str, properties: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A resource as Azure Resource Graph has it, with things that must never be read."""
    where = {key: more.pop(key) for key in ("group", "subscription") if key in more}
    return {
        "id": azure_id(kind, name, **where),
        "name": name.split("/")[-1],
        "type": kind.lower(),
        "location": "centralindia",
        "tags": {"password": "TAG-SECRET"},
        "identity": {"principalId": OTHER_GUID, "secret": "IDENTITY-SECRET"},
        "properties": {"secret": "PROPERTY-SECRET", "uniqueId": OTHER_GUID, **properties},
        **more,
    }


VM = "Microsoft.Compute/virtualMachines"
SCALE_SET = "Microsoft.Compute/virtualMachineScaleSets"
DISK = "Microsoft.Compute/disks"
SQL_VM = "Microsoft.SqlVirtualMachine/sqlVirtualMachines"
SQL_DB = "Microsoft.Sql/servers/databases"
SQL_POOL = "Microsoft.Sql/servers/elasticPools"
SQL_MI = "Microsoft.Sql/managedInstances"
POSTGRESQL = "Microsoft.DBforPostgreSQL/flexibleServers"
MYSQL = "Microsoft.DBforMySQL/flexibleServers"
STORAGE = "Microsoft.Storage/storageAccounts"


def vm(name: str, power: str | None = "running", size: str = "Standard_D4s_v5", **changes: Any):
    more = {key: changes.pop(key) for key in ("group", "subscription") if key in changes}
    properties = {
        "hardwareProfile": {"vmSize": size},
        "storageProfile": {
            "osDisk": {"osType": "Linux"},
            "imageReference": {"publisher": "Canonical", "offer": "ubuntu-24_04", "sku": "server"},
        },
        "osProfile": {"adminUsername": "ADMIN-SECRET", "customData": "CUSTOM-SECRET"},
        "networkProfile": {"privateIp": IP},
        "userData": "USER-DATA-SECRET",
        "timeCreated": "2025-03-04T05:06:07.1234567+00:00",
        **changes,
    }
    if power:
        properties["extended"] = {"instanceView": {"powerState": {"code": f"PowerState/{power}"}}}
    return resource(VM, name, properties, **more)


def disk(name: str, attached: str | None = None, sku: str = "Premium_LRS", **changes: Any):
    properties = {
        "diskSizeGB": 1024,
        "tier": "P30",
        "diskIOPSReadWrite": 5000,
        "diskMBpsReadWrite": 200,
        "diskState": "Attached" if attached else "Unattached",
        "timeCreated": "2025-03-04T05:06:07Z",
        "encryption": {"key": "DISK-SECRET"},
        **changes,
    }
    return resource(DISK, name, properties, sku={"name": sku}, managedBy=attached or "")


def database(kind: str, name: str, sku: dict[str, Any], **properties: Any) -> dict[str, Any]:
    secrets = {"administratorLogin": "DB-ADMIN-SECRET", "fullyQualifiedDomainName": "SECRET.net"}
    return resource(kind, name, {**secrets, **properties}, sku=sku)


def account(name: str, kind: str = "StorageV2", **properties: Any) -> dict[str, Any]:
    secrets = {"primaryEndpoints": {"blob": f"https://{name}.SECRET.net"}, "keys": "SECRET"}
    sku = {"name": "Standard_LRS"}
    return {**resource(STORAGE, name, {**secrets, **properties}, sku=sku), "kind": kind}


WEB = vm(
    f"web\u200b-{OTHER_GUID}",
    licenseType="Windows_Server",
    storageProfile={
        "osDisk": {"osType": "Windows"},
        "imageReference": {"publisher": "MicrosoftSQLServer", "offer": "sql2022", "sku": "std"},
    },
)
OLD = vm("old", "deallocated", priority="Spot", licenseType="None")
ESTATE = [
    WEB,
    OLD,
    vm(
        "flex_1", "stopped", "Standard_E8-2s_v5",
        virtualMachineScaleSet={"id": azure_id(SCALE_SET, "flex")},
        storageProfile={"osDisk": {}, "imageReference": {"id": f"/galleries/{OTHER_GUID}"}},
    ),
    vm("strange", None, "Standard_Made_Up", timeCreated=None),
    resource(
        SQL_VM, "web",
        {
            "virtualMachineResourceId": WEB["id"].upper(),
            "sqlImageSku": "Standard",
            "sqlServerLicenseType": "PAYG",
            "wsfcDomainCredentials": "SECRET",
        },
    ),
    resource(
        SCALE_SET, "uniform",
        {
            "orchestrationMode": "Uniform",
            "virtualMachineProfile": {
                "osProfile": {"adminPassword": "SECRET"},
                "storageProfile": {"osDisk": {"osType": "Linux"}},
                "priority": "Regular",
            },
        },
        sku={"name": "Standard_D4s_v5", "capacity": 3},
    ),
    resource(
        SCALE_SET, "flex", {"orchestrationMode": "Flexible"},
        sku={"name": "Standard_D4s_v5", "capacity": 1},
    ),
    disk("web_os", WEB["id"].lower()),
    disk(
        "shared", sku="PremiumV2_LRS", tier=None,
        shareInfo=[
            {"vmUri": WEB["id"]},
            {"vmUri": azure_id(VM, "gone")},
            {"vmUri": azure_id(VM, "elsewhere", subscription=OTHER_GUID)},
        ],
    ),
    disk(
        "set_disk", azure_id(SCALE_SET, "uniform") + "/virtualMachines/0",
        shareInfo=[{"vmUri": azure_id(SCALE_SET, "Uniform") + "/virtualMachines/1"}],
    ),
    # The same name as a server.
    disk("old"),
    # Not in the order of their names.
    disk(f"pvc-{PROD}", OLD["id"]),
    disk(f"pvc-{OTHER_GUID}", WEB["id"]),
    database(
        SQL_DB, "sql1/orders", {"name": "GP_S_Gen5", "tier": "GeneralPurpose", "capacity": 2},
        status="Online", maxSizeBytes=34359738368, zoneRedundant=True,
        licenseType="LicenseIncluded", creationDate="2025-01-02T03:04:05.67Z",
    ),
    database(SQL_DB, "sql1/master", {"name": "System", "tier": "System", "capacity": 0}),
    database(
        SQL_DB, "sql1/small", {"name": "Standard", "tier": "Standard", "capacity": 10},
        status="Paused", maxSizeBytes=268435456000,
    ),
    database(
        SQL_DB, "sql1/pooled", {"name": "ElasticPool", "tier": "Standard", "capacity": 20},
        elasticPoolId=azure_id(SQL_POOL, "sql1/pool1"),
    ),
    database(
        SQL_DB, "sql1/big", {"name": "HS_Gen5", "tier": "Hyperscale", "capacity": 4},
        maxSizeBytes=-1, highAvailabilityReplicaCount=3, licenseType="BasePrice",
    ),
    database(
        SQL_POOL, "sql1/pool1", {"name": "StandardPool", "tier": "Standard", "capacity": 50},
        state="Ready", maxSizeBytes=53687091200,
    ),
    database(
        SQL_MI, "mi", {"name": "BC_Gen5", "tier": "BusinessCritical", "capacity": 8},
        vCores=8, storageSizeInGB=256, storageIOps=3000, state="Ready",
        createTime="2025-01-02T03:04:05Z", dnsZone="SECRET", memorySizeInGB=40,
    ),
    database(
        POSTGRESQL, "pg", {"name": "Standard_D4s_v5", "tier": "GeneralPurpose"},
        version="16", state="Ready", storage={"storageSizeGB": 128, "iops": 500},
        highAvailability={"mode": "ZoneRedundant"}, replicationRole="Primary",
    ),
    database(
        POSTGRESQL, "pg-copy", {"name": "Standard_Made_Up", "tier": "Burstable"},
        version="16", storage={"storageSizeGB": 128}, highAvailability={"mode": "Disabled"},
        replicationRole="AsyncReplica", sourceServerResourceId=azure_id(POSTGRESQL, "PG"),
    ),
    database(
        MYSQL, "my", {"name": "Standard_D4s_v5", "tier": "GeneralPurpose"},
        version="8.0.21", state="Stopped", storage={"storageSizeGB": 20, "iops": 360},
    ),
    # Restored from the other, so it names it, but it is no replica.
    database(
        MYSQL, "my-restored", {"name": "Standard_D4s_v5", "tier": "GeneralPurpose"},
        sourceServerResourceId=azure_id(MYSQL, "my"), replicationRole="None",
    ),
    account("logs", accessTier="Hot", isHnsEnabled=True),
    account("files", kind="FileStorage"),
    account("new"),
    resource("Microsoft.KeyVault/vaults", "vault", {"value": "SECRET"}),
]  # fmt: skip
SMALL_ESTATE = [vm("web", subscription=TEST, group="rg")]


def size(name: str, kind: str = "virtualMachines", **capabilities: str) -> dict[str, Any]:
    items = [{"name": key, "value": value} for key, value in capabilities.items()]
    return {"resourceType": kind, "name": name, "capabilities": items}


SIZES = [
    size("Standard_LRS", "disks", MaxSizeGiB="4"),
    size(
        "Standard_D4s_v5", vCPUs="4", vCPUsAvailable="4", MemoryGB="16",
        CpuArchitectureType="x64",
    ),
    size(
        "Standard_E8-2s_v5", vCPUs="8", vCPUsAvailable="2", MemoryGB="64",
        CpuArchitectureType="Arm64", GPUs="0.5",
    ),
    size("Standard_Odd", vCPUs="many", MemoryGB="16"),
]  # fmt: skip


def cost(resource_id: str | None, amount: str, usd: str = "1", **more: Any) -> dict[str, Any]:
    return {
        "ResourceId": resource_id,
        "Cost": Decimal(amount),
        "PreTaxCost": Decimal(amount),
        "CostUSD": Decimal(usd),
        "ServiceName": "Virtual Machines",
        "ResourceLocation": "IN Central",
        "ChargeType": "Usage",
        "PricingModel": "OnDemand",
        "MeterCategory": "Virtual Machines",
        "Currency": "INR",
        **more,
    }


COSTS = [
    cost(WEB["id"].upper(), "1000.123456789012", "12.5"),
    cost(WEB["id"].lower(), "0.1", "0.2", MeterCategory="Bandwidth", ServiceName="Bandwidth"),
    cost(azure_id(DISK, "old"), "500", "6", ServiceName="Storage", MeterCategory="Storage"),
    cost(OLD["id"], "3", "0.3"),
    cost(azure_id(VM, "deleted-last-week"), "33", "0.4", PricingModel="Reservation"),
    cost(azure_id("Microsoft.KeyVault/vaults", "vault"), "7", "0.1", ServiceName="Key Vault"),
    cost(
        "", "-20", "-0.25", ServiceName="", ResourceLocation="  ", ChargeType=" ",
        PricingModel=None, MeterCategory="",
    ),
]  # fmt: skip


# --- The fake Azure ---------------------------------------------------------------------------


def project(row: dict[str, Any], query: str) -> dict[str, Any]:
    """The columns of a "project" of Resource Graph, in which a missing property is null."""
    found = {}
    for part in query.split("| project ")[1].split(" | ")[0].split(", "):
        name, _, path = part.partition(" = ")
        value: Any = row
        for step in (path or name).split("."):
            value = value.get(step) if isinstance(value, dict) else None
        found[name] = value
    return found


def percent_series(name: str, values: list[Any], **extra: Any) -> dict[str, Any]:
    start = NOW - timedelta(days=1)
    data = [
        {"timeStamp": collect.time_text(start + timedelta(minutes=15 * place)), "average": value}
        for place, value in enumerate(values)
    ]
    return {
        "name": {"value": name},
        "errorCode": "Success",
        "timeseries": [{"metadatavalues": [], "data": [*data, {"timeStamp": "x"}]}],
        **extra,
    }


def blob_series(tier: str, values: list[Any], end: datetime = NOW) -> dict[str, Any]:
    data = [
        {"timeStamp": collect.time_text(end - timedelta(hours=len(values) - place)), "average": one}
        for place, one in enumerate(values)
    ]
    return {"metadatavalues": [{"name": {"value": "tier"}, "value": tier}], "data": data}


def refusal(status: int = 403, code: str = "AuthorizationFailed", **headers: str):
    """An answer of Azure with an error. Its text names a person and holds a token."""
    return status, headers, {"error": {"code": code, "message": SECRET_TEXT}}


API_VERSIONS = {
    "subscriptions": "2022-12-01",
    "resources": "2024-04-01",
    "skus": "2021-07-01",
    "metrics": "2023-10-01",
    "query": "2026-06-01",
}

Answer = Any
Rule = Callable[[SimpleNamespace], Answer]


class World:
    """Azure as the collector sees it, a clock that nobody waits for, and a record of both."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.RLock()
        self.clock = 1_000.0
        self.now = NOW
        self.requests: list[SimpleNamespace] = []
        self.programs: list[list[str]] = []
        self.token_life = 3600.0
        self.claims: Any = {"oid": ACCOUNT, "tid": TENANT}
        self.tenant = TENANT
        self.rules: list[Rule] = []  # the first that gives an answer wins
        self.subscriptions = [
            {"subscriptionId": TEST, "displayName": "Test", "state": "Enabled"},
            {"subscriptionId": PROD, "displayName": "Production", "state": "Enabled"},
            {"subscriptionId": OTHER_GUID, "displayName": "Closed", "state": "Disabled"},
        ]
        self.estates = {PROD: ESTATE, TEST: SMALL_ESTATE}
        self.costs = {PROD: COSTS, TEST: []}
        self.page = 1000
        self.delay: Callable[[str, bytes | None], Any] = lambda target, body: None

    # The clock. Nothing in these tests waits in real time.

    def sleep(self, seconds: float) -> None:
        with self.lock:
            self.clock += seconds

    def time(self) -> float:
        return NOW.timestamp() + self.clock

    # The Azure CLI

    def program(self, command: list[str], **options: Any) -> Any:
        assert not options.get("shell")
        assert options["timeout"] == 120
        claims = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).decode().rstrip("=")
        answer = {
            "accessToken": f"fake.{claims}.SECRET_{len(self.programs)}",
            "expires_on": int(self.time() + self.token_life),
            "subscription": PROD,
            "tenant": self.tenant,
            "tokenType": "Bearer",
        }
        self.programs.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(answer).encode(), b"")

    # The network

    def answer(self, method: str, target: str, body: bytes | None, headers: dict[str, str]):
        with self.lock:
            parts = urlsplit(target)
            assert target.startswith("/")
            assert headers["Authorization"].startswith("Bearer fake.")
            assert "SECRET" not in target + str(body)
            seen = SimpleNamespace(
                method=method,
                path=unquote(parts.path),
                query={name: value[0] for name, value in parse_qs(parts.query).items()},
                body=json.loads(body) if body else None,
                token=headers["Authorization"].removeprefix("Bearer "),
                at=self.clock,
            )
            seen.kind = seen.path.split("/")[-1].lower()
            found = re.match("/subscriptions/([^/]+)", seen.path)
            seen.subscription = found[1] if found else None
            if seen.kind == "resources":
                (seen.subscription,) = seen.body["subscriptions"]
                seen.type = re.search("type =~ '([^']+)'", seen.body["query"])[1]
            if "$skiptoken" not in seen.query:  # Azure may choose another one for its links
                assert seen.query["api-version"] == API_VERSIONS[seen.kind]
            self.requests.append(seen)
            for rule in self.rules:
                answer = rule(seen)
                if answer is not None:
                    return answer
            return getattr(self, f"_{seen.kind}")(seen)

    def _subscriptions(self, _: Any) -> Answer:
        return {"value": self.subscriptions}

    def _resources(self, seen: Any) -> Answer:
        options = seen.body["options"]
        assert options["resultFormat"] == "objectArray"
        assert options["$top"] == 1000
        rows = [one for one in self.estates[seen.subscription] if one["type"] == seen.type]
        if "name !~ 'master'" in seen.body["query"]:
            rows = [one for one in rows if one["name"] != "master"]
        rows = [project(one, seen.body["query"]) for one in rows]
        start = int(options.get("$skipToken", "0"))
        page = rows[start : start + self.page]
        answer = {
            "totalRecords": len(rows),
            "count": len(page),
            "data": page,
            "resultTruncated": "false",
        }
        if start + self.page < len(rows):
            answer["$skipToken"] = str(start + self.page)
        return answer

    def _skus(self, seen: Any) -> Answer:
        assert re.fullmatch(r"location eq '[a-z0-9]+'", seen.query["$filter"])
        return {"value": SIZES}

    def _metrics(self, seen: Any) -> Answer:
        assert seen.query["aggregation"] == "Average"
        start, end = (datetime.fromisoformat(one) for one in seen.query["timespan"].split("/"))
        if "/blobServices/" in seen.path:
            assert seen.query["metricnames"] == "BlobCapacity"
            assert seen.query["$filter"] == "Tier eq '*'"
            assert seen.query["interval"] == "PT1H"
            assert seen.query["top"] == "50"
            assert end - start == timedelta(days=3)
            assert (end.minute, end.second) == (0, 0)
            series = []
            if "/logs/" in seen.path:
                series = [blob_series("Hot", [5, 2048]), blob_series("Archive", [9, 1, None])]
            return {"value": [{"name": {"value": "BlobCapacity"}, "timeseries": series}]}
        assert seen.query["metricnames"] == "Percentage CPU,Available Memory Percentage"
        assert seen.query["interval"] == "PT15M"
        assert end - start == timedelta(days=14)
        assert (end.minute, end.second) == (0, 0)
        return {
            "value": [
                percent_series("Percentage CPU", [*range(1, 21), 100.5]),
                percent_series("Available Memory Percentage", [40, 60, None]),
            ]
        }

    def _query(self, seen: Any) -> Answer:
        body = seen.body
        assert body["type"] == "AmortizedCost"
        assert body["timeframe"] == "Custom"
        assert body["timePeriod"] == {
            "from": f"{MONTH_END.replace(day=1)}T00:00:00Z",
            "to": f"{MONTH_END}T23:59:59Z",
        }
        sums = [one["name"] for one in body["dataset"]["aggregation"].values()]
        assert len(groups(seen)) == 2
        assert len(sums) <= 2
        # Not in the order of the question, because Azure does not promise one.
        names = ["Currency", *groups(seen), *sums]
        rows = [[one[name] for name in names] for one in self.costs[seen.subscription]]
        columns = [{"name": name, "type": "x"} for name in names]
        return {"properties": {"columns": columns, "rows": rows, "nextLink": None}}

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
        """The file, after both checks of its format."""
        content = self.output.read_bytes()
        found = azure_inventory.parse_azure_inventory(content)
        assert isinstance(found, azure_inventory.AzureInventory), found
        data = json.loads(content)
        check_format(data)
        return data

    def about(self, name: str = "Production") -> dict[str, Any]:
        return next(one for one in self.data["subscriptions"] if one["name"] == name)

    def one(self, part: str, name: str) -> dict[str, Any]:
        (found,) = [one for one in self.data[part] if one["name"] == name]
        return found

    def sent(self, kind: str, **values: Any) -> list[SimpleNamespace]:
        return [
            one
            for one in self.requests
            if one.kind == kind and all(vars(one).get(key) == v for key, v in values.items())
        ]


def groups(seen: Any) -> list[str]:
    return [one["name"] for one in seen.body["dataset"]["grouping"]]


def plain(value: Any) -> Any:
    """json cannot write a Decimal. As a float it is what Azure sends."""
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    made = World(tmp_path)

    class Connection:
        def __init__(self, host: str, *, timeout: float, context: ssl.SSLContext) -> None:
            assert host == "management.azure.com"
            assert timeout == collect.TIMEOUT
            assert context.verify_mode == ssl.CERT_REQUIRED
            assert context.check_hostname

        def request(self, method, target, body=None, headers=None) -> None:
            self.asked = (method, target, body, headers)

        def getresponse(self) -> Any:
            made.delay(*self.asked[1:3])  # without the lock, so that others can be faster
            answer = made.answer(*self.asked)
            status, headers, content = answer if isinstance(answer, tuple) else (200, {}, answer)
            if not isinstance(content, bytes):
                content = json.dumps(content, default=plain).encode()
            return SimpleNamespace(status=status, headers=headers, read=io.BytesIO(content).read)

        def close(self) -> None:
            pass

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return made.now.astimezone(tz)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AZURE_CONFIG_DIR", str(tmp_path / "no-settings"))
    monkeypatch.delenv("AZURE_CLOUD_NAME", raising=False)
    monkeypatch.setattr(collect.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(collect.subprocess, "run", made.program)
    monkeypatch.setattr(collect, "datetime", FixedDatetime)

    def wait(azure: Any, seconds: float) -> None:
        if azure.stopped.is_set():
            raise collect.Stop("Stopped.")
        made.sleep(seconds)

    clock = SimpleNamespace(monotonic=lambda: made.clock, time=made.time)
    monkeypatch.setattr(collect.Azure, "wait", wait)
    monkeypatch.setattr(collect, "time", clock)
    return made


# --- The format -------------------------------------------------------------------------------

DECIMAL = r"-?[0-9]{1,12}(\.[0-9]{1,10})?"
TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
TEXT = r"(?=.*\S).{1,64}"
LONG = r"(?=.*\S).{1,256}"
LOWER = r"(ID|[^A-Z]){1,64}"
# The only upper case is the ID that replaced a GUID.
ID = r"(?=.{1,400}$)s[0-9]{1,3}(/(ID|[^/A-Z])+){2}"
SQL_ID = r"(?=.{1,400}$)s[0-9]{1,3}(/(ID|[^/A-Z])+){3}"
USAGE = {"hours": int, "average": float, "p95": float, "maximum": float}
NUMBER = (int, float)
MONEY = {"amount": DECIMAL, "usd": (DECIMAL, None)}
RESOURCE = {"id": ID, "name": LONG, "region": r"[a-z0-9]{1,32}"}
MACHINE = {
    **RESOURCE,
    "size": TEXT,
    "vcpus": (int, None),
    "memory_gib": (*NUMBER, None),
    "architecture": ("x64|arm64", None),
    "gpus": int,
    "os": "windows|linux|unknown",
    "licence": (TEXT, None),
    "spot": bool,
}
PARTS = "servers|scale_sets|disks|databases|storage_accounts|sizes|usage|cost"

# docs/azure-inventory-format.md. A string is a regular expression. A tuple is "one of these".
FORMAT = {
    "format": "migrateiq-azure-inventory",
    "version": int,
    "collector_version": r"[0-9]+\.[0-9]+\.[0-9]+",
    "label": TEXT,
    "collected_at": TIME,
    "subscriptions": [
        {
            "key": r"s([1-9][0-9]?|100)",
            "name": TEXT,
            "unread": [PARTS],
            "cost": {
                "status": "available|no_data|denied|error",
                "month": (r"[0-9]{4}-[0-9]{2}", None),
                "currency": (r"[A-Z]{3}", None),
                "lines": [{"service": LONG, "region_name": LONG, **MONEY}],
                "charges": [{"charge": TEXT, "pricing": TEXT, **MONEY}],
                "resources": [
                    {
                        "list": ("servers|scale_sets|disks|databases|storage_accounts", None),
                        "id": (ID, SQL_ID, None),
                        "category": LONG,
                        **MONEY,
                    }
                ],
            },
        }
    ],
    "servers": [
        {
            **MACHINE,
            "state": "running|stopped|deallocated|other",
            "image": (r"(?=.{1,256}$)[^/]+/[^/]+/[^/]+", None),
            "sql_edition": (TEXT, None),
            "sql_licence": ("PAYG|AHUB|DR", None),
            "scale_set": bool,
            "created_at": (TIME, None),
            "cpu": (USAGE, None),
            "memory": (USAGE, None),
        }
    ],
    "scale_sets": [{**MACHINE, "count": int}],
    "disks": [
        {
            **RESOURCE,
            "type": "((Standard|Premium)(SSD)?|PremiumV2|UltraSSD)_LRS|(StandardSSD|Premium)_ZRS",
            "size_gib": int,
            "tier": (TEXT, None),
            "iops": (int, None),
            "throughput_mibps": (int, None),
            "state": LOWER,
            "attached_to": [ID],
            "created_at": (TIME, None),
        }
    ],
    "databases": [
        {
            **RESOURCE,
            "id": (ID, SQL_ID),
            "kind": "sql_database|sql_pool|sql_managed_instance|postgresql|mysql",
            "pool_id": (SQL_ID, None),
            "state": (LOWER, None),
            "engine_version": (TEXT, None),
            "sku": TEXT,
            "tier": TEXT,
            "capacity": (*NUMBER, None),
            "capacity_unit": ("vcores|dtus", None),
            "serverless": bool,
            "memory_gib": (*NUMBER, None),
            "storage_gib": (*NUMBER, None),
            "iops": (int, None),
            "high_availability": bool,
            "replicas": int,
            "nodes": int,
            "licence": ("LicenseIncluded|BasePrice", None),
            "created_at": (TIME, None),
        }
    ],
    "storage_accounts": [
        {
            **RESOURCE,
            "kind": TEXT,
            "sku": TEXT,
            "default_tier": (TEXT, None),
            "data_lake": bool,
            "blobs": ([{"tier": TEXT, "size_bytes": int}], None),
        }
    ],
}
LISTS = ("servers", "scale_sets", "disks", "databases", "storage_accounts")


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


def unique(items: Any) -> bool:
    items = list(items)
    return len(set(items)) == len(items)


def check_cost(data: dict[str, Any], about: dict[str, Any]) -> None:
    cost = about["cost"]
    assert ("cost" in about["unread"]) == (cost["status"] in ("denied", "error"))
    if cost["status"] != "available":
        assert not any(value for key, value in cost.items() if key != "status")
        return
    first = datetime.fromisoformat(data["collected_at"]).replace(day=1)
    assert cost["month"] == (first - timedelta(days=1)).strftime("%Y-%m")
    assert cost["currency"]
    entries = []
    sums = []
    for part, names in (
        ("lines", ("service", "region_name")),
        ("charges", ("charge", "pricing")),
        ("resources", ("list", "id", "category")),
    ):
        assert unique(tuple(one[name] for name in names) for one in cost[part])
        sums.append(sum(Decimal(one["amount"]) for one in cost[part]))
        entries += cost[part]
    for one in sums:
        assert abs(one - sums[0]) <= max(Decimal(1), abs(sums[0]) / 100)
    assert len({one["usd"] is None for one in entries}) == 1
    known = {
        (name, one["id"])
        for name in LISTS
        for one in data[name]
        if one["id"].startswith(about["key"] + "/")
    }
    assert {(one["list"], one["id"]) for one in cost["resources"]} <= {(None, None), *known}


def check_format(data: dict[str, Any]) -> None:
    for name, rule in FORMAT.items():
        assert fits(data.get(name), rule), f"{name} does not follow the format: {data.get(name)}"
    assert data.keys() == FORMAT.keys()
    assert data["version"] == 1
    keys = [one["key"] for one in data["subscriptions"]]
    assert 1 <= len(keys) <= 100
    assert unique(keys)
    for name in LISTS:
        assert unique(one["id"] for one in data[name])
        assert {one["id"].split("/")[0] for one in data[name]} <= set(keys)
    for about in data["subscriptions"]:
        assert unique(about["unread"])
        check_cost(data, about)
    for one in data["servers"] + data["scale_sets"]:
        assert (one["vcpus"] is None) == (one["memory_gib"] is None)
        assert one["vcpus"] is None or 1 <= one["vcpus"] <= 10_000
        assert one["memory_gib"] is None or 0 < one["memory_gib"] <= 100_000
        assert 0 <= one["gpus"] <= 100
        assert 0 <= one.get("count", 0) <= 10_000
    for one in data["servers"]:
        assert one["sql_edition"] or not one["sql_licence"]
        for usage in (one["cpu"], one["memory"]):
            if usage:
                assert 1 <= usage["hours"] <= 336
                assert 0 <= usage["average"] <= usage["maximum"] <= 100
                assert 0 <= usage["p95"] <= usage["maximum"]
    for one in data["disks"]:
        assert 1 <= one["size_gib"] <= 1_000_000
        assert len(one["attached_to"]) <= 16
        assert unique(one["attached_to"])
    for one in data["databases"]:
        on_a_server = one["kind"] in ("sql_database", "sql_pool")
        assert one["id"].count("/") == (3 if on_a_server else 2)
        assert (one["capacity"] is None) == (one["capacity_unit"] is None)
        assert one["capacity"] is None or 0 < one["capacity"] <= 1_000_000
        assert one["memory_gib"] is None or one["kind"] in ("postgresql", "mysql")
        if one["pool_id"]:
            assert one["kind"] == "sql_database"
            assert one["capacity"] is None
            assert one["pool_id"].split("/")[0] == one["id"].split("/")[0]
        assert 0 <= one["replicas"] <= 100
        assert one["nodes"] == 1 or (one["kind"] == "postgresql" and 1 < one["nodes"] <= 100)
        assert one["storage_gib"] is None or 0 <= one["storage_gib"] <= 1_000_000
    for one in data["storage_accounts"]:
        assert unique(blob["tier"] for blob in one["blobs"] or [])
        assert len(one["blobs"] or []) <= 20


def test_a_full_run_follows_the_format_field_by_field(world: World) -> None:
    assert world.run() == 0
    data = world.data
    assert data["label"] == "Contoso"
    assert data["collected_at"] == "2026-03-15T10:07:30Z"
    # In the order of their names, and the one that is not enabled is left out.
    assert [(one["key"], one["name"], one["unread"]) for one in data["subscriptions"]] == [
        ("s1", "Production", []),
        ("s2", "Test", []),
    ]
    assert world.about("Test")["cost"]["status"] == "no_data"
    assert stat.S_IMODE(world.output.stat().st_mode) == 0o600
    assert not world.cache.exists()

    assert world.one("servers", "web-ID") == {
        "id": "s1/shop/web-ID",
        "name": "web-ID",
        "region": "centralindia",
        "state": "running",
        "size": "Standard_D4s_v5",
        "vcpus": 4,
        "memory_gib": 16.0,
        "architecture": "x64",
        "gpus": 0,
        "os": "windows",
        "image": "MicrosoftSQLServer/sql2022/std",
        "licence": "Windows_Server",
        "sql_edition": "Standard",
        "sql_licence": "PAYG",
        "spot": False,
        "scale_set": False,
        "created_at": "2025-03-04T05:06:07Z",
        "cpu": {"hours": 6, "average": 14.7619, "p95": 20.0, "maximum": 100.0},
        "memory": {"hours": 1, "average": 50.0, "p95": 60.0, "maximum": 60.0},
    }

    def about(name: str, *fields: str) -> tuple[Any, ...]:
        found = world.one("servers", name)
        return tuple(found[field] for field in fields)

    assert about("old", "state", "spot", "licence", "cpu") == ("deallocated", True, None, None)
    assert about("flex_1", "state", "os", "image", "scale_set") == (
        "stopped", "unknown", None, True,
    )  # fmt: skip
    assert about("flex_1", "vcpus", "memory_gib", "architecture", "gpus") == (2, 64.0, "arm64", 1)
    assert about("strange", "state", "vcpus", "memory_gib", "created_at") == (
        "other", None, None, None,
    )  # fmt: skip
    assert [(one["name"], one["count"], one["vcpus"]) for one in data["scale_sets"]] == [
        ("uniform", 3, 4)
    ]


def test_disks_databases_and_storage(world: World) -> None:
    assert world.run() == 0
    assert world.one("disks", "web_os") == {
        "id": "s1/shop/web_os",
        "name": "web_os",
        "region": "centralindia",
        "type": "Premium_LRS",
        "size_gib": 1024,
        "tier": "P30",
        "iops": 5000,
        "throughput_mibps": 200,
        "state": "attached",
        "attached_to": ["s1/shop/web-ID"],
        "created_at": "2025-03-04T05:06:07Z",
    }
    # The server that is gone is named, the one of another subscription is not.
    assert world.one("disks", "shared")["attached_to"] == ["s1/shop/gone", "s1/shop/web-ID"]
    # Azure names a server of the uniform scale set, which is not in the file.
    assert world.one("disks", "set_disk")["attached_to"] == ["s1/shop/uniform"]

    def about(name: str, *fields: str) -> tuple[Any, ...]:
        found = world.one("databases", name)
        return tuple(found[field] for field in fields)

    assert world.one("databases", "orders") == {
        "id": "s1/shop/sql1/orders",
        "name": "orders",
        "region": "centralindia",
        "kind": "sql_database",
        "pool_id": None,
        "state": "online",
        "engine_version": None,
        "sku": "GP_S_Gen5",
        "tier": "GeneralPurpose",
        "capacity": 2.0,
        "capacity_unit": "vcores",
        "serverless": True,
        "memory_gib": None,
        "storage_gib": 32.0,
        "iops": None,
        "high_availability": True,
        "replicas": 0,
        "nodes": 1,
        "licence": "LicenseIncluded",
        "created_at": "2025-01-02T03:04:05Z",
    }
    assert about("small", "capacity", "capacity_unit", "storage_gib") == (10.0, "dtus", 250.0)
    assert about("pooled", "capacity", "pool_id") == (None, "s1/shop/sql1/pool1")
    assert about("pool1", "kind", "capacity", "id") == ("sql_pool", 50.0, "s1/shop/sql1/pool1")
    assert about("big", "high_availability", "replicas", "licence") == (True, 3, "BasePrice")
    assert about("big", "storage_gib") == (None,)
    assert about("mi", "created_at") == ("2025-01-02T03:04:05Z",)
    assert about("mi", "kind", "capacity", "storage_gib", "iops", "memory_gib") == (
        "sql_managed_instance", 8.0, 256.0, 3000, None,
    )  # fmt: skip
    assert about("pg", "capacity", "memory_gib", "high_availability") == (4.0, 16.0, True)
    # Its replica is an entry of its own.
    assert about("pg", "replicas", "nodes") == (0, 1)
    assert about("pg-copy", "capacity", "capacity_unit", "high_availability", "replicas") == (
        None, None, False, 0,
    )  # fmt: skip
    assert about("my", "engine_version", "state", "iops", "replicas") == (
        "8.0.21", "stopped", 360, 0,
    )  # fmt: skip
    assert "master" not in [one["name"] for one in world.data["databases"]]

    assert world.one("storage_accounts", "logs") == {
        "id": "s1/shop/logs",
        "name": "logs",
        "region": "centralindia",
        "kind": "StorageV2",
        "sku": "Standard_LRS",
        "default_tier": "Hot",
        "data_lake": True,
        "blobs": [{"tier": "Archive", "size_bytes": 1}, {"tier": "Hot", "size_bytes": 2048}],
    }
    assert world.one("storage_accounts", "files")["blobs"] == []
    assert world.one("storage_accounts", "new")["blobs"] is None


def test_an_empty_subscription(world: World) -> None:
    world.estates[TEST] = []
    assert world.run("--subscription", "Test") == 0
    data = world.data
    assert [data[name] for name in LISTS] == [[], [], [], [], []]
    assert world.about("Test")["unread"] == []
    assert world.sent("skus") == world.sent("metrics") == []


def test_the_checker_itself_refuses_wrong_files(world: World) -> None:
    assert world.run() == 0
    wrong: list[Callable[[dict[str, Any]], Any]] = [
        lambda data: data.update(extra=1),
        lambda data: data["servers"][0].pop("os"),
        lambda data: data["servers"][0].update(vcpus=None, memory_gib=1),
        lambda data: data["servers"].append(data["servers"][0]),
        lambda data: data["disks"][0].update(size_gib=1.5),
        lambda data: data["disks"][0].update(id="s9/a/b"),
        lambda data: data["databases"][0].update(capacity_unit=None, capacity=1),
        lambda data: data["subscriptions"][0]["unread"].append("cost"),
        lambda data: data["subscriptions"][0]["cost"]["lines"][0].update(usd=None),
        lambda data: data["subscriptions"][0]["cost"]["lines"].pop(),
        lambda data: data["subscriptions"][0]["cost"]["resources"][-1].update(list="scale_sets"),
    ]
    for edit in wrong:
        data = world.data
        edit(data)
        with pytest.raises(AssertionError):
            check_format(data)


# --- IDs --------------------------------------------------------------------------------------


def test_disks_whose_names_differ_only_by_a_guid(world: World) -> None:
    """Kubernetes names its disks like this. Each keeps its own server and its own costs."""
    first, second = (azure_id(DISK, f"pvc-{guid}") for guid in (OTHER_GUID, PROD))
    storage = {"MeterCategory": "Storage", "ServiceName": "Storage"}
    world.costs[PROD] = [cost(second.upper(), "20", **storage), cost(first, "10", **storage)]
    assert world.run() == 0
    disks = {one["id"]: one["attached_to"] for one in world.data["disks"] if "pvc" in one["id"]}
    # In the order of Azure's names, not in the order of Azure's answer.
    assert disks == {
        "s1/shop/pvc-ID": ["s1/shop/web-ID"],
        "s1/shop/pvc-ID-2": ["s1/shop/old"],
    }
    found = {one["id"]: one["amount"] for one in world.about()["cost"]["resources"]}
    assert found == {"s1/shop/pvc-ID": "10", "s1/shop/pvc-ID-2": "20"}


def test_a_number_that_was_added_is_not_the_id_of_another(world: World) -> None:
    names = [f"a-{OTHER_GUID}", f"a-{OTHER_GUID}-2", f"a-{PROD}", f"a-{TEST}", f"a-{TEST}-2"]
    ids = collect.Ids("s1", PROD)
    ids.add("disks", [azure_id(DISK, one) for one in reversed(names)])
    found = [ids.get("disks", azure_id(DISK, one).upper()) for one in names]
    assert found == [f"s1/shop/a-ID{end}" for end in ("", "-2", "-3", "-4", "-2-2")]


def test_a_missing_server_does_not_take_the_id_of_a_listed_one(world: World) -> None:
    gone = azure_id(VM, f"node-{OTHER_GUID}")
    world.estates[PROD] = [
        vm(f"node-{PROD}"),
        disk("a", gone),
        disk("b", azure_id(VM, f"node-{PROD}")),
    ]
    assert world.run("--subscription", "Production") == 0
    assert [one["id"] for one in world.data["servers"]] == ["s1/shop/node-ID"]
    assert world.one("disks", "a")["attached_to"] == ["s1/shop/node-ID-2"]
    assert world.one("disks", "b")["attached_to"] == ["s1/shop/node-ID"]


def test_a_database_and_a_pool_with_the_same_name(world: World) -> None:
    sku = {"name": "Standard", "tier": "Standard", "capacity": 10}
    pool = azure_id(SQL_POOL, "SQL1/X")
    world.estates[PROD] = [
        database(SQL_POOL, "sql1/x", sku),
        database(SQL_DB, "sql1/x", sku, elasticPoolId=pool),
    ]
    world.costs[PROD] = [cost(pool, "20"), cost(azure_id(SQL_DB, "sql1/x"), "10")]
    assert world.run("--subscription", "Production") == 0
    found = [(one["kind"], one["id"], one["pool_id"]) for one in world.data["databases"]]
    assert found == [
        ("sql_database", "s1/shop/sql1/x", "s1/shop/sql1/x-2"),
        ("sql_pool", "s1/shop/sql1/x-2", None),
    ]
    costs = {one["id"]: one["amount"] for one in world.about()["cost"]["resources"]}
    assert costs == {"s1/shop/sql1/x": "10", "s1/shop/sql1/x-2": "20"}


def test_a_postgresql_and_a_mysql_server_with_the_same_name(world: World) -> None:
    sku = {"name": "Standard_D4s_v5", "tier": "GeneralPurpose"}
    world.estates[PROD] = [database(POSTGRESQL, "db", sku), database(MYSQL, "db", sku)]
    world.costs[PROD] = [cost(azure_id(POSTGRESQL, "db"), "20"), cost(azure_id(MYSQL, "db"), "10")]
    assert world.run("--subscription", "Production") == 0
    found = [(one["kind"], one["id"]) for one in world.data["databases"]]
    assert found == [("mysql", "s1/shop/db"), ("postgresql", "s1/shop/db-2")]
    costs = {one["id"]: one["amount"] for one in world.about()["cost"]["resources"]}
    assert costs == {"s1/shop/db": "10", "s1/shop/db-2": "20"}


def test_long_names(world: World) -> None:
    group, server, name = "g" * 90, "s" * 63, "d" * 128
    ids = collect.Ids("s100", PROD)
    ids.add("databases", [azure_id(SQL_DB, f"{server}/{name}", group)])
    assert ids.get("databases", azure_id(SQL_DB, f"{server}/{name}", group)).endswith(name)
    # Longer than Azure allows: no ID, so it is left out, never cut.
    ids.add("databases", [azure_id(SQL_DB, f"{server}/{name * 3}", group)])
    with pytest.raises(ValueError, match="missing"):
        ids.get("databases", azure_id(SQL_DB, f"{server}/{name * 3}", group))


def test_many_equal_names_do_not_take_long() -> None:
    ids = collect.Ids("s1", PROD)
    names = [azure_id(DISK, f"pvc-{number:08x}{OTHER_GUID[8:]}") for number in range(20_000)]
    ids.add("disks", names)
    assert unique(ids.get("disks", one) for one in names)
    assert ids.get("disks", names[-1]) == "s1/shop/pvc-ID-20000"


# --- Security ---------------------------------------------------------------------------------

TEXT_OF_SCRIPT = SCRIPT.read_text(encoding="utf-8")
# Must run on the oldest Python of Cloud Shell.
TREE = ast.parse(TEXT_OF_SCRIPT, feature_version=(3, 9))
CALL_NAMES = (
    "LIST_SUBSCRIPTIONS",
    "QUERY_RESOURCES",
    "LIST_SIZES",
    "READ_SERVER_METRICS",
    "READ_BLOB_METRICS",
    "QUERY_COSTS",
)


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


def test_the_list_holds_only_reads() -> None:
    assert {getattr(collect, name) for name in CALL_NAMES} == set(collect.ALLOWED_CALLS)
    assert {method for method, _ in collect.ALLOWED_CALLS} == {"GET", "POST"}
    assert {path for method, path in collect.ALLOWED_CALLS if method == "POST"} == {
        "/providers/Microsoft.ResourceGraph/resources",
        "/subscriptions/{subscription}/providers/Microsoft.CostManagement/query",
    }


def test_every_request_in_the_script_is_on_the_list_and_the_other_way_round() -> None:
    found = set()
    for node in ast.walk(TREE):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("call", "pages")
            and ast.unparse(node.func.value) != "self"
        ):
            assert isinstance(node.args[0], ast.Name), ast.unparse(node)
            found.add(node.args[0].id)
    assert found == set(CALL_NAMES)


def test_a_full_run_sends_only_requests_on_the_list(world: World) -> None:
    assert world.run() == 0
    used = set()
    for one in world.requests:
        (call,) = [
            call
            for call in collect.ALLOWED_CALLS
            if call[0] == one.method and collect.path_pattern(call[1]).fullmatch(one.path)
        ]
        assert one.query["api-version"] == collect.ALLOWED_CALLS[call]
        used.add(call)
    assert used == set(collect.ALLOWED_CALLS)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/subscriptions"),
        ("POST", "/subscriptions"),
        ("GET", "/subscriptions/{subscription}/resources"),
        ("POST", "/subscriptions/{subscription}/providers/Microsoft.Storage/listKeys"),
    ],
)
def test_a_request_that_is_not_on_the_list_is_refused(world: World, method: str, path: str) -> None:
    azure = collect.Azure()
    with pytest.raises(collect.Stop):
        azure.call((method, path), {"subscription": PROD})
    with pytest.raises(collect.Stop):
        azure._send((method, path), path, None)
    with pytest.raises(collect.Stop):
        azure._send(collect.LIST_SUBSCRIPTIONS, path + "/x", None)
    assert world.requests == []
    assert world.programs == []


@pytest.mark.parametrize(
    "places",
    [
        {"subscription": "not-a-guid", "group": "a", "name": "b"},
        {"subscription": PROD, "group": "..", "name": "b"},
        {"subscription": PROD, "group": "a", "name": "."},
        {"subscription": PROD, "group": "", "name": "b"},
    ],
)
def test_a_strange_place_in_a_path_is_refused(world: World, places: dict[str, str]) -> None:
    with pytest.raises(collect.Stop):
        collect.Azure().call(collect.READ_SERVER_METRICS, places)
    assert world.requests == []


def test_a_name_cannot_change_the_path(world: World) -> None:
    world.rules.append(lambda seen: {})
    places = {"subscription": PROD, "group": "a/../b?x=1#y", "name": "ü \r\nHost: evil"}
    collect.Azure().call(collect.READ_SERVER_METRICS, places)
    (seen,) = world.requests
    assert seen.path.endswith("/metrics")
    assert set(seen.query) == {"api-version"}


def test_there_is_no_other_way_out() -> None:
    imports = set()
    for node in ast.walk(TREE):
        if isinstance(node, ast.Import):
            imports |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module)
    assert imports == {
        "__future__", "argparse", "base64", "configparser", "contextlib", "datetime",
        "decimal", "hashlib", "http.client", "json", "os", "re", "shutil", "ssl", "stat",
        "subprocess", "sys", "tempfile", "threading", "time", "unicodedata", "urllib.parse",
    }  # fmt: skip

    for name in ("subprocess", "http", "ssl", "HTTPSConnection", "_exchange", "_token"):
        assert uses(name), name
        assert all(node in inside("Azure") for node in uses(name)), f"{name} is used outside Azure"
    (start,) = [
        node
        for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("subprocess.")
    ]
    assert ast.unparse(start.func) == "subprocess.run"
    assert ast.unparse(start.args[0]) == "TOKEN_COMMAND"
    assert "shell" not in [one.arg for one in start.keywords]
    assert collect.TOKEN_COMMAND == [
        "az", "account", "get-access-token", "--resource", "https://management.azure.com/",
        "--output", "json",
    ]  # fmt: skip

    for name in (
        "Popen", "check_output", "HTTPConnection", "urlopen", "socket", "eval", "exec",
        "__import__", "import_module", "system", "popen", "spawn", "execv", "fork", "getenv",
        "globals", "vars", "getattr", "__dict__", "set_debuglevel", "traceback", "print_exc",
        "_create_unverified_context", "verify_mode", "check_hostname", "write_text", "write_bytes",
    ):  # fmt: skip
        assert uses(name) == [], f"{name} is used"
    # re.compile is fine, the builtin is not.
    assert all(ast.unparse(node) == "re.compile" for node in uses("compile"))
    # The settings of the Azure CLI, for the name of the cloud.
    assert all(node in inside("check_cloud") for node in uses("environ"))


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
        "cache.open(subscription)",
        "open(os.path.join(self._folder, name), encoding='utf-8')",
    ]


def test_no_other_host_is_named() -> None:
    assert set(re.findall(r"https?://([^/\"'\s]+)", TEXT_OF_SCRIPT)) == {"management.azure.com"}
    assert f"https://{collect.HOST}" == HOST


QUERIES = [
    value
    for value in vars(collect).values()
    if isinstance(value, str) and value.startswith("Resources |")
]


def test_queries_ask_for_single_fields_and_nothing_private() -> None:
    assert len(QUERIES) == 10
    for one in QUERIES:
        assert one.count("| project ") == 1
        assert not re.search(r"= properties(,| )", one)
        for private in (
            "tags", "osprofile", "userdata", "customdata", "extensions", "network", "administrator",
            "password", "key", "endpoint", "identity", "plan", "domain", "tenant", "secret",
        ):  # fmt: skip
            assert private not in one.lower()


def test_nothing_private_reaches_the_file_the_cache_or_the_screen(
    world: World, monkeypatch, capsys
) -> None:
    original = collect.write_private
    written: dict[str, str] = {}

    def write(path: str, data: bytes) -> None:
        original(path, data)
        written[path] = Path(path).name + data.decode()

    monkeypatch.setattr(collect, "write_private", write)
    assert world.run() == 0
    file = written.pop(str(world.output))
    assert len(written) == 4  # two subscriptions, the sizes and the time of the start
    shown = capsys.readouterr()
    assert "SECRET" in str(ESTATE)  # it was there to be read
    for text in (file, shown.out, shown.err, *written.values()):
        for secret in ("SECRET", TOKEN, "fake.", ACCOUNT, TENANT, IP, "alice", "password"):
            assert secret.lower() not in text.lower(), secret
    # Only the private cache, which is never uploaded, has Azure's IDs.
    for text in (file, shown.out, shown.err):
        assert not re.search(collect.GUID_PATTERN, text)


# --- The next page ----------------------------------------------------------------------------

PATH = f"/subscriptions/{PROD}/providers/Microsoft.CostManagement/query"


def test_a_link_to_the_same_place_is_followed() -> None:
    link = f"{HOST}{PATH.replace('query', 'Query')}?api-version=1&$skiptoken=AQ%3D%3D"
    assert collect.next_target(link, PATH) == link.removeprefix(HOST)
    with_port = link.replace("azure.com/", "azure.com:443/")
    assert collect.next_target(with_port, PATH) == link.removeprefix(HOST)


BAD_LINKS = [
    f"http://management.azure.com{PATH}?a=1",
    f"https://evil.example{PATH}?a=1",
    f"https://management.azure.com@evil.example{PATH}?a=1",
    f"https://user@management.azure.com{PATH}?a=1",
    f"https://management.azure.com.evil.example{PATH}?a=1",
    f"https://management.azure.com:8443{PATH}?a=1",
    f"https://management.azure.com:0443{PATH}?a=1",
    f"https://management.azure.com:443@evil.example{PATH}?a=1",
    f"https://evil.example\\@management.azure.com{PATH}?a=1",
    f"https://management.azure.com\t{PATH}?a=1",
    f"{HOST}/subscriptions/{TEST}/providers/Microsoft.CostManagement/query?a=1",
    f"{HOST}{PATH}/../../../x?a=1",
    f"{HOST}/subscriptions?a=1",
    f"//management.azure.com{PATH}",
    PATH,
    "https://[",
    7,
    {"href": "x"},
]


@pytest.mark.parametrize("link", BAD_LINKS)
def test_a_link_to_another_place_is_refused(link: Any) -> None:
    with pytest.raises((collect.Problem, ValueError)):
        collect.next_target(link, PATH)


@pytest.mark.parametrize("link", BAD_LINKS[:3])
def test_with_a_bad_link_the_part_is_unread(world: World, capsys, link: str) -> None:
    change_costs(world, lambda _, found: found.update(nextLink=link))
    assert world.run() == 0
    assert world.about()["unread"] == ["cost"]
    assert world.about()["cost"]["status"] == "error"
    assert "evil" not in capsys.readouterr().out
    assert len(world.sent("query", subscription=PROD)) == 1


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(world: World, status: int) -> None:
    headers = {"Location": "https://evil.example/x"}
    world.rules.append(lambda seen: (status, headers, b"") if seen.kind == "skus" else None)
    assert world.run() == 0
    assert world.about()["unread"] == ["sizes"]
    assert world.one("servers", "web-ID")["vcpus"] is None
    assert len(world.sent("skus")) == 2  # one for each subscription


# --- Lists ------------------------------------------------------------------------------------


def test_pages_of_all_lists_are_joined(world: World) -> None:
    assert world.run() == 0
    expected = world.data
    world.page = 2

    def links(seen: Any) -> Answer:
        """Two pages of subscriptions, sizes and costs."""
        link = f"{HOST}{seen.path}?api-version=x&$skiptoken=2"
        first = "$skiptoken" not in seen.query
        if seen.kind == "subscriptions":
            some = world.subscriptions[:1] if first else world.subscriptions[1:]
            return {"value": some, "nextLink": link if first else None}
        if seen.kind == "skus":
            return {"value": SIZES[:2], "nextLink": link} if first else {"value": SIZES[2:]}
        if seen.kind == "query":
            answer = world._query(seen)
            found = answer["properties"]
            found["rows"] = found["rows"][:2] if first else found["rows"][2:]
            found["nextLink"] = link if first and found["rows"] else ""
            return answer
        return None

    # The links have another api-version, as Azure may choose.
    world.rules.append(links)
    world.requests.clear()
    assert world.run() == 0
    assert world.data == expected
    # The next page of a cost query is asked for with the same question.
    first, second = world.sent("query", subscription=PROD)[:2]
    assert first.body == second.body
    disks = world.sent("resources", subscription=PROD, type="microsoft.compute/disks")
    assert [one.body["options"].get("$skipToken") for one in disks] == [None, "2", "4"]


@pytest.mark.parametrize(
    "change",
    [
        {"resultTruncated": "true"},
        {"resultTruncated": True},
        {"totalRecords": 99},
        {"totalRecords": None},
        {"data": None},
        {"data": [{"name": "no id"}]},
        {"data": ["text"]},
    ],
)
def test_an_incomplete_list_is_unread(world: World, change: dict[str, Any]) -> None:
    def cut(seen: Any) -> Answer:
        if seen.kind == "resources" and seen.type == VM.lower():
            return {**world._resources(seen), **change}
        return None

    world.rules.append(cut)
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["servers"]
    assert world.data["servers"] == []
    # What the disks are attached to is known all the same.
    assert world.one("disks", "web_os")["attached_to"] == ["s1/shop/web-ID"]


def test_a_list_without_an_end_is_unread(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_PAGES", 3)

    def endless(seen: Any) -> Answer:
        if seen.kind == "resources" and seen.type == DISK.lower():
            return {**world._resources(seen), "$skipToken": "0"}
        if seen.kind == "skus":
            count = int(seen.query.get("$skiptoken", "0")) + 1
            return {"value": SIZES, "nextLink": f"{HOST}{seen.path}?$skiptoken={count}"}
        return None

    world.rules.append(endless)
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["disks", "sizes"]
    assert len(world.sent("skus")) == 3


def test_a_link_to_itself_ends_the_list(world: World) -> None:
    link = f"{HOST}/subscriptions?$skiptoken=1"
    world.rules.append(
        lambda seen: {"value": [], "nextLink": link} if seen.kind == "subscriptions" else None
    )
    assert world.run() == 1
    assert len(world.requests) == 2


# --- When Azure is busy -----------------------------------------------------------------------


def busy(kind: str, times: int, *answer: Any) -> Rule:
    left = [times]

    def rule(seen: Any) -> Answer:
        if seen.kind == kind and left[0]:
            left[0] -= 1
            return answer
        return None

    return rule


@pytest.mark.parametrize(
    ("status", "headers", "wait"),
    [
        (429, {"Retry-After": "17"}, 17),
        (429, {"x-ms-ratelimit-microsoft.costmanagement-qpu-retry-after": "40"}, 40),
        (429, {"Retry-After": "3", "x-ms-a-retry-after": "40", "x-ms-b-retry-after": "9"}, 40),
        (429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 2),
        *((status, {}, 2) for status in (408, 500, 502, 503, 504, 529)),
    ],
)
def test_it_waits_as_long_as_azure_asks(
    world: World, status: int, headers: dict[str, str], wait: int
) -> None:
    world.rules.append(busy("query", 1, status, headers, b""))
    assert world.run("--subscription", "Production") == 0
    assert world.about()["cost"]["status"] == "available"
    first, second = world.sent("query")[:2]
    assert second.at - first.at == pytest.approx(wait)


def test_it_does_not_wait_for_ever(world: World) -> None:
    world.rules.append(busy("skus", -1, 429, {"Retry-After": "3000"}, b""))
    before = world.clock
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["sizes"]
    assert len(world.sent("skus")) == 1
    assert world.clock - before < 60


def test_when_the_cost_requests_are_used_up_it_continues_later(world: World, capsys) -> None:
    header = {"x-ms-ratelimit-microsoft.costmanagement-qpu-retry-after": "3000"}
    left = [1]

    def used_up(seen: Any) -> Answer:
        if seen.kind == "query" and seen.subscription == TEST and left[0]:
            left[0] -= 1
            return 429, header, b""
        return None

    world.rules.append(used_up)
    before = world.clock
    with one_at_a_time():
        assert world.run() == 5  # CostsUsedUp
    assert world.clock - before < 60
    assert "again in an hour" in capsys.readouterr().out
    assert not world.output.exists()

    world.requests.clear()
    assert world.run() == 0
    assert world.sent("query", subscription=PROD) == []
    assert [one["unread"] for one in world.data["subscriptions"]] == [[], []]


def test_costs_with_another_error_do_not_end_the_run(world: World) -> None:
    world.rules.append(busy("query", -1, 503, {"Retry-After": "3000"}, b""))
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["cost"]
    assert world.about()["cost"]["status"] == "error"


def test_a_service_that_stays_busy_is_given_up(world: World) -> None:
    world.rules.append(busy("query", -1, *refusal(503, "ServerBusy")))
    assert world.run("--subscription", "Production") == 0
    times = [one.at for one in world.sent("query")]
    waits = [later - times[place] for place, later in enumerate(times[1:])]
    assert waits == pytest.approx([2, 4, 8, 16, 32])
    assert world.about()["unread"] == ["cost"]
    assert len(world.sent("query")) == collect.MAX_TRIES


@pytest.mark.parametrize("error", [ConnectionResetError(SECRET_TEXT), TimeoutError(SECRET_TEXT)])
def test_network_errors_are_tried_again(world: World, capsys, error: Exception) -> None:
    left = [2]

    def broken(seen: Any) -> Answer:
        if seen.kind == "skus" and left[0]:
            left[0] -= 1
            raise error
        return None

    world.rules.append(broken)
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == []
    left[0] = 99
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["sizes"]
    shown = capsys.readouterr().out
    assert "Could not read sizes (no connection)" in shown
    assert "alice" not in shown


def test_an_answer_that_was_cut_off_is_tried_again(world: World) -> None:
    world.rules.append(busy("skus", 1, 200, {}, b'{"value": ['))
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == []


@pytest.mark.parametrize("content", [b"[]", b'"x"', b"NaN", b'{"value": NaN}', b"[" * 200_000])
def test_an_answer_that_is_no_object_is_not_used(world: World, content: bytes) -> None:
    world.rules.append(busy("skus", -1, 200, {}, content))
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["sizes"]


def test_an_answer_that_is_too_large_is_not_used(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "MAX_ANSWER_BYTES", 50_000)
    world.rules.append(busy("skus", -1, 200, {}, {"value": ["x" * 60_000]}))
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["sizes"]
    assert len(world.sent("skus")) == 1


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
    collect.Azure()._exchange("GET", "/x", None, "token")
    [(host, context)] = made
    assert host == "management.azure.com"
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
    assert collect.Azure()._exchange("GET", "/x", None, {})[2] == b"x" * 200_000
    assert set(asked) == {64 * 1024}


def most_in(requests: list[SimpleNamespace], seconds: float) -> int:
    times = sorted(one.at for one in requests)
    return max(sum(start <= at < start + seconds for at in times) for start in times)


def test_it_stays_under_the_limits_of_azure(world: World) -> None:
    ids = [f"5b000000-0000-4000-8000-{number:012}" for number in range(40)]
    world.subscriptions = [
        {"subscriptionId": one, "displayName": f"sub {one[-2:]}", "state": "Enabled"} for one in ids
    ]
    world.estates = {one: [vm(f"v{n}", subscription=one) for n in range(5)] for one in ids}
    world.costs = {one: [cost("", "1")] for one in ids}
    assert world.run() == 0
    assert len(world.data["servers"]) == 200
    assert most_in(world.sent("resources"), 5) <= 15
    assert len(world.sent("query")) == 120
    assert most_in(world.sent("query"), 10) <= 12
    assert most_in(world.sent("query"), 60) <= 60


def test_the_pace_holds_with_many_threads(world: World) -> None:
    """The moments that are given out, because the fake clock moves for all threads at once."""
    pace = collect.Pace(collect.OTHER_PACE)
    moments = [pace.reserve() for _ in range(100)]
    for place, moment in enumerate(moments[20:]):
        assert moment - moments[place] >= 1
    # The pace is used, not wasted.
    assert moments[-1] <= 5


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


def test_two_threads_never_get_the_same_place(world: World) -> None:
    class Limits:
        def __iter__(self) -> Any:
            yield 1, 1
            # Time for the other threads, which would show if there were no lock.
            threading.Event().wait(0.002)
            yield 1000, 1

    assert sorted(in_threads(16, collect.Pace(Limits()).reserve)) == list(range(16))


def test_the_pace_of_the_costs() -> None:
    """Under Microsoft's limits: 12 in 10 seconds, 60 a minute, 600 an hour."""
    assert collect.COST_PACE == ((1, 1), (10, 10), (50, 60), (500, 3600))
    assert collect.RESOURCE_PACE == ((1, 0.4), (12, 5))
    assert collect.OTHER_PACE == ((1, 0.05), (20, 1))


@pytest.mark.parametrize(
    ("limits", "microsoft"),
    [("RESOURCE_PACE", {5: 15}), ("COST_PACE", {10: 12, 60: 60})],
)
def test_requests_that_arrive_late_stay_under_the_limits(
    world: World, limits: str, microsoft: dict[int, int]
) -> None:
    """Azure counts when a request arrives, which can be a second after it was sent."""
    chance = random.Random(4)  # noqa: S311 - not for a secret
    pace = collect.Pace(getattr(collect, limits))
    late = []
    for _ in range(300):
        world.clock += pace.reserve()
        late.append(SimpleNamespace(at=world.clock + chance.uniform(0, 1.1)))
    for seconds, most in microsoft.items():
        assert most_in(late, seconds) <= most


def test_sixteen_servers_are_read_at_a_time(world: World) -> None:
    together = threading.Barrier(16, timeout=10)
    saved = collect.Saved(None, "", {})
    ids = [str(place) for place in range(16)]
    collect.for_each(collect.Azure(), saved, "servers", ids, lambda *_: together.wait(), NOW)
    assert saved.steps.keys() == set(ids)
    assert collect.THREADS == 16


def test_ctrl_c_does_not_wait_for_a_busy_azure(world: World, monkeypatch) -> None:
    """With the real way of waiting: 300 seconds that end at once."""
    monkeypatch.undo()
    azure = collect.Azure()
    waiting = threading.Event()
    ended = threading.Event()

    def read(*_: Any) -> None:
        waiting.set()
        try:
            azure.wait(300)
        finally:
            ended.set()

    def interrupted(*_: Any) -> None:
        assert waiting.wait(10)
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "join", interrupted)
    saved = collect.Saved(None, "", {})
    with pytest.raises(KeyboardInterrupt):
        collect.for_each(azure, saved, "servers", ["a", "b"], read, NOW)
    monkeypatch.undo()
    assert ended.wait(2)
    # A thread that waits for an answer of Azure cannot keep the program running.
    (threads,) = [
        n for n in inside("for_each") if isinstance(n, ast.Assign) and "Thread(" in ast.unparse(n)
    ]
    assert "daemon=True" in ast.unparse(threads)


def test_the_hourly_limit_ends_the_run(world: World) -> None:
    pace = collect.Pace(((2, 3600),))
    assert [pace.reserve(), pace.reserve()] == [0, 0]
    with pytest.raises(collect.Stop, match="again in an hour"):
        pace.reserve()
    world.clock += 3500
    assert pace.reserve() == pytest.approx(100)


# --- The sign-in ------------------------------------------------------------------------------


def test_one_token_is_enough_for_a_short_run(world: World) -> None:
    assert world.run() == 0
    assert world.programs == [collect.TOKEN_COMMAND]


def test_a_token_is_replaced_before_it_ends(world: World) -> None:
    azure = collect.Azure()
    azure.call(collect.LIST_SUBSCRIPTIONS)
    world.clock += world.token_life - 400
    azure.call(collect.LIST_SUBSCRIPTIONS)
    world.clock += 200
    azure.call(collect.LIST_SUBSCRIPTIONS)
    assert [one.token[-1] for one in world.requests] == ["0", "0", "1"]


def test_a_refused_token_is_replaced_once(world: World) -> None:
    world.rules.append(lambda seen: refusal(401, "ExpiredToken") if seen.token[-1] == "0" else None)
    assert world.run() == 0
    assert [one["unread"] for one in world.data["subscriptions"]] == [[], []]
    assert len(world.programs) == 2


def test_many_threads_sign_in_once(world: World, monkeypatch) -> None:
    azure = collect.Azure()
    original = world.program

    def slow(command: list[str], **options: Any) -> Any:
        threading.Event().wait(0.02)
        return original(command, **options)

    monkeypatch.setattr(collect.subprocess, "run", slow)
    (token,) = set(in_threads(16, azure._current_token))
    assert len(world.programs) == 1
    # All of them got a 401 for this token. The first replaces it, for all.
    (new,) = set(in_threads(16, lambda: azure._current_token(token)))
    assert new != token
    assert len(world.programs) == 2


def test_a_part_that_always_refuses_the_token_is_unread(world: World) -> None:
    world.rules.append(lambda seen: refusal(401, "Nope") if seen.kind == "skus" else None)
    assert world.run("--subscription", "Production") == 0
    assert world.about()["unread"] == ["sizes"]
    assert len(world.sent("skus")) == 2


@pytest.mark.parametrize(
    ("result", "text"),
    [
        (FileNotFoundError(SECRET_TEXT), "The Azure CLI was not found"),
        (subprocess.TimeoutExpired("az", 1, output=SECRET_TEXT.encode()), "did not answer"),
        ((1, b"", SECRET_TEXT.encode()), "az login"),
        ((0, b"not json " + SECRET_TEXT.encode(), b""), "az login"),
        ((0, b"{}", b""), "az login"),
        ((0, b'{"accessToken": "a\\r\\nHost: b", "tenant": "SECRET"}', b""), "az login"),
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
    for secret in ("SECRET", "alice", "Traceback", PROD):
        assert secret not in shown.out + shown.err
    assert world.requests == []
    assert list(world.folder.iterdir()) == []


def test_other_clouds_are_refused(world: World, monkeypatch, capsys) -> None:
    settings = world.folder / "no-settings"
    settings.mkdir()
    (settings / "config").write_text("[cloud]\nname = AzureUSGovernment\n")
    assert world.run() == 1
    monkeypatch.setenv("AZURE_CLOUD_NAME", "AzureChinaCloud")
    (settings / "config").write_text("[cloud]\nname = AzureCloud\n")
    assert world.run() == 1
    assert capsys.readouterr().out.count("are not supported") == 2
    assert world.programs == []
    monkeypatch.delenv("AZURE_CLOUD_NAME")
    assert world.run() == 0
    (settings / "config").write_text("no section, broken")
    assert world.run() == 0


# --- Before it starts -------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["", "n", "maybe", None])
def test_without_a_yes_only_the_names_are_read(
    world: World, monkeypatch, capsys, answer: str | None
) -> None:
    shown: list[str] = []

    def reply(_prompt: str) -> str:
        shown.append(capsys.readouterr().out)
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", reply)
    assert collect.main(["--label", "Contoso"]) == 1
    assert [one.kind for one in world.requests] == ["subscriptions"]
    assert list(world.folder.iterdir()) == []
    assert "  Production\n  Test\n" in shown[0]
    assert "not enabled: Closed (Disabled)" in shown[0]
    assert "They can still have costs" in shown[0]
    assert "after 20 minutes" in shown[0]
    assert "other tenants" in shown[0]
    assert "0.01 USD for 1,000" in shown[0]


def test_yes_starts_the_run(world: World, monkeypatch, capsys) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert collect.main(["--label", "Contoso"]) == 0
    shown = capsys.readouterr().out
    assert "Download the file now" in shown
    assert "Servers:          5, 2 running" in shown
    assert f"Written: {world.output}\n" in shown


@pytest.mark.parametrize("label", ["", "  ", "x" * 65, "a\nb", "a\u200bb", PROD])
def test_bad_labels_are_refused(world: World, label: str) -> None:
    with pytest.raises(SystemExit):
        world.run("--label", label)
    assert world.requests == []


def test_subscriptions_can_be_chosen(world: World) -> None:
    assert world.run("--subscription", "test") == 0
    assert [one["name"] for one in world.data["subscriptions"]] == ["Test"]
    assert {one.subscription for one in world.requests} == {None, TEST}
    assert world.run("--subscription", PROD.upper(), "--subscription", "Test") == 0
    assert [one["name"] for one in world.data["subscriptions"]] == ["Production", "Test"]


def test_a_subscription_that_cannot_be_chosen_ends_the_run(world: World, capsys) -> None:
    assert world.run("--subscription", "Prod") == 1
    assert 'cannot see a subscription "Prod"' in capsys.readouterr().out
    world.subscriptions[0]["displayName"] = "Production"
    assert world.run("--subscription", "Production") == 1
    assert "Give its ID instead" in capsys.readouterr().out
    assert not world.output.exists()


def test_no_subscription_at_all(world: World, capsys) -> None:
    world.subscriptions = []
    assert world.run() == 3  # NothingToRead
    assert "no enabled subscription" in capsys.readouterr().out


def test_strange_names_are_shown_and_written_safely(world: World, capsys) -> None:
    world.subscriptions = [
        {"subscriptionId": TEST, "displayName": f"\x1b[2J{OTHER_GUID} é", "state": "Enabled"},
    ]
    assert world.run() == 0
    assert "\x1b" not in capsys.readouterr().out
    assert world.data["subscriptions"][0]["name"] == "[2JID é"
    world.subscriptions[0]["displayName"] = None
    assert world.run() == 0
    assert world.data["subscriptions"][0]["name"] == "s1"


# --- Failures ---------------------------------------------------------------------------------


def denied(kind: str, subscription: str, about: str = "") -> Rule:
    def rule(seen: Any) -> Answer:
        if (seen.kind, seen.subscription) != (kind, subscription):
            return None
        same = seen.type == about.lower() if kind == "resources" else about in seen.path
        return refusal() if same else None

    return rule


@pytest.mark.parametrize(
    ("kind", "about", "part"),
    [
        ("resources", VM, "servers"),
        ("resources", SQL_VM, "servers"),
        ("resources", SCALE_SET, "scale_sets"),
        ("resources", DISK, "disks"),
        ("resources", SQL_DB, "databases"),
        ("resources", SQL_POOL, "databases"),
        ("resources", SQL_MI, "databases"),
        ("resources", POSTGRESQL, "databases"),
        ("resources", MYSQL, "databases"),
        ("resources", STORAGE, "storage_accounts"),
        ("skus", "", "sizes"),
        ("metrics", "virtualMachines", "usage"),
        ("metrics", "blobServices", "storage_accounts"),
        ("query", "", "cost"),
    ],
)
def test_one_part_denied_in_one_subscription_does_not_stop_the_run(
    world: World, capsys, kind: str, about: str, part: str
) -> None:
    world.rules.append(denied(kind, PROD, about))
    assert world.run() == 0
    assert world.about()["unread"] == [part]
    assert world.about("Test")["unread"] == []
    assert world.one("servers", "web")["cpu"]
    shown = capsys.readouterr().out
    assert "HTTP 403 AuthorizationFailed" in shown
    text = "You may not see the costs" if part == "cost" else "Could not read"
    assert f"  Production: {text}" in shown
    assert f"Not read in Production: {part.replace('_', ' ')}" in shown
    for secret in ("alice", TOKEN, PROD):
        assert secret not in shown


def test_everything_denied_in_every_subscription(world: World, capsys) -> None:
    world.rules.append(lambda seen: refusal() if seen.kind != "subscriptions" else None)
    assert world.run() == 0
    assert world.about()["unread"] == ["cost", "databases", "disks", "scale_sets", "servers",
                                       "storage_accounts"]  # fmt: skip
    assert world.about()["cost"]["status"] == "denied"
    assert "Check that you have the role Reader" in capsys.readouterr().out


def test_no_list_of_subscriptions_ends_the_run(world: World, capsys) -> None:
    world.rules.append(lambda seen: refusal(403))
    assert world.run() == 1
    shown = capsys.readouterr()
    assert "did not give the list of subscriptions (HTTP 403 AuthorizationFailed)" in shown.out
    assert "alice" not in shown.out + shown.err
    assert not world.output.exists()


def test_strange_error_codes_are_not_shown() -> None:
    assert collect.error_code({"error": {"code": SECRET_TEXT}}) == ""
    assert collect.error_code({"error": {"code": PROD}}) == ""
    assert collect.error_code({"error": "x"}) == ""
    assert collect.error_code(None) == ""
    assert collect.error_code({"error": {"code": "ServerBusy"}}) == "ServerBusy"


def test_an_unexpected_error_shows_no_traceback(world: World, monkeypatch, capsys) -> None:
    def broken(*_: Any) -> Any:
        raise RuntimeError(SECRET_TEXT)

    monkeypatch.setattr(collect, "summary", broken)
    assert world.run() == 1
    shown = capsys.readouterr()
    assert "unexpected problem (RuntimeError)" in shown.out
    assert "alice" not in shown.out + shown.err


def test_metrics_are_given_up_after_many_failures(world: World, capsys) -> None:
    world.estates[TEST] = [vm(f"v{n}", subscription=TEST) for n in range(200)]
    world.rules.append(denied("metrics", TEST))
    assert world.run("--subscription", "Test") == 0
    assert world.about("Test")["unread"] == ["usage"]
    tried = len(world.sent("metrics"))
    assert 20 <= tried < 20 + 16
    assert f"{200 - tried} were not tried" in capsys.readouterr().out
    assert collect.MAX_FAILURES == 20


def test_one_server_without_metrics_keeps_the_others(world: World) -> None:
    world.estates[TEST] = [vm("good", subscription=TEST), vm("bad", subscription=TEST)]
    world.rules.append(denied("metrics", TEST, "/bad/"))
    assert world.run("--subscription", "Test") == 0
    assert world.about("Test")["unread"] == ["usage"]
    assert world.one("servers", "good")["cpu"]
    assert world.one("servers", "bad")["cpu"] is None


def test_failures_count_only_in_a_row(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "THREADS", 1)
    world.estates[TEST] = [vm(f"v{n:03}", subscription=TEST) for n in range(200)]
    world.rules.append(lambda seen: refusal(400) if re.search("/v..[0-8]/", seen.path) else None)
    assert world.run("--subscription", "Test") == 0
    assert world.about("Test")["unread"] == ["usage"]
    assert sum(one["cpu"] is not None for one in world.data["servers"]) == 20


def test_a_repeat_starts_with_those_that_did_not_fail(world: World, monkeypatch) -> None:
    monkeypatch.setattr(collect, "THREADS", 1)
    world.estates[TEST] = [vm(f"v{n:03}", subscription=TEST) for n in range(100)]
    world.rules.append(lambda seen: refusal(400) if re.search("/v0[4-9]./", seen.path) else None)
    assert world.run("--subscription", "Test") == 0
    assert all(one["cpu"] is None for one in world.data["servers"])
    assert world.run("--subscription", "Test") == 0
    assert world.run("--subscription", "Test") == 0
    assert world.run("--subscription", "Test") == 0
    assert sum(one["cpu"] is not None for one in world.data["servers"]) == 40


def test_deleted_servers_and_accounts_have_no_figures(world: World, capsys) -> None:
    """More than MAX_FAILURES of them, as with autoscaling."""
    world.estates[TEST] = [vm(f"v{n}", subscription=TEST) for n in range(60)]
    storage = resource(STORAGE, "gone", {}, subscription=TEST, sku={"name": "Standard_LRS"})
    world.estates[TEST].append(storage | {"kind": "StorageV2"})
    world.rules.append(
        lambda seen: (
            refusal(404, "ResourceNotFound") if re.search("/(v[1-4].|gone)/", seen.path) else None
        )
    )
    assert world.run("--subscription", "Test") == 0
    assert world.about("Test")["unread"] == []
    shown = capsys.readouterr().out
    assert "Without CPU figures: 40 of 60 running servers" in shown
    assert "Without the size of their blobs: 1 of 1 storage accounts" in shown
    assert "without an answer" not in shown
    assert not world.cache.exists()


@pytest.mark.parametrize("threads", [1, 16])
def test_no_thread_continues_after_a_stop(world: World, monkeypatch, threads: int) -> None:
    monkeypatch.setattr(collect, "THREADS", threads)
    tried: list[str] = []
    stopped = threading.Event()

    def read(_azure: Any, azure_id: str, _now: Any) -> dict[str, Any]:
        tried.append(azure_id)
        if azure_id == "499":  # the first
            stopped.set()
            raise collect.Stop("x")
        assert stopped.wait(10)
        threading.Event().wait(0.01)
        return {}

    ids = [str(place) for place in range(500)]
    with pytest.raises(collect.Stop):
        collect.for_each(collect.Azure(), collect.Saved(None, "", {}), "servers", ids, read, NOW)
    for thread in threading.enumerate():
        if "(work)" in thread.name:
            thread.join(10)
    assert len(tried) < 100


def test_a_stop_does_not_wait_for_the_other_threads(world: World) -> None:
    azure = collect.Azure()
    begun, released = threading.Event(), threading.Event()
    finished: list[str] = []

    def read(_azure: Any, azure_id: str, _now: Any) -> dict[str, Any]:
        if azure_id == "b":  # the first
            assert begun.wait(10)
            raise collect.Stop("x")
        begun.set()
        released.wait(5)
        finished.append(azure_id)
        return {}

    try:
        with pytest.raises(collect.Stop):
            collect.for_each(azure, collect.Saved(None, "", {}), "x", ["a", "b"], read, NOW)
        assert finished == []
        assert azure.stopped.is_set()  # so that a thread that waits for a busy Azure ends
    finally:
        released.set()


# --- Several subscriptions at a time ----------------------------------------------------------


def many_subscriptions(world: World, count: int = 12) -> list[str]:
    """Each has a GUID in its name, some have the same name, and one bill is refused."""
    ids = [f"5b000000-0000-4000-8000-{number:012}" for number in range(count)]
    world.subscriptions = [
        {"subscriptionId": one, "displayName": f"Shop {place // 2}", "state": "Enabled"}
        for place, one in enumerate(ids)
    ]
    world.estates = {
        one: [
            *(vm(f"web-{ids[n]}", subscription=one) for n in range(1 + place % 3)),
            vm("strange", None, "Standard_Made_Up", subscription=one),
            disk(f"pvc-{one}") | {"id": azure_id(DISK, f"pvc-{one}", subscription=one)},
            disk("pvc") | {"id": azure_id(DISK, f"pvc-{OTHER_GUID}", subscription=one)},
        ]
        for place, one in enumerate(ids)
    }
    world.costs = {
        one: [cost(azure_id(VM, f"web-{ids[0]}", subscription=one), str(place + 1))]
        for place, one in enumerate(ids)
    }
    world.rules += [
        denied("query", ids[2]),
        denied("resources", ids[3], DISK),
        denied("metrics", ids[5]),
        denied("skus", ids[0]),
        denied("skus", ids[1]),
        denied("skus", ids[7]),
    ]
    return ids


def test_the_file_does_not_depend_on_which_subscription_is_the_fastest(
    world: World, capsys
) -> None:
    ids = many_subscriptions(world)
    with one_at_a_time():
        assert world.run() == 0
    expected, sizes = world.output.read_bytes(), len(world.sent("skus"))
    screen = capsys.readouterr().out.splitlines()
    unread = [one["unread"] for one in world.data["subscriptions"]]
    # The third is the first that can read the sizes. The later ones use its list.
    assert unread == [
        ["sizes"], ["sizes"], ["cost"], ["disks"], [], ["usage"], [], [], [], [], [], [],
    ]  # fmt: skip

    def slow(places: dict[str, float]) -> Callable[[str, bytes | None], None]:
        def delay(target: str, body: bytes | None) -> None:
            text = target + str(body)
            time.sleep(next((places[one] for one in ids if one in text), 0))

        return delay

    chance = random.Random(4)  # noqa: S311 - not for a secret
    delays = [
        {one: 0.0 for one in ids} | {ids[0]: 0.02},  # the first is the last to end
        {one: 0.004 * (place % 4 == 0) for place, one in enumerate(ids)},
        *({one: chance.uniform(0, 0.006) for one in ids} for _ in range(4)),
    ]
    for places in delays:
        shutil.rmtree(world.cache)
        world.output.unlink()
        world.requests.clear()
        world.delay = slow(places)
        assert world.run() == 0
        assert world.output.read_bytes() == expected
        assert len(world.sent("skus")) == sizes
        # The lines of the subscriptions can come in another order, but none is lost or mixed.
        assert sorted(capsys.readouterr().out.splitlines()) == sorted(screen)


def test_four_subscriptions_are_read_at_a_time(world: World, monkeypatch) -> None:
    many_subscriptions(world)
    together = threading.Barrier(4, timeout=10)
    lock = threading.Lock()
    now, most = [0], [0]

    def read(*_: Any) -> Any:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        together.wait()
        with lock:
            now[0] -= 1
        return lambda _: ({}, True)

    monkeypatch.setattr(collect, "read_subscription", read)
    monkeypatch.setattr(collect, "check_all_limits", lambda _: None)
    monkeypatch.setattr(collect, "summary", lambda _: None)
    assert world.run() == 0
    assert most == [4]
    assert collect.SUBSCRIPTIONS_AT_ONCE == 4


def test_a_stop_in_one_subscription_ends_the_others_and_says_why(
    world: World, monkeypatch, capsys
) -> None:
    ids = many_subscriptions(world, 8)
    monkeypatch.setitem(collect.LIMITS, "servers", 6)
    # Only the last of the first four is over the limit by itself, while the others still read.
    world.estates[ids[3]] = [vm(f"v{n}", subscription=ids[3]) for n in range(7)]

    def delay(_: str, body: bytes | None) -> None:
        if ids[3] not in str(body):
            time.sleep(0.02)

    world.delay = delay
    assert world.run() == 4  # TooLarge
    shown = capsys.readouterr().out
    assert "There are 7 servers, more than the 6" in shown
    assert "Stopped." not in shown
    assert not world.output.exists()
    assert {one.subscription for one in world.requests if one.subscription} <= set(ids[:4])
    assert no_thread_is_left()


def test_ctrl_c_ends_all_subscriptions_at_once_and_keeps_what_was_read(
    world: World, monkeypatch, capsys
) -> None:
    ids = many_subscriptions(world, 8)
    world.rules.clear()
    waiting = threading.Semaphore(0)

    def wait(azure: Any, seconds: float) -> None:
        """Azure is busy for a long time, and the waiting is real."""
        if seconds >= 200:
            waiting.release()
        REAL_WAIT(azure, seconds if seconds >= 200 else 0)

    original = threading.Condition.wait_for

    def interrupted(changed: Any, *rest: Any) -> Any:
        if threading.current_thread() is not threading.main_thread():
            return original(changed, *rest)
        for _ in range(7):  # all servers of the first four
            assert waiting.acquire(timeout=10)
        raise KeyboardInterrupt

    busy_metrics = [429, {"Retry-After": "290"}, b""]
    world.rules.append(lambda seen: tuple(busy_metrics) if seen.kind == "metrics" else None)
    monkeypatch.setattr(collect.Azure, "wait", wait)
    monkeypatch.setattr(threading.Condition, "wait_for", interrupted)
    before = time.monotonic()
    assert world.run() == 130
    assert time.monotonic() - before < 5
    assert "Stopped.\nWhat was read is kept until" in capsys.readouterr().out
    assert not world.output.exists()
    assert no_thread_is_left()

    monkeypatch.setattr(threading.Condition, "wait_for", original)
    world.rules.clear()
    world.requests.clear()
    assert world.run() == 0
    # The lists and the costs of the first four were kept, at the least.
    assert {one.subscription for one in world.sent("query")}.isdisjoint(ids[:4])


def no_thread_is_left() -> bool:
    ours = [one for one in threading.enumerate() if "(work)" in one.name]
    for thread in ours:
        thread.join(5)
    return not any(thread.is_alive() for thread in ours)


@pytest.mark.parametrize("call", ["QUERY_RESOURCES", "QUERY_COSTS"])
def test_when_azure_asks_one_to_wait_the_others_wait_too(
    world: World, monkeypatch, call: str
) -> None:
    """These limits are for all subscriptions together."""
    azure = collect.Azure()
    pace = azure._paces[getattr(collect, call)]
    held = []

    def wait(_: Any, seconds: float) -> None:
        if seconds == 40:
            held.append(pace.held())
        world.sleep(seconds)

    monkeypatch.setattr(collect.Azure, "wait", wait)
    world.rules.append(lambda seen: (429, {"Retry-After": "40"}, b"") if seen.at < 1040 else {})
    azure.call(
        getattr(collect, call),
        {"subscription": PROD},
        body={"subscriptions": [PROD], "query": "type =~ 'x'"},
    )
    assert [one.at for one in world.requests] == [1000, 1040]
    assert held == [40]

    pace.hold(100, None)
    pace.hold(5, None)  # a shorter wait does not end a longer one
    assert pace.held() == 100
    assert 100 <= pace.reserve() < pace.reserve() < 103
    world.clock += 100
    assert not pace.held()


def test_a_long_hold_is_not_taken_for_used_up_costs(world: World) -> None:
    pace = collect.Pace(collect.COST_PACE)
    pace.hold(299, None)
    assert [round(pace.reserve()) for _ in range(5)] == [299, 300, 301, 302, 303]


@pytest.mark.parametrize(
    ("call", "status", "headers", "seconds"),
    [
        ("QUERY_RESOURCES", 500, {}, 0),
        ("QUERY_COSTS", 500, {}, 0),
        ("QUERY_COSTS", 0, {}, 0),
        ("QUERY_RESOURCES", 429, {}, 2),
        ("QUERY_RESOURCES", 503, {"Retry-After": "9"}, 9),
        ("READ_SERVER_METRICS", 429, {"Retry-After": "9"}, 0),
    ],
)
def test_the_others_wait_only_for_a_limit_that_they_share(
    world: World, monkeypatch, call: str, status: int, headers: dict[str, str], seconds: int
) -> None:
    azure = collect.Azure()
    held = []
    answers = iter([(status, headers, b""), (200, {}, b"{}")])

    def wait(_: Any, seconds: float) -> None:
        held.append(azure._paces[getattr(collect, call)].held())
        world.sleep(seconds)

    monkeypatch.setattr(collect.Azure, "wait", wait)
    monkeypatch.setattr(collect.Azure, "_exchange", lambda *_: next(answers))
    azure.call(getattr(collect, call), {"subscription": PROD, "group": "a", "name": "b"})
    # The waits: for its turn, after the answer, for its turn again.
    assert held == [0, seconds, 0]


@pytest.mark.parametrize("seconds", [400, 3600])
def test_after_a_wait_that_is_too_long_nobody_sends_or_hangs(
    world: World, capsys, seconds: int
) -> None:
    """The run ends as if each had asked: the lists are unread, and there is a file."""
    many_subscriptions(world)
    world.rules.insert(
        0,
        lambda seen: (
            (429, {"Retry-After": str(seconds)}, b"") if seen.kind == "resources" else None
        ),
    )
    before = world.clock
    assert world.run() == 0
    assert world.clock - before < 60
    assert len(world.sent("resources")) <= collect.SUBSCRIPTIONS_AT_ONCE
    assert all("servers" in one["unread"] for one in world.data["subscriptions"])
    assert capsys.readouterr().out.count("Could not read servers (HTTP 429)") == 12


def test_after_the_last_try_the_others_still_wait(world: World) -> None:
    azure = collect.Azure()
    world.rules.append(busy("query", -1, 429, {}, b""))
    with pytest.raises(collect.Problem):
        azure.call(collect.QUERY_COSTS, {"subscription": PROD})
    assert azure._paces[collect.QUERY_COSTS].held() == 64


def test_a_request_that_waits_when_azure_becomes_busy_waits_longer(
    world: World, monkeypatch
) -> None:
    azure = collect.Azure()
    pace = azure._paces[collect.QUERY_COSTS]
    held = []

    def wait(_: Any, seconds: float) -> None:
        world.sleep(seconds)
        if len(held) < 2:  # each time it waits, another thread is told to wait
            held.append(True)
            pace.hold(25, None)

    monkeypatch.setattr(collect.Azure, "wait", wait)
    world.rules.append(lambda _: {})
    azure.call(collect.QUERY_COSTS, {"subscription": TEST})
    assert [one.at for one in world.requests] == [1050]


def test_a_slow_sign_in_does_not_gather_requests(world: World, monkeypatch) -> None:
    """The moment to send is taken after the sign-in, not before."""
    azure = collect.Azure()
    order: list[str] = []
    program, reserve = world.program, collect.Pace.reserve

    def signing_in(*rest: Any, **options: Any) -> Any:
        order.append("sign-in")
        return program(*rest, **options)

    def reserving(pace: Any) -> float:
        order.append("moment")
        return reserve(pace)

    monkeypatch.setattr(collect.subprocess, "run", signing_in)
    monkeypatch.setattr(collect.Pace, "reserve", reserving)
    azure.call(collect.LIST_SUBSCRIPTIONS)
    assert order == ["sign-in", "moment"]


# --- Metrics ----------------------------------------------------------------------------------


def test_usage_rules() -> None:
    assert collect.usage([]) is None
    full = collect.usage([Decimal(one % 100) for one in range(1345)])
    assert (full["hours"], full["maximum"], full["p95"]) == (336, 99.0, 94.0)
    assert collect.usage([Decimal("-3"), Decimal("120")]) == {
        "hours": 1, "average": 50.0, "p95": 100.0, "maximum": 100.0,
    }  # fmt: skip


def test_without_a_memory_metric_the_cpu_is_still_read(world: World) -> None:
    def cpu_only(seen: Any) -> Answer:
        if seen.kind != "metrics":
            return None
        if "Memory" in seen.query["metricnames"]:
            return refusal(400, "BadRequest")
        return {"value": [percent_series("Percentage CPU", [5])]}

    world.rules.append(cpu_only)
    assert world.run("--subscription", "Test") == 0
    web = world.one("servers", "web")
    assert (web["cpu"]["maximum"], web["memory"]) == (5.0, None)
    assert world.about("Test")["unread"] == []


@pytest.mark.parametrize(
    ("answer", "unread"),
    [
        ({"value": []}, []),
        ({"value": [percent_series("Percentage CPU", [None])]}, []),
        ({"value": [percent_series("Percentage CPU", [], timeseries=[])]}, []),
        ({"value": [percent_series("Percentage CPU", [1], errorCode="Broken")]}, ["usage"]),
        ({"value": None}, ["usage"]),
        ({}, ["usage"]),
    ],
)
def test_odd_metrics(world: World, answer: Any, unread: list[str]) -> None:
    world.rules.append(lambda seen: answer if seen.kind == "metrics" else None)
    assert world.run("--subscription", "Test") == 0
    assert world.about("Test")["unread"] == unread
    assert world.one("servers", "web")["cpu"] is None


def test_a_tier_that_was_emptied_does_not_count(world: World) -> None:
    series = [
        blob_series("Hot", [7]),
        blob_series("Cool", [999], NOW - timedelta(days=2)),
        blob_series(f"x{OTHER_GUID}", [1]),
        blob_series(f"x{PROD}", [2]),
    ]
    answer = {"value": [{"name": {"value": "blobcapacity"}, "timeseries": series}]}
    world.rules.append(lambda seen: answer if "blob" in seen.path else None)
    assert world.run("--subscription", "Production") == 0
    assert world.one("storage_accounts", "logs")["blobs"] == [
        {"tier": "Hot", "size_bytes": 7},
        {"tier": "xID", "size_bytes": 3},
    ]


# --- Odd values -------------------------------------------------------------------------------


def with_value(row: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    copy = json.loads(json.dumps(row))
    *steps, last = path.split(".")
    place = copy
    for step in steps:
        place = place.setdefault(step, {})
    place[last] = value
    return copy


ODD = [
    None, "", 0, -1, 7.5, True, [], {}, [None], ["x"], "x" * 300, "\u200b", "a/b", "Unknown",
    "e\u0301", "\u0130", 10**30, "1E+999999999",
]  # fmt: skip


@pytest.mark.parametrize("value", ODD, ids=[str(place) for place in range(len(ODD))])
def test_odd_values_never_break_the_format(world: World, value: Any) -> None:
    """Every field of every kind of resource in turn, all in one run for each value."""
    rows = []
    for one in ESTATE:
        for query in QUERIES:
            if f"type =~ '{one['type']}'" in query:
                fields = re.findall(r"= ([\w.]+)", query.split("| project ")[1])
                for number, path in enumerate(["name", "location", *fields]):
                    changed = with_value(one, path, value)
                    rows.append({**changed, "id": f"{one['id']}-{number}"})
    world.estates[PROD] = rows
    assert len(rows) > 200
    assert world.run("--subscription", "Production") == 0
    assert len(world.data["disks"]) > 20


@pytest.mark.parametrize("value", ODD, ids=[str(place) for place in range(len(ODD))])
def test_odd_sizes_metrics_and_costs_never_break_the_format(world: World, value: Any) -> None:
    sizes = [
        size("Standard_D4s_v5", **{"vCPUs": "4", "MemoryGB": "16", name: value})
        for name in ("vCPUs", "vCPUsAvailable", "MemoryGB", "CpuArchitectureType", "GPUs")
    ]
    for one in (*sizes, {"resourceType": "virtualMachines", "name": value}):
        world.rules[:] = [lambda seen, one=one: {"value": [one]} if seen.kind == "skus" else None]
        assert world.run("--subscription", "Production") == 0
        assert world.data
    for name in ("ServiceName", "ResourceLocation", "ChargeType", "PricingModel", "ResourceId",
                 "MeterCategory", "Currency", "Cost", "CostUSD"):  # fmt: skip
        world.rules.clear()
        world.costs[PROD] = [*COSTS, {**COSTS[0], name: value}]
        assert world.run("--subscription", "Production") == 0
        assert world.data


def test_a_resource_that_cannot_be_described_is_left_out_and_marked(world: World, capsys) -> None:
    world.estates[PROD] = [
        vm("good"),
        disk("fine"),
        disk("new-kind", sku="Quantum_LRS"),
        disk("no-size", diskSizeGB=None),
        {**disk("foreign"), "id": azure_id(DISK, "foreign", subscription=TEST)},
    ]
    assert world.run("--subscription", "Production") == 0
    assert [one["name"] for one in world.data["disks"]] == ["fine"]
    assert world.about()["unread"] == ["disks"]
    assert "Left out 3 of the disks" in capsys.readouterr().out


def test_an_image_has_three_parts_or_is_not_named() -> None:
    def name(*parts: Any) -> str | None:
        publisher, offer, sku = parts
        return collect.image_name(
            {"imagePublisher": publisher, "imageOffer": offer, "imageSku": sku}
        )

    assert name("a", "b", "c") == "a/b/c"
    assert name("a", "", "c") is None
    assert name("a", None, "c") is None
    assert name("a/b", "c", "d") is None
    assert name("a" * 100, "b" * 100, "c" * 100) is None


@pytest.mark.parametrize(("available", "vcpus"), [(2, 2), (4, 4), (64, 4)])
def test_fewer_vcpus_set_by_the_customer_count(world: World, available: int, vcpus: int) -> None:
    profile = {"vmSize": "standard_d4S_v5", "vmSizeProperties": {"vCPUsAvailable": available}}
    world.estates[TEST] = [vm("web", subscription=TEST, hardwareProfile=profile)]
    assert world.run("--subscription", "Test") == 0
    assert world.one("servers", "web")["vcpus"] == vcpus


@pytest.mark.parametrize(
    ("edition", "licence", "expected"),
    [
        ("Developer", "PAYG", ("Developer", "PAYG")),
        ("Unknown", "ahub", ("unknown", "AHUB")),
        (None, "DR", ("unknown", "DR")),
        ("Web", None, ("Web", None)),
        (None, None, (None, None)),
        ("Unknown", "Other", (None, None)),
    ],
)
def test_sql_server_on_a_server(world: World, edition: Any, licence: Any, expected: Any) -> None:
    server = vm("web", subscription=TEST)
    about = {
        "virtualMachineResourceId": server["id"],
        "sqlImageSku": edition,
        "sqlServerLicenseType": licence,
    }
    world.estates[TEST] = [server, resource(SQL_VM, "web", about, subscription=TEST)]
    assert world.run("--subscription", "Test") == 0
    found = world.one("servers", "web")
    assert (found["sql_edition"], found["sql_licence"]) == expected


def test_copies_of_databases(world: World) -> None:
    def sql(name: str, tier: str, **more: Any) -> dict[str, Any]:
        return database(SQL_DB, f"sql1/{name}", {"name": "X", "tier": tier, "capacity": 4}, **more)

    gib = 1024**3
    world.estates[PROD] = [
        sql("critical", "BusinessCritical", highAvailabilityReplicaCount=3, maxSizeBytes=gib),
        sql("premium", "Premium", highAvailabilityReplicaCount=3, maxSizeBytes=gib),
        sql("one", "Hyperscale", highAvailabilityReplicaCount=1, maxSizeBytes=gib),
        sql("none", "Hyperscale", highAvailabilityReplicaCount=0, maxSizeBytes=gib),
        sql("named", "Hyperscale", secondaryType="Named", maxSizeBytes=gib),
        sql("geo", "Hyperscale", secondaryType="Geo", maxSizeBytes=gib),
        sql(
            "in-pool", "Hyperscale", highAvailabilityReplicaCount=1, maxSizeBytes=gib,
            elasticPoolId=azure_id(SQL_POOL, "sql1/pool"),
        ),
    ]  # fmt: skip
    assert world.run("--subscription", "Production") == 0
    found = {
        one["name"]: (one["high_availability"], one["replicas"], one["storage_gib"])
        for one in world.data["databases"]
    }
    assert found == {
        "critical": (False, 0, 1.0),
        "premium": (False, 0, 1.0),
        "one": (True, 1, 1.0),
        "none": (False, 0, 1.0),
        "named": (False, 0, None),
        "geo": (False, 0, 1.0),
        "in-pool": (False, 0, 1.0),
    }


def test_a_postgresql_cluster_has_nodes(world: World) -> None:
    sku = {"name": "Standard_D4s_v5", "tier": "GeneralPurpose"}
    world.estates[PROD] = [
        database(
            POSTGRESQL, "cluster", sku, cluster={"clusterSize": 8}, storage={"storageSizeGB": 512}
        ),
        database(POSTGRESQL, "single", sku, cluster=None),
        database(POSTGRESQL, "strange", sku, cluster={"clusterSize": 101}),
        database(MYSQL, "mysql", sku, cluster={"clusterSize": 8}),
    ]
    assert world.run("--subscription", "Production") == 0
    found = {one["name"]: one["nodes"] for one in world.data["databases"]}
    assert found == {"cluster": 8, "single": 1, "mysql": 1}
    assert world.about()["unread"] == ["databases"]
    cluster = world.one("databases", "cluster")
    assert (cluster["capacity"], cluster["memory_gib"], cluster["storage_gib"]) == (
        4.0,
        16.0,
        512.0,
    )


@pytest.mark.parametrize(
    ("priority", "spot"), [("Spot", True), ("Low", True), ("Regular", False), (None, False)]
)
def test_spot_servers(world: World, priority: str | None, spot: bool) -> None:
    world.estates[TEST] = [vm("web", subscription=TEST, priority=priority)]
    assert world.run("--subscription", "Test") == 0
    assert world.one("servers", "web")["spot"] is spot


def test_what_has_no_figures_is_counted(world: World, capsys) -> None:
    assert world.run("--subscription", "Production") == 0
    shown = capsys.readouterr().out
    assert "Without CPU figures" not in shown
    assert "Without vCPU and memory of their size: 1 of 5 servers and scale sets" in shown
    assert "Without vCPU of their size: 1 of 4 PostgreSQL and MySQL servers" in shown
    assert "Without the size of their blobs: 1 of 3 storage accounts" in shown
    world.rules.append(lambda seen: {"value": []} if seen.kind == "metrics" else None)
    world.estates[TEST] = [vm("a", subscription=TEST), vm("b", "stopped", subscription=TEST)]
    assert world.run("--subscription", "Test") == 0
    shown = capsys.readouterr().out
    assert "Without CPU figures: 1 of 1 running servers" in shown
    assert "Without memory figures: 1 of 1 running servers" in shown


def test_each_list_of_sizes_is_read_once(world: World) -> None:
    assert world.run() == 0
    assert len(world.sent("skus")) == 1


def test_a_data_warehouse_has_no_capacity(world: World) -> None:
    sku = {"name": "DataWarehouse", "tier": "DataWarehouse", "capacity": 900}
    world.estates[PROD] = [database(SQL_DB, "sql1/dw", sku, maxSizeBytes=-1)]
    assert world.run("--subscription", "Production") == 0
    found = world.one("databases", "dw")
    assert found["kind"] == "sql_database"
    assert (found["capacity"], found["capacity_unit"], found["storage_gib"]) == (None, None, None)


def test_a_scale_set_without_a_mode_is_uniform(world: World) -> None:
    sku = {"name": "Big", "capacity": 0}
    world.estates[PROD] = [resource(SCALE_SET, "plain", {"virtualMachineProfile": {}}, sku=sku)]
    assert world.run("--subscription", "Production") == 0
    assert [(one["name"], one["count"]) for one in world.data["scale_sets"]] == [("plain", 0)]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (f"a-{PROD}-b", "a-ID-b"),
        (f"a{PROD.upper()}b", "aIDb"),
        ("f" * 32, "f" * 32),  # without dashes it cannot be told from a hash
        ("a\tb\x00c\u202ed\u2028e\ud800f", "abcdef"),
        (f"{PROD[:9]}\u200b{PROD[9:]}", "ID"),
        ("e\u0301", "\u00e9"),
        ("\ue000\u0378", "\ue000\u0378"),  # private use and unassigned characters stay
        (" \u200b ", None),
        (5, None),
    ],
)
def test_text_cleaning(before: Any, after: Any) -> None:
    assert collect.clean(before) == after


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("2025-03-04T05:06:07Z", "2025-03-04T05:06:07Z"),
        ("2025-03-04T05:06:07.1234567+05:30", "2025-03-03T23:36:07Z"),
        ("2025-03-04T05:06:07", "2025-03-04T05:06:07Z"),
        ("0001-01-01T00:00:00Z", None),
        ("0001-01-01T00:00:00+05:00", None),
        ("2025-13-04T05:06:07Z", None),
        ("yesterday", None),
        (None, None),
        (5, None),
    ],
)
def test_times(value: Any, text: str | None) -> None:
    assert collect.created(value) == text


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("-13.18", "-13.18"),
        ("1E-7", "0.0000001"),
        ("1.2E+3", "1200"),
        ("-0.00000000001", "0"),
        ("999999999999.1234567891", "999999999999.1234567891"),
    ],
)
def test_decimals_are_exact(value: str, text: str) -> None:
    assert collect.decimal_text(Decimal(value)) == text


# --- Costs ------------------------------------------------------------------------------------


def change_costs(world: World, edit: Callable[[Any, dict[str, Any]], Any]) -> None:
    """Runs edit(request, properties of the answer) on the cost answers of Production."""

    def rule(seen: Any) -> Answer:
        if seen.kind != "query" or seen.subscription != PROD:
            return None
        answer = world._query(seen)
        other = edit(seen, answer["properties"])
        return answer if other is None else other

    world.rules.insert(0, rule)


def test_costs_are_split_as_the_format_says(world: World) -> None:
    assert world.run() == 0
    cost = world.about()["cost"]
    assert (cost["status"], cost["currency"], cost["month"]) == ("available", "INR", "2026-02")

    def rows(part: str, *names: str) -> set[tuple[Any, ...]]:
        return {tuple(one[name] for name in (*names, "amount", "usd")) for one in cost[part]}

    assert rows("lines", "service", "region_name") == {
        ("Virtual Machines", "IN Central", "1036.123456789", "13.2"),
        ("Bandwidth", "IN Central", "0.1", "0.2"),
        ("Storage", "IN Central", "500", "6"),
        ("Key Vault", "IN Central", "7", "0.1"),
        ("unassigned", "unassigned", "-20", "-0.25"),
    }
    assert rows("charges", "charge", "pricing") == {
        ("Usage", "OnDemand", "1510.223456789", "19.1"),
        ("Usage", "Reservation", "33", "0.4"),
        ("unassigned", "unassigned", "-20", "-0.25"),
    }
    assert rows("resources", "list", "id", "category") == {
        ("servers", "s1/shop/web-ID", "Virtual Machines", "1000.123456789", "12.5"),
        ("servers", "s1/shop/web-ID", "Bandwidth", "0.1", "0.2"),
        ("servers", "s1/shop/old", "Virtual Machines", "3", "0.3"),
        # A disk with the same ID as a server.
        ("disks", "s1/shop/old", "Storage", "500", "6"),
        (None, None, "Virtual Machines", "40", "0.5"),
        (None, None, "unassigned", "-20", "-0.25"),
    }


@pytest.mark.parametrize("group", ["ChargeType", "ResourceId"])
@pytest.mark.parametrize("cut", [slice(0, 0), slice(1, None)])
def test_costs_that_do_not_add_up_are_an_error(
    world: World, capsys, group: str, cut: slice
) -> None:
    def edit(seen: Any, found: dict[str, Any]) -> None:
        if group in groups(seen):
            found["rows"] = found["rows"][cut]

    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"
    assert world.about()["unread"] == ["cost"]
    assert "do not add up" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("lost", "total", "status"),
    [("1", "20", "available"), ("1.01", "20", "error"), ("99", "10000", "available")],
)
def test_a_small_difference_is_allowed(world: World, lost: str, total: str, status: str) -> None:
    world.costs[PROD] = [cost("", total, "1"), cost("", lost, "0", ChargeType="X")]

    def edit(seen: Any, found: dict[str, Any]) -> None:
        if "ChargeType" in groups(seen):
            found["rows"] = found["rows"][:1]

    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == status


@pytest.mark.parametrize("usd", ["2.01", "2"])
def test_the_usd_must_add_up_as_well(world: World, usd: str) -> None:
    def edit(seen: Any, found: dict[str, Any]) -> None:
        if "ChargeType" in groups(seen):
            found["rows"][0][-1] = Decimal(usd)

    world.costs[PROD] = [cost("", "5", "1")]
    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == ("available" if usd == "2" else "error")


@pytest.mark.parametrize(
    ("charges", "low"),
    [
        ([("Reservation", "Usage", "0")], True),
        ([("SavingsPlan", "Usage", "0.99")], True),
        ([("Reservation", "Usage", "1")], False),
        ([("OnDemand", "Usage", "0")], False),
        # A reservation that is fully used.
        ([("Reservation", "Usage", "900"), ("Reservation", "UnusedReservation", "0.0001")], False),
        ([("Reservation", "Usage", "0.6"), ("Reservation", "UnusedReservation", "0.6")], False),
        ([("Reservation", "Usage", "0.4"), ("Reservation", "UnusedReservation", "0.4")], True),
        ([("Reservation", "Usage", "900"), ("SavingsPlan", "Usage", "0")], True),
        ([("Reservation", "Refund", "-500")], False),
        ([("Reservation", "Usage", "5"), ("Reservation", "Refund", "-5")], True),
    ],
)
def test_commitments_without_cost_are_named(
    world: World, capsys, charges: list[tuple[str, str, str]], low: bool
) -> None:
    world.costs[PROD] = [cost("", "30")] + [
        cost("", amount, PricingModel=pricing, ChargeType=charge)
        for pricing, charge, amount in charges
    ]
    assert world.run() == 0
    assert ("costs of Production are too low" in capsys.readouterr().out) is low
    found = azure_inventory.parse_azure_inventory(world.output.read_bytes())
    warned = "commitments_without_cost" in azure_inventory.summarise(found).warnings.get("s1", ())
    assert warned is low


@pytest.mark.parametrize(("day", "early"), [(1, True), (5, True), (6, False)])
def test_in_the_first_days_the_costs_are_not_final(
    world: World, monkeypatch, capsys, day: int, early: bool
) -> None:
    world.now = NOW.replace(day=day)
    before: list[str] = []
    monkeypatch.setattr("builtins.input", lambda _: before.append(capsys.readouterr().out) or "y")
    assert collect.main(["--label", "Contoso"]) == 0
    for shown in (before[0], capsys.readouterr().out):
        assert ("can still change" in shown) is early
    found = azure_inventory.parse_azure_inventory(world.output.read_bytes())
    warned = "month_not_final" in azure_inventory.summarise(found).warnings.get("s1", ())
    assert warned is early


def test_two_currencies_in_one_subscription_are_an_error(world: World, capsys) -> None:
    world.costs[PROD] = [cost("", "5"), cost("", "5", Currency="EUR")]
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"
    assert "more than one currency" in capsys.readouterr().out


def test_two_subscriptions_may_have_different_currencies(world: World) -> None:
    world.costs = {PROD: [cost("", "5")], TEST: [cost("", "5", Currency="EUR")]}
    assert world.run() == 0
    assert [one["cost"]["currency"] for one in world.data["subscriptions"]] == ["INR", "EUR"]


def test_without_usd_it_asks_once_more(world: World) -> None:
    def no_usd(seen: Any, _: Any) -> Answer:
        names = [one["name"] for one in seen.body["dataset"]["aggregation"].values()]
        return refusal(400, "BadRequest") if names != ["PreTaxCost"] else None

    change_costs(world, no_usd)
    assert world.run() == 0
    cost = world.about()["cost"]
    assert cost["status"] == "available"
    assert {one["usd"] for part in ("lines", "charges", "resources") for one in cost[part]} == {
        None
    }
    assert len(world.sent("query", subscription=PROD)) == 4


def test_usd_that_is_missing_somewhere_is_left_out_everywhere(world: World) -> None:
    def edit(seen: Any, found: dict[str, Any]) -> None:
        if "ChargeType" in groups(seen):
            found["rows"][0][-1] = None

    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["lines"][0]["usd"] is None


def test_a_sum_may_have_the_name_that_we_gave_it(world: World) -> None:
    def rename(_: Any, found: dict[str, Any]) -> None:
        for one in found["columns"]:
            is_sum = one["name"] in ("Cost", "CostUSD")
            one["name"] = f"total{one['name']}" if is_sum else one["name"].upper()

    change_costs(world, rename)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "available"


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (refusal(401, "Nope"), "denied"),
        (refusal(403, "RBACAccessDenied"), "denied"),
        (refusal(400, "AccountCostDisabled"), "denied"),
        (refusal(400, "BadRequest"), "error"),
        (refusal(404, "NotFound"), "error"),
        ((204, {}, b""), "no_data"),
        ({"properties": {"columns": [], "rows": []}}, "no_data"),
        ({"properties": {"columns": [{"name": "Cost"}], "rows": [[1]]}}, "error"),
        ({"properties": {"rows": [[1]]}}, "error"),
        ({"properties": {"columns": []}}, "error"),
        ({"properties": {"columns": [], "rows": None}}, "error"),
        ({"properties": {"columns": [{"name": "Cost"}], "Rows": [[1]]}}, "error"),
        ({"properties": None}, "error"),
        ({}, "error"),
    ],
)
def test_cost_problems(world: World, capsys, answer: Any, status: str) -> None:
    change_costs(world, lambda *_: answer)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == status
    assert "alice" not in capsys.readouterr().out


def test_nothing_on_a_later_page_of_the_costs_is_an_error(world: World) -> None:
    def edit(seen: Any, found: dict[str, Any]) -> Any:
        if seen.query.get("$skiptoken"):
            return 204, {}, b""
        found["nextLink"] = f"{HOST}{seen.path}?api-version=2026-06-01&$skiptoken=x"
        return None

    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"
    assert world.about()["unread"] == ["cost"]


@pytest.mark.parametrize("amount", [None, "x", True, 10**13])
def test_an_amount_that_is_no_amount_is_an_error(world: World, amount: Any) -> None:
    def edit(_: Any, found: dict[str, Any]) -> None:
        names = [one["name"] for one in found["columns"]]
        found["rows"][0][names.index("Cost")] = amount

    change_costs(world, edit)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"


@pytest.mark.parametrize("currency", [None, "", "rupees"])
def test_a_currency_that_is_not_known_is_an_error(world: World, currency: Any) -> None:
    world.costs[PROD] = [cost("", "5", Currency=currency)]
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"


@pytest.mark.parametrize(
    ("now", "first", "last"),
    [
        (datetime(2026, 1, 1, tzinfo=UTC), "2025-12-01", "2025-12-31"),
        (datetime(2028, 3, 31, 23, 59, tzinfo=UTC), "2028-02-01", "2028-02-29"),
    ],
)
def test_the_month_before(now: datetime, first: str, last: str) -> None:
    assert tuple(map(str, collect.last_month(now))) == (first, last)


# --- Continuing a run -------------------------------------------------------------------------


@contextlib.contextmanager
def one_at_a_time() -> Iterator[None]:
    """So that a test knows what is finished when a subscription ends the run."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(collect, "SUBSCRIPTIONS_AT_ONCE", 1)
        yield


def interrupt(world: World) -> None:
    """Finish the first subscription, then lose the session in the second."""

    def cut(seen: Any) -> Answer:
        if seen.subscription == TEST:
            raise KeyboardInterrupt
        return None

    world.rules.append(cut)
    with one_at_a_time():
        assert world.run() == 130
    world.rules.remove(cut)
    world.requests.clear()


def cached(world: World) -> Path:
    """The file for Production."""
    name = collect.fingerprint(f"{TENANT} {ACCOUNT}", PROD)[:32]
    return world.cache / f"{name}.json"


def test_a_run_that_was_cut_off_continues(world: World, capsys) -> None:
    interrupt(world)
    assert "Stopped.\nWhat was read is kept until 2026-03-16 10:07 UTC." in capsys.readouterr().out
    assert not world.output.exists()
    assert stat.S_IMODE(world.cache.stat().st_mode) == 0o700
    assert stat.S_IMODE(cached(world).stat().st_mode) == 0o600

    world.now += timedelta(hours=23)
    assert world.run() == 0
    # The sizes are added when a subscription is complete, so the end of the run was before that.
    assert {one.kind for one in world.requests if one.subscription == PROD} <= {"skus"}
    assert world.sent("resources", subscription=TEST)
    assert "Production: reading what an earlier run did not" in capsys.readouterr().out
    assert len(world.data["servers"]) == 5
    assert [one.name for one in world.folder.iterdir()] == [collect.OUTPUT]


def test_a_continued_run_gives_the_same_file(world: World) -> None:
    assert world.run() == 0
    expected = world.output.read_bytes()
    interrupt(world)
    assert world.run() == 0
    assert world.output.read_bytes() == expected


@pytest.mark.parametrize(
    ("kind", "about", "part"),
    [
        ("resources", DISK, "disks"),
        ("resources", POSTGRESQL, "databases"),
        ("skus", "", "sizes"),
        ("metrics", "virtualMachines", "usage"),
        ("metrics", "blobServices", "storage_accounts"),
    ],
)
def test_only_what_is_missing_is_read_again(
    world: World, capsys, kind: str, about: str, part: str
) -> None:
    assert world.run() == 0
    expected = world.data
    rule = denied(kind, PROD, about)
    world.rules.append(rule)
    assert world.run() == 0
    assert world.about()["unread"] == [part]
    assert "To try again, run the same command" in capsys.readouterr().out
    assert world.cache.exists()

    world.rules.remove(rule)
    world.requests.clear()
    assert world.run() == 0
    assert world.data == expected
    # The other subscription has read the sizes of this region.
    assert {one.kind for one in world.requests} == {"subscriptions", kind} - {"skus"}
    assert not world.cache.exists()


def test_costs_that_failed_are_read_again_and_nothing_else(world: World) -> None:
    rule = busy("query", -1, *refusal(400, "BadRequest"))
    world.rules.append(rule)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "error"
    world.rules.remove(rule)
    world.requests.clear()
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "available"
    assert {one.kind for one in world.requests} == {"subscriptions", "query"}


def test_denied_costs_are_asked_for_again_and_nothing_else(world: World, capsys) -> None:
    rule = denied("query", PROD)
    world.rules.append(rule)
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "denied"
    shown = capsys.readouterr().out
    assert "To try again, run the same command.\nWhat was read is kept until" in shown
    assert "If you get more rights to see resources, first delete the folder" in shown

    world.rules.remove(rule)
    world.requests.clear()
    assert world.run() == 0
    assert world.about()["cost"]["status"] == "available"
    assert {one.kind for one in world.requests} == {"subscriptions", "query"}
    assert not world.cache.exists()


@pytest.mark.parametrize(("first", "second", "again"), [(1, 2, 0), (4, 5, 0), (5, 6, 3), (6, 7, 0)])
def test_costs_that_were_not_final_are_read_again(
    world: World, first: int, second: int, again: int
) -> None:
    world.now = NOW.replace(day=first)
    interrupt(world)
    world.now = NOW.replace(day=second) - timedelta(hours=1)
    assert world.run() == 0
    assert len(world.sent("query", subscription=PROD)) == again
    assert world.sent("resources", subscription=PROD) == []
    assert world.sent("metrics", subscription=PROD) == []


def test_metrics_that_were_read_are_kept(world: World) -> None:
    world.estates[TEST] = [vm("good", subscription=TEST), vm("bad", subscription=TEST)]
    rule = denied("metrics", TEST, "/bad/")
    world.rules.append(rule)
    assert world.run("--subscription", "Test") == 0
    world.rules.remove(rule)
    world.requests.clear()
    assert world.run("--subscription", "Test") == 0
    assert ["/bad/" in one.path for one in world.sent("metrics")] == [True]
    assert world.one("servers", "good")["cpu"] == world.one("servers", "bad")["cpu"] is not None


def test_costs_are_read_before_metrics(world: World) -> None:
    assert world.run("--subscription", "Production") == 0
    kinds = [one.kind for one in world.requests]
    assert max(place for place, kind in enumerate(kinds) if kind == "query") < kinds.index("skus")
    assert max(place for place, kind in enumerate(kinds) if kind == "query") < kinds.index(
        "metrics"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"version": "0.9.0"},
        {"started_at": collect.time_text(NOW - timedelta(hours=25))},
        {"started_at": collect.time_text(NOW + timedelta(hours=1))},
        {"started_at": None},
        None,
    ],
)
def test_data_that_is_too_old_or_not_known_is_deleted(world: World, change: Any) -> None:
    interrupt(world)
    start = world.cache / "start.json"
    saved = json.loads(start.read_text())
    start.write_text("{broken" if change is None else json.dumps(saved | change))
    kept = cached(world)
    assert kept.exists()
    # Even when the new run reads another subscription, and is cut off.
    world.rules.append(denied("query", TEST))
    assert world.run("--subscription", "Test") == 0
    assert world.cache.exists()
    assert not kept.exists()


def test_a_damaged_file_is_read_again(world: World) -> None:
    interrupt(world)
    cached(world).write_text("{broken")
    assert world.run() == 0
    assert world.sent("query", subscription=PROD)
    assert world.data


@pytest.mark.parametrize(
    ("tenant", "claims"), [(OTHER_GUID, {"oid": ACCOUNT}), (TENANT, {"oid": OTHER_GUID})]
)
def test_the_data_of_another_account_is_neither_used_nor_deleted(
    world: World, tenant: str, claims: dict[str, str]
) -> None:
    interrupt(world)
    kept = cached(world).read_bytes()
    world.tenant, world.claims = tenant, claims
    assert world.run() == 0
    assert world.sent("query", subscription=PROD)
    assert cached(world).read_bytes() == kept

    world.tenant, world.claims = TENANT, {"oid": ACCOUNT}
    world.requests.clear()
    assert world.run() == 0
    assert world.sent("query", subscription=PROD) == []
    assert not world.cache.exists()


@pytest.mark.parametrize("claims", [{}, [], "x", {"oid": 5}, {"oid": ""}, {"oid": None}])
def test_without_a_known_account_nothing_is_kept(world: World, capsys, claims: Any) -> None:
    world.claims = claims
    interrupt(world)
    shown = capsys.readouterr().out
    assert "cannot be tied to your account" in shown
    assert "The same command starts from the beginning" in shown
    assert not world.cache.exists()
    assert world.run() == 0


@pytest.mark.parametrize("token", ["", "opaque", "a.b", "a.%%%.c", "a.\u00e9.c", "a.gICA.c"])
def test_a_token_that_cannot_be_read_names_no_account(token: str) -> None:
    assert collect.account_of(token) == ""


def test_a_finished_run_deletes_only_what_it_used(world: World) -> None:
    rule = denied("metrics", PROD)
    world.rules.append(rule)
    assert world.run("--subscription", "Production") == 0
    assert world.run("--subscription", "Test") == 0
    assert cached(world).exists()
    # Left by a run that was killed while it was writing.
    (world.cache / "tmpabc").write_text("x")
    world.rules.remove(rule)
    world.requests.clear()
    assert world.run("--subscription", "Production") == 0
    assert world.sent("query") == []
    assert not world.cache.exists()


def test_a_cached_subscription_can_get_another_key(world: World) -> None:
    interrupt(world)
    world.subscriptions[0]["displayName"] = "A test"  # now the first in the list
    assert world.run() == 0
    assert world.sent("query", subscription=PROD) == []
    assert world.one("disks", "web_os")["id"] == "s2/shop/web_os"


@pytest.mark.parametrize(
    ("first", "still_used", "too_late"),
    [
        (NOW, timedelta(hours=23), timedelta(hours=24)),
        # The costs are those of the month before.
        (datetime(2026, 3, 31, 23, 0, tzinfo=UTC), timedelta(minutes=59), timedelta(minutes=60)),
    ],
)
def test_how_long_the_cache_is_used(
    world: World, first: datetime, still_used: timedelta, too_late: timedelta
) -> None:
    folder = str(world.folder / "kept")
    saved = collect.Cache(folder, "me", first).open("x")
    saved.steps["cost"] = 1
    saved.save()
    # The age is counted from the first run, also when a later one added to it.
    cache = collect.Cache(folder, "me", first + still_used)
    later = cache.open("x")
    assert later.steps == {"cost": 1}
    later.save()
    assert f"kept until {first + too_late:%Y-%m-%d %H:%M} UTC" in cache.advice()
    assert collect.Cache(folder, "me", first + too_late).open("x").steps == {}
    assert [one.name for one in Path(folder).iterdir()] == ["start.json"]


def test_it_saves_on_the_way(world: World, monkeypatch) -> None:
    """When Cloud Shell closes, the program ends without a chance to save."""
    world.estates[TEST] = [vm(f"v{place}", subscription=TEST) for place in range(1100)]
    original = collect.Saved.save
    saved: list[tuple[bool, int]] = []

    def save(one: Any) -> None:
        original(one)
        if "cost" in one.steps:
            saved.append((world.sent("metrics") != [], len(one.steps)))

    monkeypatch.setattr(collect.Saved, "save", save)
    assert world.run("--subscription", "Test") == 0
    assert saved[0][0] is False  # the costs, before the first metrics
    assert len(saved) >= 3  # and at least once between the metrics and the end


def test_a_sign_in_that_ends_keeps_what_is_finished(world: World, monkeypatch, capsys) -> None:
    def cut(seen: Any) -> Answer:
        if seen.subscription != TEST:
            return None
        monkeypatch.setattr(
            collect.subprocess, "run", lambda command, **_: SimpleNamespace(returncode=1)
        )
        return refusal(401, "ExpiredToken")

    world.rules.append(cut)
    assert world.run() == 1
    shown = capsys.readouterr().out
    assert "sign-in has expired" in shown
    assert "What was read is kept" in shown
    assert cached(world).exists()
    assert not world.output.exists()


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
    assert world.cache.exists()


def test_a_share_without_private_folders(world: World, monkeypatch, capsys) -> None:
    """An SMB share, such as ~/clouddrive, ignores the mode."""
    original = collect.os.mkdir

    def mkdir(path: str, mode: int = 0o777) -> None:
        original(path)
        Path(path).chmod(0o777)

    monkeypatch.setattr(collect.os, "mkdir", mkdir)
    without_cache(world, capsys)
    assert not world.cache.exists()
    interrupt(world)
    assert "The same command starts from the beginning" in capsys.readouterr().out


def test_a_folder_that_cannot_be_written_is_said_at_the_start(
    world: World, monkeypatch, capsys
) -> None:
    def mkdir(*_: Any) -> None:
        raise PermissionError(SECRET_TEXT)

    monkeypatch.setattr(collect.os, "mkdir", mkdir)
    assert world.run() == 1
    assert "cannot write in this folder" in capsys.readouterr().out
    assert [one.kind for one in world.requests] == ["subscriptions"]


@pytest.mark.parametrize("works", [0, 2])
def test_a_full_disk_does_not_stop_the_run(world: World, monkeypatch, capsys, works: int) -> None:
    original = collect.write_private
    tried: list[str] = []

    def write(path: str, data: bytes) -> None:
        if collect.CACHE_FOLDER in path:
            tried.append(path)
            if len(tried) > works:
                raise OSError(28, SECRET_TEXT)
        original(path, data)

    monkeypatch.setattr(collect, "write_private", write)
    assert world.run() == 0
    assert capsys.readouterr().out.count("cannot be kept") == 1
    assert len(tried) == works + 1
    assert world.data
    assert not world.cache.exists()

    tried.clear()
    interrupt(world)
    shown = capsys.readouterr().out
    assert "Not everything that was read is kept" in shown
    assert "is kept until" not in shown


# --- Limits of the file -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limits", "name", "text"),
    [
        ("LIMITS", "servers", "servers, more than the 0"),
        ("LIMITS", "scale_sets", "scale sets, more than the 0"),
        ("LIMITS", "disks", "disks, more than the 0"),
        ("LIMITS", "databases", "databases, more than the 0"),
        ("LIMITS", "storage_accounts", "storage accounts, more than the 0"),
        ("COST_LIMITS", "lines", "list of lines, more than the 0"),
        ("COST_LIMITS", "charges", "list of charges, more than the 0"),
        ("COST_LIMITS", "resources", "list of resources, more than the 0"),
        (None, "MAX_SUBSCRIPTIONS", "subscriptions, more than the 0"),
        (None, "MAX_ATTACHMENTS", "servers on one disk, more than the 0"),
        (None, "MAX_TIERS", "tiers in one storage account, more than the 0"),
        (None, "MAX_FILE_BYTES", "larger than MigrateIQ accepts"),
        (None, "MAX_CONTAINERS", "larger than MigrateIQ accepts"),
        (None, "MAX_COMMAS", "larger than MigrateIQ accepts"),
    ],
)
def test_over_a_limit_nothing_is_written(
    world: World, monkeypatch, capsys, limits: str | None, name: str, text: str
) -> None:
    world.output.write_text("earlier file")
    if limits:
        monkeypatch.setitem(getattr(collect, limits), name, 0)
    else:
        monkeypatch.setattr(collect, name, 0)
    assert world.run() == 4  # TooLarge
    assert text in capsys.readouterr().out
    assert world.output.read_text() == "earlier file"
    assert name == "MAX_SUBSCRIPTIONS" or cached(world).exists()


def many_costs(world: World) -> None:
    disks = [disk(f"disk{place:03}") for place in range(200)]
    world.estates[PROD] = disks
    world.costs[PROD] = [
        cost(one["id"], str((-1) ** place * (place + 1)), f"0.{place + 1:03}")
        for place, one in enumerate(disks)
    ] + [cost("", "1000", "10")]


def named_costs(world: World) -> dict[str | None, tuple[Decimal, Decimal]]:
    return {
        one["id"]: (Decimal(one["amount"]), Decimal(one["usd"]))
        for one in world.about()["cost"]["resources"]
    }


def total(costs: dict[Any, tuple[Decimal, Decimal]]) -> tuple[Decimal, Decimal]:
    return sum(one[0] for one in costs.values()), sum(one[1] for one in costs.values())


def test_too_many_costs_of_resources_are_added_up(world: World, monkeypatch, capsys) -> None:
    many_costs(world)
    assert world.run("--subscription", "Production") == 0
    everything = named_costs(world)
    monkeypatch.setitem(collect.COST_LIMITS, "resources", 51)
    assert world.run("--subscription", "Production") == 0
    fewer = named_costs(world)
    # The largest, also when they are negative, and one row for the others.
    assert fewer.keys() == {None, *(f"s1/shop/disk{place:03}" for place in range(150, 200))}
    assert total(fewer) == total(everything)
    assert "The smallest are added up" in capsys.readouterr().out


def test_a_file_that_is_too_large_names_fewer_resources(world: World, monkeypatch, capsys) -> None:
    many_costs(world)
    assert world.run("--subscription", "Production") == 0
    everything = named_costs(world)
    assert "added up" not in capsys.readouterr().out
    monkeypatch.setattr(collect, "MAX_FILE_BYTES", len(world.output.read_bytes()) - 5_000)
    assert world.run("--subscription", "Production") == 0
    fewer = named_costs(world)
    assert 100 < len(fewer) < 201
    assert total(fewer) == total(everything)
    assert "The smallest are added up" in capsys.readouterr().out


def test_the_limits_are_those_of_the_reader() -> None:
    reader = azure_inventory
    assert {f"MAX_{name.upper()}": limit for name, limit in collect.LIMITS.items()} == {
        f"MAX_{name.upper()}": getattr(reader, f"MAX_{name.upper()}") for name in LISTS
    }
    assert collect.COST_LIMITS == {
        "lines": reader.MAX_LINES,
        "charges": reader.MAX_CHARGES,
        "resources": reader.MAX_RESOURCES,
    }
    for ours, theirs in (
        ("MAX_SUBSCRIPTIONS", "MAX_SUBSCRIPTIONS"),
        ("MAX_ATTACHMENTS", "MAX_ATTACHMENTS"),
        ("MAX_TIERS", "MAX_BLOB_TIERS"),
        ("MAX_FILE_BYTES", "MAX_BYTES"),
        ("MAX_CONTAINERS", "MAX_CONTAINERS"),
        ("MAX_COMMAS", "MAX_COMMAS"),
        ("SHORT_TEXT", "SHORT_TEXT"),
        ("LONG_TEXT", "LONG_TEXT"),
        ("ID_TEXT", "ID_TEXT"),
    ):
        assert getattr(collect, ours) == getattr(reader, theirs)


def test_entries_are_counted_as_the_reader_counts_them(world: World) -> None:
    assert world.run() == 0
    skeleton = re.sub(r'"(?:[^"\\]|\\.)*"', "", world.output.read_text())
    found = collect.count_parts(world.data)
    assert found == (skeleton.count("{") + skeleton.count("["), skeleton.count(","))
