"""The strict reader of the Google Cloud inventory file (docs/gcp-inventory-format.md).

Made-up data. Later tests can import `valid` and the builders of single entries.
"""

from __future__ import annotations

import copy
import json
import random
import time
import tracemalloc
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core import gcp_inventory
from migrateiq.core.gcp_inventory import (
    GcpInventory,
    GcpInventoryError,
    parse_gcp_inventory,
    summarise,
)

SERVER_A = "p1/asia-south1-a/web-1"
SERVER_GONE = "p1/asia-south1-a/web-9"
DISK_A = "p1/asia-south1-a/web-1"  # Google gives a boot disk the name of its server
SQL_A = "p1/asia-south1/orders"
CLUSTER_A = "p2/asia-south1/ledger"
ALLOYDB_A = f"{CLUSTER_A}/ledger-primary"
BUCKET_A = "p2/asia-south1/shop-images"
NODES_A = "p1/asia-south1-a/licensed"
COMMITMENT_A = "p1/asia-south1/one-year"

CORE = "0AAA-0000-0001"
RAM = "0AAA-0000-0002"
DISK_SPACE = "0AAA-0000-0003"
FEE = "0AAA-0000-0004"
SUPPORT = "0BBB-0000-0001"
COMPUTE = "6F81-5844-456A"  # Google's public ID of Compute Engine

FAKE_GUID = "01234567-89ab-cdef-0123-456789abcdef"  # not a real ID
FAKE_BILLING_ACCOUNT = "010101-F0FFF0-10AB10"  # not a real one


def usage(**changes: Any) -> dict[str, Any]:
    return {"hours": 336, "average": 4.5, "p95": 20, "maximum": 61.25} | changes


def server(**changes: Any) -> dict[str, Any]:
    return {
        "id": SERVER_A,
        "name": "web-1",
        "region": "asia-south1",
        "zone": "asia-south1-a",
        "state": "running",
        "machine_type": "n2-standard-4",
        "vcpus": 4,
        "memory_gib": 16,
        "custom": False,
        "shared_core": False,
        "architecture": "x64",
        "gpus": 0,
        "gpu_type": None,
        "local_ssd_gib": 0,
        "os": "windows",
        "licences": ["windows-cloud/windows-server-2022-dc"],
        "spot": False,
        "sole_tenant": False,
        "managed_group": None,
        "kubernetes": False,
        "created_at": "2025-03-01T08:30:00Z",
        "cpu": usage(),
        "memory": None,
    } | changes


def disk(**changes: Any) -> dict[str, Any]:
    return {
        "id": DISK_A,
        "name": "web-1",
        "region": "asia-south1",
        "zones": ["asia-south1-a"],
        "type": "pd-balanced",
        "size_gib": 100,
        "iops": None,
        "throughput_mibps": None,
        "in_storage_pool": False,
        "state": "ready",
        "attached_to": [SERVER_A],
        "created_at": "2025-03-01T08:30:00Z",
    } | changes


def regional_disk(**changes: Any) -> dict[str, Any]:
    own = {"id": "p1/asia-south1/data", "name": "data", "attached_to": []}
    return disk(**own, zones=["asia-south1-a", "asia-south1-b"]) | changes


def sql_instance(**changes: Any) -> dict[str, Any]:
    return {
        "id": SQL_A,
        "name": "orders",
        "region": "asia-south1",
        "engine": "postgresql",
        "version": "POSTGRES_16",
        "edition": "enterprise",
        "role": "primary",
        "primary_id": None,
        "state": "running",
        "tier": "db-custom-2-7680",
        "vcpus": 2,
        "memory_gib": 7.5,
        "shared_core": False,
        "storage_type": "pd_ssd",
        "storage_gib": 100,
        "storage_used_bytes": 21_474_836_480,
        "iops": None,
        "throughput_mibps": None,
        "standby": True,
        "nodes": 1,
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def alloydb_cluster(**changes: Any) -> dict[str, Any]:
    return {
        "id": CLUSTER_A,
        "name": "ledger",
        "region": "asia-south1",
        "version": "POSTGRES_16",
        "role": "primary",
        "state": "running",
        "trial": False,
        "storage_used_bytes": 53_687_091_200,
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def alloydb_instance(**changes: Any) -> dict[str, Any]:
    return {
        "id": ALLOYDB_A,
        "name": "ledger-primary",
        "region": "asia-south1",
        "role": "primary",
        "state": "running",
        "machine_type": "n2-highmem-4",
        "vcpus": 4,
        "memory_gib": 32,
        "standby": True,
        "nodes": 1,
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def spanner_instance(**changes: Any) -> dict[str, Any]:
    return {
        "id": "p2/regional-asia-south1/stock",
        "name": "stock",
        "config": "regional-asia-south1",
        "region": "asia-south1",
        "edition": "standard",
        "processing_units": 1000,
        "autoscaling": False,
        "free": False,
        "state": "ready",
        "storage_used_bytes": 1_073_741_824,
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def bucket(**changes: Any) -> dict[str, Any]:
    return {
        "id": BUCKET_A,
        "name": "shop-images",
        "location": "asia-south1",
        "location_type": "region",
        "default_class": "STANDARD",
        "autoclass": False,
        "sizes": [
            {"storage_class": "STANDARD", "kind": "live", "size_bytes": 5_000_000_000_000},
            {"storage_class": "NEARLINE", "kind": "live", "size_bytes": 0},
        ],
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def commitment(**changes: Any) -> dict[str, Any]:
    return {
        "id": COMMITMENT_A,
        "name": "one-year",
        "region": "asia-south1",
        "state": "active",
        "category": "machine",
        "type": "GENERAL_PURPOSE_N2",
        "months": 12,
        "vcpus": 4,
        "memory_gib": 16,
        "gpus": 0,
        "local_ssd_gib": 0,
        "licences": 0,
        "auto_renew": False,
        "starts_at": "2026-06-01T07:00:00Z",
        "ends_at": "2027-06-01T07:00:00Z",
    } | changes


def node_group(**changes: Any) -> dict[str, Any]:
    return {
        "id": NODES_A,
        "name": "licensed",
        "region": "asia-south1",
        "zone": "asia-south1-a",
        "state": "ready",
        "node_type": "n2-node-80-640",
        "nodes": 1,
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def credit(**changes: Any) -> dict[str, Any]:
    return {"type": "SUSTAINED_USAGE_DISCOUNT", "amount": "-1700", "usd": "-20"} | changes


def line(**changes: Any) -> dict[str, Any]:
    return {
        "project": "p1",
        "list": "servers",
        "id": SERVER_A,
        "price_item": CORE,
        "region": "asia-south1",
        "kind": "usage",
        "amount": "8500.123456789",
        "usd": "100.001452432",
        "credits": [credit()],
    } | changes


def loose_line(**changes: Any) -> dict[str, Any]:
    """A cost without a resource."""
    own = {"list": None, "id": None, "amount": "85", "usd": "1", "credits": []}
    return line(**own) | changes


def fee_of_a_commitment(**changes: Any) -> dict[str, Any]:
    own = {"list": "commitments", "id": COMMITMENT_A, "kind": "commitment_fee", "price_item": FEE}
    return line(**own, credits=[]) | changes


def with_total(account: dict[str, Any]) -> dict[str, Any]:
    """Sets the totals to the sum of the lines, as the collector must."""
    for name, field in (("total", "amount"), ("total_usd", "usd")):
        parts = [part for entry in account["lines"] for part in (entry, *entry["credits"])]
        known = [Decimal(part[field]) for part in parts if part[field] is not None]
        account[name] = str(sum(known, Decimal(0))) if known else None
    return account


def billing_account(**changes: Any) -> dict[str, Any]:
    """With the total of its lines, unless `changes` has a total."""
    account = {
        "key": "b1",
        "status": "available",
        "month": "2026-11",
        "currency": "INR",
        "first_usage": "2026-11-01T07:00:00Z",
        "last_usage": "2026-12-01T07:00:00Z",
        "other_projects": False,
        "lines": [
            line(),
            line(price_item=RAM, amount="4250", usd="50", credits=[]),
            line(list="disks", id=DISK_A, price_item=DISK_SPACE, credits=[]),
            loose_line(kind="commitment_fee", price_item=FEE, amount="850", usd="10"),
            loose_line(project=None, price_item=SUPPORT, region=None),
            loose_line(kind="tax", price_item=None, region=None, amount="2465", usd="29"),
        ],
        "counted": [{"project": "p1", "service": "Networking", "count": 3}],
        "notes": [],
    }
    return with_total(account | changes) | changes


def without_cost(status: str = "no_export", key: str = "b2") -> dict[str, Any]:
    empty = ("month", "currency", "first_usage", "last_usage", "other_projects")
    nothing: dict[str, Any] = dict.fromkeys((*empty, "total", "total_usd"))
    return {"key": key, "status": status, **nothing, "lines": [], "counted": [], "notes": []}


def price_item(**changes: Any) -> dict[str, Any]:
    return {
        "id": CORE,
        "service_id": COMPUTE,
        "service": "Compute Engine",
        "name": "N2 Instance Core running in Mumbai",
    } | changes


def valid() -> dict[str, Any]:
    return {
        "format": "migrateiq-gcp-inventory",
        "version": 1,
        "collector_version": "1.0.0",
        "label": "Shop production",
        "collected_at": "2026-12-22T10:00:00Z",
        "projects": [
            {"key": "p1", "name": "Production", "billing_account": "b1", "unread": []},
            {"key": "p2", "name": "Data", "billing_account": "b2", "unread": ["usage"]},
        ],
        "billing_accounts": [billing_account(), without_cost()],
        "price_items": [
            price_item(),
            price_item(id=RAM, name="N2 Instance Ram running in Mumbai"),
            price_item(id=DISK_SPACE, name="Balanced PD Capacity in Mumbai"),
            price_item(id=FEE, name="Commitment v1: N2 Cpu in Mumbai for 1 Year"),
            price_item(id=SUPPORT, service_id="2062-016F-44A2", service="Support", name="Support"),
        ],
        "servers": [server()],
        "disks": [disk(), regional_disk()],
        "sql_instances": [sql_instance()],
        "alloydb_clusters": [alloydb_cluster()],
        "alloydb_instances": [alloydb_instance()],
        "spanner_instances": [spanner_instance()],
        "buckets": [bucket()],
        "commitments": [commitment()],
        "node_groups": [node_group()],
    }


def encode(document: Any) -> bytes:
    return json.dumps(document).encode()


def changed(*path: Any, to: Any) -> dict[str, Any]:
    document = valid()
    target = document
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = to
    return document


def accept(document: Any) -> GcpInventory:
    result = parse_gcp_inventory(encode(document))
    assert isinstance(result, GcpInventory), result
    return result


def refuse(data: Any) -> GcpInventoryError:
    result = parse_gcp_inventory(data)
    assert isinstance(result, GcpInventoryError)
    assert result.message == gcp_inventory._MESSAGES[result.code]
    return result


ACCOUNT = ("billing_accounts", 0)
LINE = (*ACCOUNT, "lines", 0)
CREDIT = (*LINE, "credits", 0)
LISTS = tuple(gcp_inventory._LISTS)


def place(path: tuple[Any, ...]) -> str:
    """("servers", 0, "id") is written as servers[0].id."""
    steps = (f"[{step}]" if isinstance(step, int) else f".{step}" for step in path)
    return "".join(steps).removeprefix(".")


def without_bill(document: dict[str, Any]) -> dict[str, Any]:
    """For changes of an ID that the bill names."""
    document["billing_accounts"][0] = without_cost(key="b1")
    return document


# ---------------------------------------------------------------------------
# Accepted
# ---------------------------------------------------------------------------


def test_a_valid_file_is_read() -> None:
    result = accept(valid())
    assert result.collected_at == datetime(2026, 12, 22, 10, tzinfo=UTC)
    assert [p.key for p in result.projects] == ["p1", "p2"]
    assert result.projects[1].unread == ("usage",)
    assert result.servers[0].cpu == gcp_inventory.Usage(336, 4.5, 20.0, 61.25)
    assert result.servers[0].licences == ("windows-cloud/windows-server-2022-dc",)
    assert result.disks[1].zones == ("asia-south1-a", "asia-south1-b")
    assert result.sql_instances[0].memory_gib == 7.5
    assert result.alloydb_instances[0].cluster_id == result.alloydb_clusters[0].id
    assert result.buckets[0].sizes is not None
    assert result.buckets[0].sizes[0].size_bytes == 5_000_000_000_000
    assert result.commitments[0].ends_at == datetime(2027, 6, 1, 7, tzinfo=UTC)
    account = result.billing_accounts[0]
    assert account.lines[0].amount == Decimal("8500.123456789")
    assert account.total == Decimal("22950.246913578")
    assert account.warnings == ()
    with pytest.raises(FrozenInstanceError):
        result.label = "x"  # type: ignore[misc]


@pytest.mark.parametrize("name", ["-old @web = 1+1", "=cmd|' /C calc'!A0", "+1", "@sum(1)"])
def test_names_that_look_like_a_formula_are_kept_as_they_are(name: str) -> None:
    """An export must escape them (CLAUDE.md rule 6)."""
    assert accept(changed("projects", 0, "name", to=name)).projects[0].name == name


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("servers", 0), server(vcpus=None, memory_gib=None, architecture=None)),
        (("servers", 0), server(licences=[], created_at=None, cpu=None, os="unknown")),
        (("servers", 0), server(gpus=2, gpu_type="nvidia-tesla-t4", local_ssd_gib=375)),
        (("servers", 0), server(managed_group="p1/asia-south1/workers", kubernetes=True)),
        (("servers", 0), server(managed_group="p1/asia-south1-a/workers")),
        (("servers", 0), server(machine_type="n2-custom-4-8192-ext", custom=True)),
        (("servers", 0, "licences"), ["PROJECT/own-image"]),
        (("servers", 0, "cpu"), usage(average=5.01, p95=5.01, maximum=5)),
        (("servers",), []),
        (("disks", 0, "attached_to"), [SERVER_GONE]),
        (("disks", 0), disk(type="hyperdisk-balanced", iops=5000, throughput_mibps=290)),
        (("disks", 0), disk(type="a-type-of-next-year", in_storage_pool=True)),
        (("sql_instances", 0), sql_instance(engine="mysql", version="MYSQL_8_0_36")),
        (
            ("sql_instances", 0),
            sql_instance(engine="sqlserver", version="SQLSERVER_2022_ENTERPRISE"),
        ),
        (("sql_instances", 0), sql_instance(tier="db-f1-micro", vcpus=None, shared_core=True)),
        (("sql_instances", 0), sql_instance(tier="db-perf-optimized-N-8", vcpus=8, memory_gib=64)),
        (("sql_instances", 0), sql_instance(tier="db-custom-N4-4-8192", vcpus=4, memory_gib=8)),
        (("sql_instances", 0), sql_instance(vcpus=None, memory_gib=None)),
        (("sql_instances", 0), sql_instance(memory_gib=None, storage_type=None, storage_gib=None)),
        (("sql_instances", 0), sql_instance(role="read_replica", primary_id="p1/us-east1/gone")),
        (("sql_instances", 0), sql_instance(role="read_replica", primary_id=None)),
        (("sql_instances", 0), sql_instance(role="read_pool", nodes=3)),
        (("sql_instances", 0, "role"), "green"),
        (("alloydb_clusters", 0), alloydb_cluster(role="secondary", version=None, trial=True)),
        (("alloydb_instances", 0), alloydb_instance(machine_type=None, vcpus=None)),
        (("alloydb_instances", 0), alloydb_instance(role="read_pool", standby=False, nodes=3)),
        (("alloydb_instances",), []),
        (("spanner_instances", 0), spanner_instance(id="p2/nam3/a", config="nam3", region=None)),
        (("spanner_instances", 0), spanner_instance(edition=None, processing_units=None)),
        (("buckets", 0, "sizes"), None),
        (("buckets", 0, "sizes"), []),
        (
            ("buckets", 0),
            bucket(id="p2/us/shop.example.com", location="us", location_type="multi-region"),
        ),
        (("commitments", 0), commitment(category="licence", vcpus=0, memory_gib=0, licences=4)),
        (("commitments", 0), commitment(months=None, starts_at=None, ends_at=None)),
        (("node_groups", 0), node_group(node_type=None, nodes=0)),
        (("billing_accounts", 1), without_cost("denied")),
        (ACCOUNT, billing_account(lines=[line(amount="-999999999999.9999999999", credits=[])])),
        (ACCOUNT, billing_account(lines=[loose_line(amount="0", usd="0")], counted=[])),
        (ACCOUNT, billing_account(first_usage=None, last_usage=None)),
        (ACCOUNT, billing_account(lines=[line(id=NODES_A, list="node_groups")])),
        # A project can have moved to another billing account during the month.
        (ACCOUNT, billing_account(lines=[line(project="p2", id=BUCKET_A, list="buckets")])),
        (ACCOUNT, billing_account(lines=[line(credits=[credit(amount="3", usd="1")])])),
        (ACCOUNT, billing_account(lines=[line(credits=[credit(type="NEW_KIND")])])),
        (ACCOUNT, billing_account(lines=[fee_of_a_commitment()])),
        # Rows with different rates in one line: 100 at 80, less 101 at 90.
        (ACCOUNT, billing_account(lines=[line(amount="-1", usd="0.127777778", credits=[])])),
    ],
)
def test_legitimate_values_are_accepted(path: tuple[Any, ...], value: Any) -> None:
    document = changed(*path, to=value)
    if path[0] != "billing_accounts":
        without_bill(document)
    accept(document)


@pytest.mark.parametrize("status", ["available", "standard_only"])
def test_a_bill_without_resources_is_accepted(status: str) -> None:
    accept(changed(*ACCOUNT, to=billing_account(status=status, lines=[loose_line()], counted=[])))


def test_a_project_whose_billing_account_could_not_be_read() -> None:
    document = valid()
    document["projects"][0] |= {"billing_account": None, "unread": ["billing_account"]}
    assert accept(document).projects[0].billing_account is None


def test_text_is_trimmed_and_normalised() -> None:
    assert accept(changed("projects", 0, "name", to=" cafe\u0301 ")).projects[0].name == "caf\u00e9"


def test_brackets_inside_text_do_not_count_as_nesting() -> None:
    name = '[[[[[[[[{{{{ \\" ,,,, "'
    assert accept(changed("projects", 0, "name", to=name)).projects[0].name == name


# ---------------------------------------------------------------------------
# Refused before or while decoding
# ---------------------------------------------------------------------------


def raw(old: str, new: str) -> bytes:
    content = json.dumps(valid())
    assert old in content
    return content.replace(old, new, 1).encode()


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (None, "invalid_input"),
        ("{}", "invalid_input"),
        (b"", "empty_file"),
        (b" " * (gcp_inventory.MAX_BYTES + 1), "file_too_large"),
        (b"\xff\xfe{}", "invalid_encoding"),
        (b"\xef\xbb\xbf" + encode(valid()), "malformed_json"),
        (b"{", "malformed_json"),
        (encode(valid()) + b"{}", "malformed_json"),
        (b"[" * 7 + b"]" * 7, "not_an_inventory"),
        (b"[" * 8 + b"]" * 8, "too_complex"),
        (b"[" * 5_000_000, "too_complex"),
        (b'{"a":' * 1_000_000, "too_complex"),
        (b"[" + b"[]," * 700_000 + b"0]", "too_complex"),
        (b"[" + b"0," * 1_300_000 + b"0]", "too_complex"),
        (b"null", "not_an_inventory"),
        (b"{}", "not_an_inventory"),
        (raw("migrateiq-gcp-inventory", "migrateiq-azure-inventory"), "not_an_inventory"),
        (raw('"version": 1', '"version": 2'), "unsupported_version"),
        (raw('"version": 1', '"version": true'), "unsupported_version"),
        (raw('"version": 1', '"version": 1, "version": 1'), "duplicate_field"),
        (raw('"size_gib": 100', '"size_gib": 1, "size_gib": 1'), "duplicate_field"),
        (raw('"size_gib": 100', '"size_gib": NaN'), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": 1e999'), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": ' + "9" * 5_000_000), "invalid_number"),
        (raw("Production", "Produc\ntion"), "malformed_json"),
    ],
    ids=lambda value: value if isinstance(value, str) and len(value) < 40 else "data",
)
def test_a_hostile_or_foreign_file_is_refused(data: Any, code: str) -> None:
    assert refuse(data).code == code


def test_a_file_of_exactly_the_largest_size_is_read() -> None:
    data = encode(valid())
    padded = data + b" " * (gcp_inventory.MAX_BYTES - len(data))
    assert isinstance(parse_gcp_inventory(padded), GcpInventory)


# ---------------------------------------------------------------------------
# Refused fields
# ---------------------------------------------------------------------------

OBJECTS: list[tuple[Any, ...]] = [
    (),
    ("projects", 0),
    ACCOUNT,
    LINE,
    CREDIT,
    (*ACCOUNT, "counted", 0),
    ("price_items", 0),
    *((name, 0) for name in LISTS),
    ("servers", 0, "cpu"),
    ("buckets", 0, "sizes", 0),
]


def at(document: Any, path: tuple[Any, ...]) -> Any:
    for step in path:
        document = document[step]
    return document


FIELDS = [(path, name) for path in OBJECTS for name in at(valid(), path)]
NULLABLE = {
    "projects": {"billing_account"},
    "billing_accounts": {"month", "currency", "first_usage", "last_usage", "other_projects"}
    | {"total", "total_usd"},
    "lines": {"project", "list", "id", "price_item", "region", "usd"},
    "credits": {"usd"},
    "counted": {"project"},
    "servers": {"vcpus", "memory_gib", "architecture", "gpu_type", "managed_group", "created_at"}
    | {"cpu", "memory"},
    "disks": {"iops", "throughput_mibps", "created_at"},
    "sql_instances": {"edition", "primary_id", "vcpus", "memory_gib", "storage_type"}
    | {"storage_gib", "storage_used_bytes", "iops", "throughput_mibps", "created_at"},
    "alloydb_clusters": {"version", "storage_used_bytes", "created_at"},
    "alloydb_instances": {"machine_type", "vcpus", "memory_gib", "created_at"},
    "spanner_instances": {"region", "edition", "processing_units", "storage_used_bytes"}
    | {"created_at"},
    "buckets": {"sizes", "created_at"},
    "commitments": {"months", "starts_at", "ends_at"},
    "node_groups": {"node_type", "created_at"},
}


@pytest.mark.parametrize("path", OBJECTS, ids=place)
def test_an_unknown_field_is_refused(path: tuple[Any, ...]) -> None:
    document = valid()
    at(document, path)["secret-name"] = 1
    error = refuse(encode(document))
    assert (error.code, error.where) == ("unknown_field", place(path))


@pytest.mark.parametrize(("path", "name"), FIELDS, ids=str)
def test_a_missing_field_is_refused(path: tuple[Any, ...], name: str) -> None:
    document = valid()
    del at(document, path)[name]
    special = {"format": "not_an_inventory", "version": "unsupported_version"}
    code = "missing_field" if path else special.get(name, "missing_field")
    error = refuse(encode(document))
    assert (error.code, error.where) == (code, place(path))


@pytest.mark.parametrize(("path", "name"), FIELDS, ids=str)
def test_a_field_of_the_wrong_type_is_refused(path: tuple[Any, ...], name: str) -> None:
    value = at(valid(), path)[name]
    owner = [step for step in path if isinstance(step, str)][-1:]
    may_be_null = owner and name in NULLABLE.get(owner[0], set())
    # Inside a credit an object or a list is already too deep.
    wrong: list[Any] = [] if path == CREDIT else [{"a": 1}, [1]]
    if not isinstance(value, bool):
        wrong += [True]
    if not may_be_null:
        wrong += [None]
    if not isinstance(value, int | float | None):
        wrong += [7]
    if not isinstance(value, str) and value is not None:
        wrong += ["7"]
    for other in wrong:
        error = refuse(encode(changed(*path, name, to=other)))
        if not path and name in ("format", "version"):
            continue
        assert error.where.startswith(place((*path, name)))
        assert error.code in ("wrong_type", "unknown_field"), other


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        (("collector_version",), "1.0", "invalid_value"),
        (("label",), " ", "invalid_value"),
        (("collected_at",), "2026-13-01T00:00:00Z", "invalid_value"),
        (("projects",), [], "invalid_value"),
        (("projects", 0, "key"), "p0", "invalid_value"),
        (("projects", 0, "key"), "p01", "invalid_value"),
        (("projects", 0, "key"), "p501", "invalid_value"),
        (("projects", 0, "key"), "shop-prod-123", "invalid_value"),
        (("projects", 0, "billing_account"), "b101", "invalid_value"),
        (("projects", 0, "billing_account"), FAKE_BILLING_ACCOUNT, "invalid_value"),
        (("projects", 0, "unread"), ["servers", "servers"], "duplicate_item"),
        (("projects", 0, "unread"), ["cost"], "invalid_value"),
        (("servers", 0, "id"), "p1/web-1", "invalid_value"),
        (("servers", 0, "id"), "p1/asia-south1-a/a/b", "invalid_value"),
        (("servers", 0, "id"), "p1//web-1", "invalid_value"),
        (("servers", 0, "id"), "p1/ /web-1", "invalid_value"),
        (("servers", 0, "id"), "p1/asia-south1-a/Web-1", "invalid_value"),
        (("servers", 0, "id"), "shop-prod/asia-south1-a/web-1", "invalid_value"),
        (("servers", 0, "name"), "", "invalid_value"),
        (("servers", 0, "name"), "a\x00b", "control_characters"),
        (("servers", 0, "name"), "a\u202eb", "control_characters"),
        (("servers", 0, "name"), "a\u200bb", "control_characters"),
        (("servers", 0, "name"), "a\ud800b", "control_characters"),
        (("servers", 0, "region"), "Mumbai", "invalid_value"),
        (("servers", 0, "zone"), "asia/south1", "invalid_value"),
        (("servers", 0, "state"), "RUNNING", "invalid_value"),
        (("servers", 0, "machine_type"), "zones/a/machineTypes/n2", "invalid_value"),
        (("servers", 0, "architecture"), "X86_64", "invalid_value"),
        (("servers", 0, "os"), "Linux", "invalid_value"),
        (("servers", 0, "licences"), ["windows-server-2022-dc"], "invalid_value"),
        (("servers", 0, "licences"), ["a/b/c"], "invalid_value"),
        (("servers", 0, "licences"), ["a/B"], "invalid_value"),
        (("servers", 0, "licences"), ["a/b", "a/b"], "duplicate_item"),
        (("servers", 0, "managed_group"), "workers", "invalid_value"),
        (("servers", 0, "vcpus"), 4.0, "wrong_type"),
        (("disks", 0, "type"), "PD-SSD", "invalid_value"),
        (("disks", 0, "zones"), ["asia-south1-a"] * 2, "duplicate_item"),
        (("disks", 0, "size_gib"), 100.0, "wrong_type"),
        (("disks", 0, "state"), "READY", "invalid_value"),
        (("disks", 0, "attached_to"), [SERVER_A, SERVER_A], "duplicate_item"),
        (("disks", 0, "attached_to"), ["web-1"], "invalid_value"),
        (("sql_instances", 0, "engine"), "oracle", "invalid_value"),
        (("sql_instances", 0, "version"), "postgres 16", "invalid_value"),
        (("sql_instances", 0, "role"), "external", "invalid_value"),
        (("sql_instances", 0, "state"), "runnable", "invalid_value"),
        (("alloydb_instances", 0, "id"), CLUSTER_A, "invalid_value"),
        (("alloydb_instances", 0, "role"), "primary_pool", "invalid_value"),
        (("buckets", 0, "location"), "ASIA-SOUTH1", "invalid_value"),
        (("buckets", 0, "default_class"), "Standard", "invalid_value"),
        (("buckets", 0, "sizes", 0, "kind"), "live-object", "invalid_value"),
        (("commitments", 0, "state"), "expired", "invalid_value"),
        (("commitments", 0, "category"), "MACHINE", "invalid_value"),
        (("price_items", 0, "id"), "0AAA-0000", "invalid_value"),
        (("price_items", 0, "service"), "", "invalid_value"),
        ((*ACCOUNT, "status"), "ok", "invalid_value"),
        ((*ACCOUNT, "month"), "202611", "invalid_value"),
        ((*ACCOUNT, "currency"), "inr", "invalid_value"),
        ((*LINE, "list"), "projects", "invalid_value"),
        ((*LINE, "kind"), "regular", "invalid_value"),
        ((*LINE, "id"), "web-1", "invalid_value"),
        ((*LINE, "region"), "Mumbai", "invalid_value"),
        ((*CREDIT, "type"), "sustained", "invalid_value"),
        ((*CREDIT, "type"), "", "invalid_value"),
    ],
)
def test_a_wrong_value_is_refused(path: tuple[Any, ...], value: Any, code: str) -> None:
    error = refuse(encode(changed(*path, to=value)))
    assert error.code == code
    assert error.where.startswith(place(path))


@pytest.mark.parametrize(
    "value",
    ["", "1e5", "NaN", "Infinity", "+1", " 1", "1\n", "1.", ".5", "1_000", "1,000", "\u0661"]
    + ["1" * 13, "0." + "1" * 11, "9" * 1_000_000],
    ids=lambda value: ascii(value)[:20],
)
def test_money_is_a_plain_decimal_string(value: str) -> None:
    paths = [(*owner, field) for owner in (LINE, CREDIT) for field in ("amount", "usd")]
    for path in (*paths, (*ACCOUNT, "total"), (*ACCOUNT, "total_usd")):
        error = refuse(encode(changed(*path, to=value)))
        assert (error.code, error.where) == ("invalid_number", place(path))


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        (("projects",), 500),
        (("projects", 0, "unread"), 14),
        (("billing_accounts",), 100),
        ((*ACCOUNT, "lines"), 60_000),
        ((*LINE, "credits"), 20),
        ((*ACCOUNT, "counted"), 10_000),
        (("price_items",), 10_000),
        (("servers",), 5_000),
        (("servers", 0, "licences"), 32),
        (("disks",), 20_000),
        (("disks", 0, "zones"), 2),
        (("disks", 0, "attached_to"), 2_500),
        (("sql_instances",), 5_000),
        (("alloydb_clusters",), 1_000),
        (("alloydb_instances",), 5_000),
        (("spanner_instances",), 1_000),
        (("buckets",), 10_000),
        (("buckets", 0, "sizes"), 40),
        (("commitments",), 2_000),
        (("node_groups",), 1_000),
    ],
)
def test_lists_have_the_limits_of_the_contract(path: tuple[Any, ...], limit: int) -> None:
    """At the limit the first entry is reported, one above it the list is."""
    error = refuse(encode(changed(*path, to=[0] * limit)))
    assert (error.code, error.where) == ("wrong_type", place(path) + "[0]")
    error = refuse(encode(changed(*path, to=[0] * (limit + 1))))
    assert (error.code, error.where) == ("too_many_items", place(path))


def with_a_predefined_tier(document: dict[str, Any]) -> dict[str, Any]:
    """A `db-custom-` tier fixes the vCPU and memory."""
    document["sql_instances"][0]["tier"] = "db-perf-optimized-N-2"
    return document


@pytest.mark.parametrize(
    ("path", "low", "high"),
    [
        (("servers", 0, "vcpus"), 1, 10_000),
        (("servers", 0, "memory_gib"), None, 100_000),
        (("servers", 0, "local_ssd_gib"), 0, 10_000_000),
        (("servers", 0, "cpu", "hours"), 1, 336),
        (("servers", 0, "cpu", "maximum"), None, 100),
        (("disks", 0, "size_gib"), 1, 10_000_000),
        (("disks", 0, "iops"), 0, 10_000_000),
        (("disks", 0, "throughput_mibps"), 0, 10_000_000),
        (("sql_instances", 0, "vcpus"), 1, 10_000),
        (("sql_instances", 0, "memory_gib"), None, 100_000),
        (("sql_instances", 0, "storage_gib"), 0, 10_000_000),
        (("sql_instances", 0, "storage_used_bytes"), 0, 10**18),
        (("sql_instances", 0, "iops"), 0, 10_000_000),
        (("sql_instances", 0, "throughput_mibps"), 0, 10_000_000),
        (("alloydb_clusters", 0, "storage_used_bytes"), 0, 10**18),
        (("alloydb_instances", 0, "vcpus"), 1, 10_000),
        (("alloydb_instances", 0, "memory_gib"), None, 100_000),
        (("spanner_instances", 0, "processing_units"), 0, 100_000_000),
        (("spanner_instances", 0, "storage_used_bytes"), 0, 10**18),
        (("buckets", 0, "sizes", 0, "size_bytes"), 0, 10**18),
        (("commitments", 0, "months"), 1, 120),
        (("commitments", 0, "vcpus"), 0, 10_000_000),
        (("commitments", 0, "memory_gib"), 0, 10_000_000),
        (("commitments", 0, "gpus"), 0, 10_000_000),
        (("commitments", 0, "local_ssd_gib"), 0, 10_000_000),
        (("commitments", 0, "licences"), 0, 10_000_000),
        (("node_groups", 0, "nodes"), 0, 1_000),
        ((*ACCOUNT, "counted", 0, "count"), 1, 10**9),
    ],
)
def test_numbers_have_the_limits_of_the_contract(
    path: tuple[Any, ...], low: int | None, high: int
) -> None:
    accept(with_a_predefined_tier(changed(*path, to=high)))
    outside = [high + 1, -1]
    if low is not None:
        accept(with_a_predefined_tier(changed(*path, to=low)))
        outside.append(low - 1)
    for value in outside:
        error = refuse(encode(changed(*path, to=value)))
        assert (error.code, error.where) == ("out_of_range", place(path))


def test_counts_that_depend_on_another_field_have_limits() -> None:
    accept(changed("servers", 0, to=server(gpus=1_000, gpu_type="a100")))
    error = refuse(encode(changed("servers", 0, to=server(gpus=1_001, gpu_type="a100"))))
    assert (error.code, error.where) == ("out_of_range", "servers[0].gpus")
    pools = [
        ("sql_instances", sql_instance(role="read_pool")),
        ("alloydb_instances", alloydb_instance(role="read_pool", standby=False)),
    ]
    for name, pool in pools:
        accept(changed(name, 0, to=pool | {"nodes": 1_000}))
        for nodes in (0, 1_001):
            error = refuse(encode(changed(name, 0, to=pool | {"nodes": nodes})))
            assert (error.code, error.where) == ("out_of_range", f"{name}[0].nodes")


@pytest.mark.parametrize("name", ["servers", "sql_instances", "alloydb_instances"])
def test_memory_is_above_zero(name: str) -> None:
    accept(with_a_predefined_tier(changed(name, 0, "memory_gib", to=0.25)))
    for zero in (0, 0.0, -0.0):
        assert refuse(encode(changed(name, 0, "memory_gib", to=zero))).code == "out_of_range"


@pytest.mark.parametrize(
    ("path", "limit", "code"),
    [
        (("label",), 64, "text_too_long"),
        (("projects", 0, "name"), 64, "text_too_long"),
        *(((name, 0, "name"), 256, "text_too_long") for name in LISTS),
        (("price_items", 0, "name"), 256, "text_too_long"),
        (("price_items", 0, "service"), 256, "text_too_long"),
        ((*ACCOUNT, "counted", 0, "service"), 256, "text_too_long"),
        (("sql_instances", 0, "tier"), 64, "text_too_long"),
        (("servers", 0, "machine_type"), 64, "invalid_value"),
        (("disks", 0, "type"), 64, "invalid_value"),
        (("disks", 0, "state"), 64, "invalid_value"),
        ((*LINE, "region"), 32, "invalid_value"),
    ],
)
def test_texts_have_the_limits_of_the_contract(
    path: tuple[Any, ...], limit: int, code: str
) -> None:
    accept(changed(*path, to="x" * limit))
    error = refuse(encode(changed(*path, to="x" * (limit + 1))))
    assert (error.code, error.where) == (code, place(path))


def test_ids_have_a_limit() -> None:
    start = "p1/asia-south1-a/"
    longest = start + "x" * (400 - len(start))
    accept(without_bill(changed("servers", 0, "id", to=longest)))
    assert refuse(encode(changed("servers", 0, "id", to=longest + "x"))).code == "text_too_long"


def test_five_hundred_projects_are_read() -> None:
    document = valid()
    document["projects"] = [
        {"key": f"p{n}", "name": "Same name", "billing_account": "b1", "unread": []}
        for n in range(1, 501)
    ]
    assert summarise(accept(document)).projects == 500


# ---------------------------------------------------------------------------
# Consistency
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", LISTS)
def test_ids_are_unique_in_a_list_and_in_a_known_project(name: str) -> None:
    document = valid()
    document[name] = [document[name][0]] * 2
    error = refuse(encode(document))
    assert (error.code, error.where) == ("duplicate_item", f"{name}[1]")
    entry = document[name][0]
    moved = entry | {"id": "p3" + entry["id"][2:]}
    if name == "servers":
        moved["managed_group"] = None
    error = refuse(encode(changed(name, to=[moved])))
    assert (error.code, error.where) == ("unknown_project", f"{name}[0].id")


@pytest.mark.parametrize(
    ("path", "value", "code", "where"),
    [
        (("projects", 1, "key"), "p1", "duplicate_item", "projects[1]"),
        (("projects", 0, "billing_account"), None, "inconsistent", "projects[0]"),
        (("projects", 0, "unread"), ["billing_account"], "inconsistent", "projects[0]"),
        (
            ("projects", 0, "billing_account"),
            "b3",
            "unknown_billing_account",
            "projects[0].billing_account",
        ),
        (("billing_accounts", 1, "key"), "b1", "duplicate_item", "billing_accounts[1]"),
        (("price_items", 1, "id"), CORE, "duplicate_item", "price_items[1]"),
        (("servers", 0), server(vcpus=None), "inconsistent", "servers[0]"),
        (("servers", 0), server(memory_gib=None), "inconsistent", "servers[0]"),
        (("servers", 0), server(gpus=1), "inconsistent", "servers[0]"),
        (("servers", 0), server(gpu_type="nvidia-l4"), "inconsistent", "servers[0]"),
        (("servers", 0), server(region="us-east1"), "inconsistent", "servers[0]"),
        (("servers", 0), server(zone="asia-south1-b"), "inconsistent", "servers[0]"),
        (("servers", 0), server(managed_group="p2/asia-south1/a"), "inconsistent", "servers[0]"),
        (("servers", 0), server(managed_group="p1/us-east1/a"), "inconsistent", "servers[0]"),
        (("servers", 0, "cpu"), usage(average=61.27), "inconsistent", "servers[0].cpu"),
        (("servers", 0, "memory"), usage(p95=61.27), "inconsistent", "servers[0].memory"),
        (("disks", 0), disk(zones=[]), "inconsistent", "disks[0]"),
        (("disks", 0), disk(zones=["us-east1-b"]), "inconsistent", "disks[0]"),
        (("disks", 0), disk(zones=["asia-south1-b"]), "inconsistent", "disks[0]"),
        (("disks", 1), regional_disk(id="p1/asia-south1-a/data"), "inconsistent", "disks[1]"),
        (("disks", 1), regional_disk(zones=[]), "inconsistent", "disks[1]"),
        (
            ("disks", 0, "attached_to"),
            [SERVER_A, "p3/a/b"],
            "unknown_project",
            "disks[0].attached_to[1]",
        ),
        (("sql_instances", 0), sql_instance(nodes=2), "inconsistent", "sql_instances[0]"),
        (("sql_instances", 0), sql_instance(region="us-east1"), "inconsistent", "sql_instances[0]"),
        (
            ("sql_instances", 0),
            sql_instance(primary_id="p1/asia-south1/other"),
            "inconsistent",
            "sql_instances[0]",
        ),
        (
            ("sql_instances", 0),
            sql_instance(role="read_replica", primary_id=SQL_A),
            "inconsistent",
            "sql_instances[0]",
        ),
        (
            ("sql_instances", 0),
            sql_instance(role="read_replica", primary_id="p2/asia-south1/other"),
            "inconsistent",
            "sql_instances[0]",
        ),
        (("sql_instances", 0, "vcpus"), 4, "inconsistent", "sql_instances[0]"),
        (("sql_instances", 0, "memory_gib"), 8, "inconsistent", "sql_instances[0]"),
        (
            ("sql_instances", 0),
            sql_instance(tier="db-custom-N4-2-4096", vcpus=4096, memory_gib=4),
            "inconsistent",
            "sql_instances[0]",
        ),
        (("alloydb_clusters",), [], "unknown_resource", "alloydb_instances[0].id"),
        (
            ("alloydb_instances", 0),
            alloydb_instance(nodes=2),
            "inconsistent",
            "alloydb_instances[0]",
        ),
        (
            ("alloydb_instances", 0),
            alloydb_instance(role="read_pool"),
            "inconsistent",
            "alloydb_instances[0]",
        ),
        (("spanner_instances", 0, "config"), "nam3", "inconsistent", "spanner_instances[0]"),
        (("spanner_instances", 0, "region"), "us-east1", "inconsistent", "spanner_instances[0]"),
        (("spanner_instances", 0, "region"), None, "inconsistent", "spanner_instances[0]"),
        (
            ("spanner_instances", 0),
            spanner_instance(id="p2/nam3/a", config="nam3"),
            "inconsistent",
            "spanner_instances[0]",
        ),
        (("buckets", 0, "location"), "us", "inconsistent", "buckets[0]"),
        (
            ("buckets", 0, "sizes"),
            [{"storage_class": "STANDARD", "kind": "live", "size_bytes": n} for n in (1, 2)],
            "duplicate_item",
            "buckets[0].sizes[1]",
        ),
        (
            ("commitments", 0, "ends_at"),
            "2026-05-01T00:00:00Z",
            "inconsistent",
            "commitments[0]",
        ),
        (("node_groups", 0, "zone"), "asia-south1-b", "inconsistent", "node_groups[0]"),
        ((*ACCOUNT, "month"), None, "inconsistent", "billing_accounts[0]"),
        ((*ACCOUNT, "month"), "2026-12", "inconsistent", "billing_accounts[0].month"),
        ((*ACCOUNT, "month"), "2026-10", "inconsistent", "billing_accounts[0].month"),
        ((*ACCOUNT, "currency"), None, "inconsistent", "billing_accounts[0]"),
        ((*ACCOUNT, "other_projects"), None, "inconsistent", "billing_accounts[0]"),
        ((*ACCOUNT, "lines"), [], "inconsistent", "billing_accounts[0]"),
        ((*ACCOUNT, "first_usage"), None, "inconsistent", "billing_accounts[0]"),
        (
            (*ACCOUNT, "first_usage"),
            "2026-10-31T23:00:00Z",
            "inconsistent",
            "billing_accounts[0].first_usage",
        ),
        (
            (*ACCOUNT, "last_usage"),
            "2026-12-02T00:00:00Z",
            "inconsistent",
            "billing_accounts[0].first_usage",
        ),
        (
            (*ACCOUNT, "last_usage"),
            "2026-11-01T06:00:00Z",
            "inconsistent",
            "billing_accounts[0].first_usage",
        ),
        ((*ACCOUNT, "status"), "no_data", "inconsistent", "billing_accounts[0]"),
        ((*ACCOUNT, "status"), "standard_only", "inconsistent", "billing_accounts[0]"),
        (
            ACCOUNT,
            billing_account(status="standard_only", lines=[loose_line()]),  # it has `counted`
            "inconsistent",
            "billing_accounts[0]",
        ),
        (
            ACCOUNT,
            billing_account(lines=[line(), line(amount="1")]),
            "duplicate_item",
            "billing_accounts[0].lines[1]",
        ),
        (
            (*LINE, "credits"),
            [credit(), credit(amount="1")],
            "duplicate_item",
            "billing_accounts[0].lines[0].credits[1]",
        ),
        (
            (*ACCOUNT, "counted"),
            [{"project": None, "service": "BigQuery", "count": n} for n in (1, 2)],
            "duplicate_item",
            "billing_accounts[0].counted[1]",
        ),
        (
            (*ACCOUNT, "counted", 0, "project"),
            "p3",
            "unknown_project",
            "billing_accounts[0].counted[0].project",
        ),
        (
            (*ACCOUNT, "lines", 3, "project"),
            "p3",
            "unknown_project",
            "billing_accounts[0].lines[3].project",
        ),
        (
            (*LINE, "price_item"),
            "0AAA-0000-0009",
            "unknown_price_item",
            "billing_accounts[0].lines[0].price_item",
        ),
        ((*LINE, "id"), SERVER_GONE, "unknown_resource", "billing_accounts[0].lines[0].id"),
        ((*LINE, "list"), "buckets", "unknown_resource", "billing_accounts[0].lines[0].id"),
        ((*LINE, "list"), None, "inconsistent", "billing_accounts[0].lines[0]"),
        ((*LINE, "id"), None, "inconsistent", "billing_accounts[0].lines[0]"),
        ((*LINE, "project"), None, "inconsistent", "billing_accounts[0].lines[0]"),
        ((*LINE, "project"), "p2", "inconsistent", "billing_accounts[0].lines[0]"),
        ((*LINE, "kind"), "tax", "inconsistent", "billing_accounts[0].lines[0]"),
        ((*LINE, "kind"), "commitment_fee", "inconsistent", "billing_accounts[0].lines[0]"),
        (
            ACCOUNT,
            billing_account(lines=[fee_of_a_commitment(kind="tax")]),
            "inconsistent",
            "billing_accounts[0].lines[0]",
        ),
    ],
)
def test_values_that_contradict_each_other_are_refused(
    path: tuple[Any, ...], value: Any, code: str, where: str
) -> None:
    error = refuse(encode(changed(*path, to=value)))
    assert (error.code, error.where) == (code, where)


@pytest.mark.parametrize("status", ["no_export", "no_data", "denied", "not_asked", "error"])
def test_only_a_bill_that_was_read_has_content(status: str) -> None:
    accept(changed(*ACCOUNT, to=without_cost(status, "b1")))
    for name, value in billing_account(notes=["small_costs_merged"]).items():
        if name not in ("key", "status"):
            account = without_cost(status, "b1") | {name: value}
            error = refuse(encode(changed(*ACCOUNT, to=account)))
            assert (error.code, error.where) == ("inconsistent", "billing_accounts[0]")


# ---------------------------------------------------------------------------
# The bill adds up
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["total", "total_usd"])
def test_the_lines_add_up_to_the_total_exactly(field: str) -> None:
    right = Decimal(billing_account()[field])
    for difference in ("0.0000000001", "-0.0000000001", "1"):
        document = changed(*ACCOUNT, field, to=str(right + Decimal(difference)))
        error = refuse(encode(document))
        assert (error.code, error.where) == ("total_differs", f"billing_accounts[0].{field}")


def test_credits_are_part_of_the_total() -> None:
    account = billing_account(lines=[line(amount="10", credits=[credit(amount="-3")])])
    assert account["total"] == "7"
    accept(changed(*ACCOUNT, to=account))
    for wrong in ("10", "13", "-7"):
        assert (
            refuse(encode(changed(*ACCOUNT, to=account | {"total": wrong}))).code == "total_differs"
        )


def test_large_amounts_add_up_without_rounding() -> None:
    lines = [
        loose_line(price_item=item, amount=amount)
        for item, amount in ((CORE, "999999999998.0000000001"), (RAM, "0.0000000001"))
    ]
    result = accept(changed(*ACCOUNT, to=billing_account(lines=lines)))
    assert result.billing_accounts[0].total == Decimal("999999999998.0000000002")


def test_usd_is_in_all_amounts_or_in_none() -> None:
    for path in ((*LINE, "usd"), (*CREDIT, "usd"), (*ACCOUNT, "total_usd")):
        error = refuse(encode(changed(*path, to=None)))
        assert (error.code, error.where) == ("inconsistent", "billing_accounts[0]")
    lines = [line(usd=None, credits=[credit(usd=None)])]
    account = accept(changed(*ACCOUNT, to=billing_account(lines=lines))).billing_accounts[0]
    assert account.total_usd is None
    assert account.lines[0].net_usd is None
    assert account.lines[0].lasting_usd is None
    assert account.warnings == ("no_usd",)


def test_a_bill_in_usd_has_the_same_amounts_twice() -> None:
    def in_usd(usd: str | None, credit_usd: str | None) -> dict[str, Any]:
        lines = [line(amount="7", usd=usd, credits=[credit(amount="-2", usd=credit_usd)])]
        return changed(*ACCOUNT, to=billing_account(currency="USD", lines=lines))

    assert accept(in_usd("7.0", "-2")).billing_accounts[0].total_usd == 5
    # The last one has the right total.
    for usd, credit_usd in ((None, None), ("7", "-1"), ("8", "-2"), ("6", "-1")):
        error = refuse(encode(in_usd(usd, credit_usd)))
        assert (error.code, error.where) == ("inconsistent", "billing_accounts[0]")


def test_a_credit_that_ends_does_not_belong_to_the_price() -> None:
    credits = [
        credit(amount="-10", usd="-1"),
        credit(type="PROMOTION", amount="-50", usd="-5"),
    ]
    account = billing_account(lines=[line(amount="100", usd="10", credits=credits)])
    result = accept(changed(*ACCOUNT, to=account))
    found = result.billing_accounts[0].lines[0]
    assert (found.net, found.net_usd) == (40, 4)
    assert (found.lasting, found.lasting_usd) == (90, 9)
    assert found.one_time == -50
    summary = summarise(result)
    assert summary.cost_by_currency == {"INR": 40}
    assert summary.one_time_credits == {"INR": -50}


# ---------------------------------------------------------------------------
# Private texts, and content in errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (FAKE_GUID, "ID"),
        (f"disk-{FAKE_GUID.upper()}", "disk-ID"),
        (FAKE_BILLING_ACCOUNT, "ID"),
        (f"export_{FAKE_BILLING_ACCOUNT.replace('-', '_')}", "export_ID"),
        ("bill of someone@example.com, 2026", "bill of EMAIL, 2026"),
        ("a.b+c@mail.example.com", "EMAIL"),
        ("m\u00fcller@example.com", "EMAIL"),
        ("info@b\u00fccher.example", "EMAIL"),
        # Hindi, with vowel signs, which are not letters for Python
        (
            "of \u0938\u0902\u092a\u0930\u094d\u0915"
            "@\u0921\u0947\u091f\u093e.\u092d\u093e\u0930\u0924",
            "of EMAIL",
        ),
        ("shop@", "shop@"),
        ("shop@home", "shop@home"),
        ("0101010-F0FFF0-10AB10", "0101010-F0FFF0-10AB10"),
    ],
)
def test_private_values_in_a_text_are_replaced(name: str, expected: str) -> None:
    assert accept(changed("projects", 0, "name", to=name)).projects[0].name == expected


def test_a_reference_still_matches_an_id_with_a_replaced_part() -> None:
    document = changed("servers", 0, "id", to=f"p1/asia-south1-a/vm-{FAKE_GUID}")
    document["billing_accounts"][0] = billing_account(lines=[line(id="p1/asia-south1-a/vm-ID")])
    assert accept(document).servers[0].id == "p1/asia-south1-a/vm-ID"


def test_ids_that_become_equal_by_replacing_are_refused() -> None:
    """The contract asks for unique IDs, so the collector has to keep them apart."""
    disks = [disk(id=f"p1/asia-south1-a/pvc-{end}") for end in (FAKE_GUID, "ID")]
    assert refuse(encode(changed("disks", to=disks))).code == "duplicate_item"


def test_an_error_never_contains_content_from_the_file() -> None:
    marker = "zz-private"
    for path in (
        ("label",),
        ("projects", 0, "key"),
        ("servers", 0, "state"),
        ("servers", 0, "id"),
        ("servers", 0, "licences"),
        ("disks", 0, "attached_to"),
        (*ACCOUNT, "month"),
        (*ACCOUNT, "total"),
        (*LINE, "amount"),
        (*LINE, "id"),
    ):
        assert marker not in repr(refuse(encode(changed(*path, to=marker * 60))))
    for path in (("servers", 0, "id"), (*LINE, "id")):
        unknown = f"p1/{marker}/{marker}"
        assert marker not in repr(refuse(encode(changed(*path, to=unknown))))
    assert marker not in repr(refuse(encode(valid() | {marker: 1})))
    assert marker not in repr(refuse(raw("Production", marker + "\n")))


# ---------------------------------------------------------------------------
# Warnings and summary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "last", "warns"),
    [
        ("2026-11-01T07:00:00Z", "2026-12-01T07:00:00Z", False),
        ("2026-11-02T07:59:59Z", "2026-11-30T08:00:00Z", False),
        ("2026-11-02T08:00:00Z", "2026-12-01T07:00:00Z", True),  # export switched on later
        ("2026-11-01T07:00:00Z", "2026-11-30T07:59:59Z", True),  # still being filled
        (None, None, True),
    ],
)
def test_a_month_without_all_its_days_is_a_warning(
    first: str | None, last: str | None, warns: bool
) -> None:
    account = billing_account(first_usage=first, last_usage=last)
    warnings = accept(changed(*ACCOUNT, to=account)).billing_accounts[0].warnings
    assert warnings == (("month_incomplete",) if warns else ())


def test_the_month_before_january_is_december() -> None:
    document = changed("collected_at", to="2027-01-20T10:00:00Z")
    document["billing_accounts"][0] = billing_account(
        month="2026-12", first_usage="2026-12-01T08:00:00Z", last_usage="2027-01-01T07:00:00Z"
    )
    assert summarise(accept(document)).warnings == {}


@pytest.mark.parametrize(
    ("collected_at", "month"), [("0001-01-05T00:00:00Z", "0000-12"), ("0001-02-05T00:00:00Z", None)]
)
def test_the_first_year_does_not_raise(collected_at: str, month: str | None) -> None:
    document = changed("collected_at", to=collected_at)
    account = billing_account(month=month or "0001-01", first_usage=None, last_usage=None)
    document["billing_accounts"][0] = account
    if month is None:
        assert summarise(accept(document)).month == "0001-01"
    else:
        error = refuse(encode(document))
        assert (error.code, error.where) == ("inconsistent", "billing_accounts[0].month")


def test_the_last_year_does_not_raise() -> None:
    document = changed("collected_at", to="9999-12-31T23:59:59Z")
    document["billing_accounts"][0] = billing_account(
        month="9999-11", first_usage="9999-11-01T08:00:00Z", last_usage="9999-12-01T07:00:00Z"
    )
    assert summarise(accept(document)).warnings == {}


@pytest.mark.parametrize(
    "known",
    ["COMMITTED_USAGE_DISCOUNT", "COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE", "DISCOUNT"]
    + ["FEE_UTILIZATION_OFFSET", "FREE_TIER", "PROMOTION", "RESELLER_MARGIN"]
    + ["SPENDING_BASED_DISCOUNT", "SUBSCRIPTION_BENEFIT", "SUSTAINED_USAGE_DISCOUNT"],
)
def test_a_credit_type_of_google_is_not_a_warning(known: str) -> None:
    account = billing_account(lines=[line(credits=[credit(type=known)])])
    assert accept(changed(*ACCOUNT, to=account)).billing_accounts[0].warnings == ()


def test_a_credit_that_we_do_not_know_is_a_warning() -> None:
    account = billing_account(lines=[line(credits=[credit(type="UNKNOWN")])])
    found = accept(changed(*ACCOUNT, to=account)).billing_accounts[0]
    assert found.warnings == ("unknown_credit",)
    assert found.lines[0].lasting == found.lines[0].net  # taken off: never a higher saving


def test_what_the_collector_could_not_do_is_a_warning() -> None:
    notes = ["late_costs_missing", "small_costs_merged"]
    found = accept(changed(*ACCOUNT, to=billing_account(notes=notes)))
    assert found.billing_accounts[0].warnings == tuple(notes)
    assert summarise(found).warnings == {"b1": tuple(notes)}
    assert accept(changed(*ACCOUNT, to=billing_account())).billing_accounts[0].warnings == ()


@pytest.mark.parametrize(
    "account",
    [
        billing_account(notes=["something"]),
        billing_account(notes=["month_incomplete"]),  # the reader finds that by itself
        billing_account(notes=["late_costs_missing"] * 2),
        billing_account(notes=None),
        billing_account(notes="late_costs_missing"),
        {name: value for name, value in billing_account().items() if name != "notes"},
        without_cost("error", "b1") | {"notes": ["small_costs_merged"]},
        billing_account(
            status="standard_only", lines=[loose_line()], counted=[], notes=["late_costs_missing"]
        ),
    ],
)
def test_strange_notes_are_refused(account: dict[str, Any]) -> None:
    refuse(encode(changed(*ACCOUNT, to=account)))


@pytest.mark.parametrize(("day", "warns"), [("01", True), ("05", True), ("06", False)])
def test_a_month_can_still_change_in_the_first_days_of_the_next(day: str, warns: bool) -> None:
    document = changed("collected_at", to=f"2026-12-{day}T23:59:59Z")
    found = summarise(accept(document)).warnings
    assert found == ({"b1": ("month_not_final",)} if warns else {})


def test_summary_of_the_valid_file() -> None:
    summary = summarise(accept(valid()))
    assert summary.projects == 2
    assert summary.resources == dict.fromkeys(LISTS, 1) | {"disks": 2}
    assert summary.month == "2026-11"
    assert summary.cost_by_currency == {"INR": Decimal("22950.246913578")}
    assert list(summary.cost_by_kind["INR"].items()) == [
        ("usage", Decimal("19635.246913578")),
        ("tax", Decimal(2465)),
        ("commitment_fee", Decimal(850)),
    ]
    assert list(summary.cost_by_service["INR"].items()) == [
        ("Compute Engine", Decimal("20400.246913578")),
        ("", Decimal(2465)),
        ("Support", Decimal(85)),
    ]
    assert summary.one_time_credits == {"INR": 0}
    assert summary.unread == {"p2": ("usage",)}
    assert summary.without_cost == {"b2": "no_export"}
    assert summary.warnings == {}


def test_different_currencies_are_never_added_together() -> None:
    document = valid()
    small = [loose_line(amount="7", usd="7")]
    document["billing_accounts"] = [
        billing_account(),
        billing_account(key="b2", currency="USD", lines=small, counted=[]),
        billing_account(key="b3", lines=small, counted=[]),
    ]
    summary = summarise(accept(document))
    assert summary.cost_by_currency == {"INR": Decimal("22957.246913578"), "USD": Decimal(7)}
    assert summary.without_cost == {}


def test_the_month_comes_from_an_account_with_a_cost() -> None:
    document = valid()
    document["billing_accounts"].reverse()
    assert summarise(accept(document)).month == "2026-11"


def test_missing_cost_stays_missing() -> None:
    summary = summarise(accept(without_bill(valid())))
    assert summary.month is None
    assert summary.cost_by_currency == summary.cost_by_kind == summary.one_time_credits == {}
    assert summary.without_cost == {"b1": "no_export", "b2": "no_export"}


def test_a_server_and_a_disk_with_the_same_id_keep_their_own_costs() -> None:
    lines = [line(amount="1", credits=[]), line(list="disks", amount="2", credits=[])]
    found = accept(changed(*ACCOUNT, to=billing_account(lines=lines))).billing_accounts[0].lines
    assert [(one.list, one.id, one.net) for one in found] == [
        ("servers", SERVER_A, 1),
        ("disks", SERVER_A, 2),
    ]


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def test_the_contract_names_every_field_and_value_of_the_reader() -> None:
    contract = Path(__file__).parents[2] / "docs" / "gcp-inventory-format.md"
    content = contract.read_text(encoding="utf-8")
    names = {name for path in OBJECTS for name in at(valid(), path)}
    names |= gcp_inventory.PARTS | gcp_inventory.KNOWN_CREDITS | set(gcp_inventory.KINDS)
    names |= {*gcp_inventory.WITH_LINES, *gcp_inventory.WITHOUT_LINES}
    names |= {value for name, value in vars(gcp_inventory).items() if name.startswith("WARNING_")}
    assert sorted(name for name in names if f"`{name}`" not in content) == []


# ---------------------------------------------------------------------------
# Never raises, and stays small
# ---------------------------------------------------------------------------

JUNK = (None, True, -1, 0, 1.5, 10**25, "", "x" * 300, "\u202e", "\ud800", [], [[]], {}, {"a": 1})


def test_random_changes_of_the_values_never_raise() -> None:
    rng = random.Random(1)  # noqa: S311
    refused = 0
    for _ in range(4_000):
        document = copy.deepcopy(valid())
        target: Any = document
        while True:
            key = rng.choice(list(target) if isinstance(target, dict) else range(len(target)))
            child = target[key]
            if not isinstance(child, dict | list) or not child or rng.random() < 0.2:
                break
            target = child
        target[key] = rng.choice(JUNK)
        result = parse_gcp_inventory(encode(document))
        if isinstance(result, GcpInventory):
            summarise(result)
        else:
            refused += 1
    assert refused > 2_000


def test_random_changes_of_the_bytes_never_raise() -> None:
    rng = random.Random(2)  # noqa: S311
    original = encode(valid())
    for _ in range(4_000):
        data = bytearray(original)
        for _ in range(rng.randint(1, 4)):
            start = rng.randrange(len(data))
            piece = rng.choice(
                (b"", b"[", b"}", b'"', b"\\", b",", b"\xff", b"NaN", b"9" * 50, rng.randbytes(3))
            )
            data[start : start + rng.randint(0, 5)] = piece
        result = parse_gcp_inventory(bytes(data))
        if isinstance(result, GcpInventory):
            summarise(result)


def compact(document: Any) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()


def large_estate() -> bytes:
    """Realistic names, over ten projects, filled up with the cost of resources."""
    document = valid()

    def ids(kind: str, count: int, location: str) -> Iterator[str]:
        return (f"p{n % 10 + 1}/{location}/{kind}-prod-{n:05}" for n in range(count))

    zone, region = "asia-south1-a", "asia-south1"
    document["servers"] = [server(id=i, name=i, memory=usage()) for i in ids("vm", 5_000, zone)]
    document["disks"] = [
        disk(id=i, attached_to=[i.replace("disk", "vm")]) for i in ids("disk", 8_000, zone)
    ]
    document["sql_instances"] = [sql_instance(id=i) for i in ids("sql", 1_000, region)]
    document["buckets"] = [bucket(id=i) for i in ids("bucket", 1_000, region)]
    document["projects"] = [
        {"key": f"p{n}", "name": f"Project {n}", "billing_account": "b1", "unread": []}
        for n in range(1, 11)
    ]
    items = [f"0CCC-0000-{n:04}" for n in range(12)]
    document["price_items"] = [price_item(id=item) for item in items]
    account = document["billing_accounts"][0]
    account["lines"] = []
    room = gcp_inventory.MAX_BYTES - len(compact(document)) - 100
    billed = (
        line(project=entry["id"].split("/")[0], list=name, id=entry["id"], price_item=item)
        for item in items
        for name in ("servers", "disks", "sql_instances", "buckets")
        for entry in document[name]
    )
    for entry in billed:
        room -= len(compact(entry)) + 1
        if room < 0:
            break
        account["lines"].append(entry)
    with_total(account)
    data = compact(document)
    return data + b" " * (gcp_inventory.MAX_BYTES - len(data))


@pytest.mark.benchmark
def test_the_largest_realistic_file_stays_within_time_and_memory() -> None:
    data = large_estate()
    assert len(data) == gcp_inventory.MAX_BYTES
    assert len(data.rstrip()) > len(data) - 1_000  # full of content, not of spaces
    started = time.process_time()
    result = parse_gcp_inventory(data)
    assert isinstance(result, GcpInventory), result
    summarise(result)
    seconds = time.process_time() - started
    del result
    tracemalloc.start()
    try:
        parse_gcp_inventory(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"largest file: {seconds:.2f} s, peak {peak / 2**20:.0f} MiB")
    assert seconds < 10
    assert peak < 300 * 2**20


@pytest.mark.parametrize(
    "piece", ["a" * 255 + "@", "a@" * 128, "a@a." * 64, "a@a" + ".a" * 126, "\u0915" * 255 + "@"]
)
def test_replacing_e_mail_addresses_takes_linear_time(piece: str) -> None:
    names = [price_item(id=f"0CCC-0000-{n:04}", name=piece) for n in range(9_000)]
    started = time.process_time()
    parse_gcp_inventory(encode(changed("price_items", to=names)))
    assert time.process_time() - started < 5


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(lambda: b"[" + b'{"a":{}},' * 299_000 + b"0]", id="objects"),
        pytest.param(
            lambda: b"{" + b",".join(b'"%d":""' % n for n in range(1_190_000)) + b"}", id="fields"
        ),
        pytest.param(lambda: b'"' + "😀".encode() + b"a" * 20_000_000 + b'"', id="wide text"),
    ],
)
def test_memory_is_bounded_for_a_hostile_file(data: Any) -> None:
    content = data()
    tracemalloc.start()
    try:
        assert isinstance(parse_gcp_inventory(content), GcpInventoryError)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 300 * 2**20
