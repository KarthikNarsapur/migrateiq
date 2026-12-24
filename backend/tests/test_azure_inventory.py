"""The strict reader of the Azure inventory file (docs/azure-inventory-format.md). Made-up data."""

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
from typing import Any

import pytest

from migrateiq.core import azure_inventory
from migrateiq.core.azure_inventory import (
    AzureInventory,
    AzureInventoryError,
    parse_azure_inventory,
    summarise,
)

SERVER_A = "s1/shop-rg/web-1"
SERVER_GONE = "s1/shop-rg/web-9"
DATABASE_A = "s1/shop-rg/shop-sql/orders"
POOL_A = "s1/shop-rg/shop-sql/pool"
FAKE_GUID = "01234567-89ab-cdef-0123-456789abcdef"  # not a real subscription


def usage(**changes: Any) -> dict[str, Any]:
    return {"hours": 336, "average": 4.5, "p95": 20, "maximum": 61.25} | changes


def server(**changes: Any) -> dict[str, Any]:
    return {
        "id": SERVER_A,
        "name": "Web-1",
        "region": "centralindia",
        "state": "running",
        "size": "Standard_D4s_v5",
        "vcpus": 4,
        "memory_gib": 16,
        "architecture": "x64",
        "gpus": 0,
        "os": "windows",
        "image": "MicrosoftSQLServer/sql2022-ws2022/standard",
        "licence": "Windows_Server",
        "sql_edition": "Standard",
        "sql_licence": "PAYG",
        "spot": False,
        "scale_set": False,
        "created_at": "2025-03-01T08:30:00Z",
        "cpu": usage(),
        "memory": None,
    } | changes


def scale_set(**changes: Any) -> dict[str, Any]:
    return {
        "id": "s1/shop-rg/workers",
        "name": "workers",
        "region": "centralindia",
        "size": "Standard_D2ps_v5",
        "vcpus": 2,
        "memory_gib": 8,
        "architecture": "arm64",
        "gpus": 0,
        "os": "linux",
        "licence": None,
        "spot": True,
        "count": 3,
    } | changes


def disk(**changes: Any) -> dict[str, Any]:
    return {
        "id": "s1/shop-rg/web-1-os",
        "name": "web-1-os",
        "region": "centralindia",
        "type": "Premium_LRS",
        "size_gib": 128,
        "tier": "P10",
        "iops": 500,
        "throughput_mibps": 100,
        "state": "attached",
        "attached_to": [SERVER_A],
        "created_at": "2025-02-01T08:30:00Z",
    } | changes


def database(**changes: Any) -> dict[str, Any]:
    return {
        "id": DATABASE_A,
        "name": "orders",
        "region": "centralindia",
        "kind": "sql_database",
        "pool_id": None,
        "state": "online",
        "engine_version": "12.0",
        "sku": "GP_Gen5",
        "tier": "GeneralPurpose",
        "capacity": 2,
        "capacity_unit": "vcores",
        "serverless": False,
        "memory_gib": None,
        "storage_gib": 32,
        "iops": None,
        "high_availability": False,
        "replicas": 0,
        "nodes": 1,
        "licence": "LicenseIncluded",
        "created_at": "2025-02-02T08:30:00Z",
    } | changes


def pooled(**changes: Any) -> dict[str, Any]:
    return database(pool_id=POOL_A, capacity=None, capacity_unit=None) | changes


def postgresql(**changes: Any) -> dict[str, Any]:
    own = {"id": "s1/shop-rg/reports", "kind": "postgresql", "memory_gib": 8, "licence": None}
    return database(**own) | changes


def storage_account(**changes: Any) -> dict[str, Any]:
    return {
        "id": "s2/data/shopimages",
        "name": "shopimages",
        "region": "westeurope",
        "kind": "StorageV2",
        "sku": "Standard_LRS",
        "default_tier": "Hot",
        "data_lake": False,
        "blobs": [
            {"tier": "Hot", "size_bytes": 5_000_000_000_000},
            {"tier": "Cool", "size_bytes": 0},
        ],
    } | changes


def line(**changes: Any) -> dict[str, Any]:
    return {
        "service": "Virtual Machines",
        "region_name": "IN Central",
        "amount": "9000.50",
        "usd": "105.10",
    } | changes


def charge(**changes: Any) -> dict[str, Any]:
    own = {"charge": "Usage", "pricing": "OnDemand", "amount": "9100.75", "usd": "106.30"}
    return own | changes


def resource(**changes: Any) -> dict[str, Any]:
    own = {
        "list": "servers",
        "id": SERVER_A,
        "category": "Virtual Machines",
        "amount": "9000.50",
        "usd": "105.10",
    }
    return own | changes


def cost(**changes: Any) -> dict[str, Any]:
    return {
        "status": "available",
        "month": "2026-11",
        "currency": "INR",
        "lines": [
            line(),
            line(service="Storage", amount="100.25", usd="1.20"),
        ],
        "charges": [charge()],
        "resources": [
            resource(),
            resource(list=None, id=None, category="Storage", amount="100.25", usd="1"),
        ],
    } | changes


def without_cost(status: str = "denied") -> dict[str, Any]:
    empty: dict[str, Any] = {"month": None, "currency": None}
    return {"status": status, **empty, "lines": [], "charges": [], "resources": []}


def valid() -> dict[str, Any]:
    return {
        "format": "migrateiq-azure-inventory",
        "version": 1,
        "collector_version": "1.0.0",
        "label": "Shop production",
        "collected_at": "2026-12-22T10:00:00Z",
        "subscriptions": [
            {"key": "s1", "name": "Production", "unread": [], "cost": cost()},
            {"key": "s2", "name": "Data", "unread": ["usage", "cost"], "cost": without_cost()},
        ],
        "servers": [server()],
        "scale_sets": [scale_set()],
        "disks": [disk()],
        "databases": [database(), postgresql()],
        "storage_accounts": [storage_account()],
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


def accept(document: Any) -> AzureInventory:
    result = parse_azure_inventory(encode(document))
    assert isinstance(result, AzureInventory), result
    return result


def refuse(data: Any) -> AzureInventoryError:
    result = parse_azure_inventory(data)
    assert isinstance(result, AzureInventoryError)
    assert result.message == azure_inventory._MESSAGES[result.code]
    return result


COST = ("subscriptions", 0, "cost")


def place(path: tuple[Any, ...]) -> str:
    """("servers", 0, "id") is written as servers[0].id."""
    steps = (f"[{step}]" if isinstance(step, int) else f".{step}" for step in path)
    return "".join(steps).removeprefix(".")


# ---------------------------------------------------------------------------
# Accepted
# ---------------------------------------------------------------------------


def test_a_valid_file_is_read() -> None:
    result = accept(valid())
    assert result.collected_at == datetime(2026, 12, 22, 10, tzinfo=UTC)
    assert [s.key for s in result.subscriptions] == ["s1", "s2"]
    assert result.subscriptions[1].unread == ("usage", "cost")
    assert result.servers[0].cpu == azure_inventory.Usage(336, 4.5, 20.0, 61.25)
    assert result.servers[0].memory is None
    assert result.servers[0].created_at == datetime(2025, 3, 1, 8, 30, tzinfo=UTC)
    assert result.scale_sets[0].count == 3
    assert result.disks[0].attached_to == (SERVER_A,)
    assert result.databases[0].capacity == 2.0
    assert result.storage_accounts[0].blobs is not None
    assert result.storage_accounts[0].blobs[0].size_bytes == 5_000_000_000_000
    assert result.subscriptions[0].cost.lines[0].amount == Decimal("9000.50")
    assert result.subscriptions[0].cost.warnings == ()
    with pytest.raises(FrozenInstanceError):
        result.label = "x"  # type: ignore[misc]


@pytest.mark.parametrize("name", ["-old @web = 1+1", "=cmd|' /C calc'!A0", "+1", "@sum(1)"])
def test_names_that_look_like_a_formula_are_kept_as_they_are(name: str) -> None:
    """An export must escape them (CLAUDE.md rule 6)."""
    assert accept(changed("servers", 0, "name", to=name)).servers[0].name == name


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("disks", 0, "attached_to"), [SERVER_GONE]),
        (("disks", 0, "attached_to"), []),
        (("disks", 0), disk(tier=None, iops=None, throughput_mibps=None, created_at=None)),
        (("servers", 0), server(vcpus=None, memory_gib=None, architecture=None)),
        (("servers", 0), server(image=None, licence=None, sql_edition=None, sql_licence=None)),
        (("servers", 0), server(sql_licence=None, created_at=None, cpu=None)),
        (("servers", 0, "id"), "s1/shop-rg (old)/web_1.é"),
        (("servers", 0, "cpu"), usage(average=5.0000000001, p95=5, maximum=5)),
        (("servers", 0, "cpu"), usage(average=5.01, p95=5.01, maximum=5)),
        (("servers", 0, "name"), "icon \uf8ff"),
        (("servers",), []),
        (("scale_sets", 0, "count"), 0),
        (("databases", 0), pooled()),
        (("databases", 0, "id"), "s1/shop-rg/shop-sql/my orders"),
        (("databases", 0, "id"), "s1/shop-rg/shop-sql/new"),
        (("databases", 0), database(id=POOL_A, kind="sql_pool")),
        (("databases", 0), database(id="s1/shop-rg/mi", kind="sql_managed_instance")),
        (("databases", 0), database(capacity=0.5, capacity_unit="dtus", storage_gib=0)),
        (("databases", 0), database(state=None, engine_version=None, licence=None)),
        (("storage_accounts", 0, "blobs"), None),
        (("storage_accounts", 0, "blobs"), []),
        (("storage_accounts", 0, "default_tier"), None),
        ((*COST, "lines", 0, "amount"), "-999999999999.9999999999"),
        ((*COST, "resources", 0), resource(list="scale_sets", id="s1/shop-rg/workers")),
        ((*COST, "resources", 0), resource(list="disks", id="s1/shop-rg/web-1-os")),
        ((*COST, "resources", 0), resource(list="databases", id=DATABASE_A)),
        (COST, cost(lines=[], charges=[], resources=[])),
        (COST, without_cost("no_data")),
    ],
)
def test_legitimate_values_are_accepted(path: tuple[Any, ...], value: Any) -> None:
    document = changed(*path, to=value)
    if path[0] != "subscriptions":
        document["subscriptions"][0]["cost"]["resources"] = []  # they name a server
    accept(document)


def test_the_same_id_may_be_in_two_lists() -> None:
    """A server and a disk of one resource group can have the same name."""
    accept(changed("disks", 0, "id", to=SERVER_A))


def test_text_is_trimmed_and_normalised() -> None:
    assert accept(changed("servers", 0, "name", to=" cafe\u0301 ")).servers[0].name == "caf\u00e9"


def test_brackets_inside_text_do_not_count_as_nesting() -> None:
    name = '[[[[[[[[{{{{ \\" ,,,, "'
    assert accept(changed("servers", 0, "name", to=name)).servers[0].name == name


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
        (b" " * (azure_inventory.MAX_BYTES + 1), "file_too_large"),
        (b"\xff\xfe{}", "invalid_encoding"),
        (b'"\xed\xa0\x80"', "invalid_encoding"),
        (b"\xef\xbb\xbf" + encode(valid()), "malformed_json"),
        (b"{", "malformed_json"),
        (encode(valid()) + b"{}", "malformed_json"),
        (b"[" * 6 + b"]" * 6, "not_an_inventory"),
        (b"[" * 7 + b"]" * 7, "too_complex"),
        (b"[" * 5_000_000, "too_complex"),
        (b'{"a":' * 1_000_000, "too_complex"),
        (b"]" * 5_000_000, "too_complex"),
        (b"[" + b"[]," * 700_000 + b"0]", "too_complex"),
        (b"[" + b"0," * 1_300_000 + b"0]", "too_complex"),
        (b"[]", "not_an_inventory"),
        (b"null", "not_an_inventory"),
        (b"{}", "not_an_inventory"),
        (raw("migrateiq-azure-inventory", "migrateiq-aws-inventory"), "not_an_inventory"),
        (raw('"version": 1', '"version": 2'), "unsupported_version"),
        (raw('"version": 1', '"version": true'), "unsupported_version"),
        (raw('"version": 1', '"version": 1.0'), "unsupported_version"),
        (raw('"version": 1', '"version": 1, "version": 1'), "duplicate_field"),
        (raw('"size_gib": 128', '"size_gib": 1, "size_gib": 1'), "duplicate_field"),
        (raw('"size_gib": 128', '"size_gib": NaN'), "invalid_number"),
        (raw('"size_gib": 128', '"size_gib": -Infinity'), "invalid_number"),
        (raw('"size_gib": 128', '"size_gib": 1e999'), "invalid_number"),
        (raw('"size_gib": 128', '"size_gib": ' + "9" * 33), "invalid_number"),
        (raw('"size_gib": 128', '"size_gib": ' + "9" * 5_000_000), "invalid_number"),
        (raw("Web-1", "Web\n1"), "malformed_json"),
    ],
    ids=lambda value: value if isinstance(value, str) and len(value) < 40 else "data",
)
def test_a_hostile_or_foreign_file_is_refused(data: Any, code: str) -> None:
    assert refuse(data).code == code


def test_a_file_of_exactly_the_largest_size_is_read() -> None:
    data = encode(valid())
    padded = data + b" " * (azure_inventory.MAX_BYTES - len(data))
    assert isinstance(parse_azure_inventory(padded), AzureInventory)


# ---------------------------------------------------------------------------
# Refused fields
# ---------------------------------------------------------------------------

OBJECTS: list[tuple[Any, ...]] = [
    (),
    ("subscriptions", 0),
    COST,
    (*COST, "lines", 0),
    (*COST, "charges", 0),
    (*COST, "resources", 0),
    ("servers", 0),
    ("servers", 0, "cpu"),
    ("scale_sets", 0),
    ("disks", 0),
    ("databases", 0),
    ("storage_accounts", 0),
    ("storage_accounts", 0, "blobs", 0),
]


def at(document: Any, path: tuple[Any, ...]) -> Any:
    for step in path:
        document = document[step]
    return document


FIELDS = [(path, name) for path in OBJECTS for name in at(valid(), path)]
NULLABLE = {
    "servers": {"vcpus", "memory_gib", "architecture", "image", "licence", "sql_edition"}
    | {"sql_licence", "created_at", "cpu", "memory"},
    "scale_sets": {"vcpus", "memory_gib", "architecture", "licence"},
    "disks": {"tier", "iops", "throughput_mibps", "created_at"},
    "databases": {"pool_id", "state", "engine_version", "capacity", "capacity_unit"}
    | {"memory_gib", "storage_gib", "iops", "licence", "created_at"},
    "storage_accounts": {"default_tier", "blobs"},
    "cost": {"month", "currency"},
    "lines": {"usd"},
    "charges": {"usd"},
    "resources": {"list", "id", "usd"},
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
    # Inside a cost entry an object or a list is already too deep.
    wrong: list[Any] = [] if len(path) == 5 else [{"a": 1}, [1]]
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
        (("label",), "", "invalid_value"),
        (("label",), " ", "invalid_value"),
        (("collected_at",), "2026-13-01T00:00:00Z", "invalid_value"),
        (("collected_at",), "2026-12-22T10:00:00+00:00", "invalid_value"),
        (("subscriptions",), [], "invalid_value"),
        (("subscriptions", 0, "key"), "s0", "invalid_value"),
        (("subscriptions", 0, "key"), "s01", "invalid_value"),
        (("subscriptions", 0, "key"), "s101", "invalid_value"),
        (("subscriptions", 0, "key"), "S1", "invalid_value"),
        (("subscriptions", 0, "key"), FAKE_GUID, "invalid_value"),
        (("subscriptions", 0, "name"), "", "invalid_value"),
        (("subscriptions", 0, "unread"), ["servers", "servers"], "duplicate_item"),
        (("subscriptions", 0, "unread"), ["memory"], "invalid_value"),
        (("servers", 0, "id"), "s1/shop-rg", "invalid_value"),
        (("servers", 0, "id"), "s1/shop-rg/a/b", "invalid_value"),
        (("servers", 0, "id"), "s1//web-1", "invalid_value"),
        (("servers", 0, "id"), "s1/ /web-1", "invalid_value"),
        (("servers", 0, "id"), "/shop-rg/web-1", "invalid_value"),
        (("servers", 0, "id"), "s1/Shop-rg/web-1", "invalid_value"),
        (("servers", 0, "id"), "s1/shop-rg/É", "invalid_value"),
        (("servers", 0, "id"), "s1x/shop-rg/web-1", "invalid_value"),
        (("servers", 0, "id"), f"{FAKE_GUID}/shop-rg/web-1", "invalid_value"),
        (("servers", 0, "name"), "", "invalid_value"),
        (("servers", 0, "name"), "a\x00b", "control_characters"),
        (("servers", 0, "name"), "a\tb", "control_characters"),
        (("servers", 0, "name"), "a\u202eb", "control_characters"),
        (("servers", 0, "name"), "a\u2066b", "control_characters"),
        (("servers", 0, "name"), "a\u200bb", "control_characters"),
        (("servers", 0, "name"), "a\u2028b", "control_characters"),
        (("servers", 0, "name"), "a\ud800b", "control_characters"),
        (("servers", 0, "region"), "", "invalid_value"),
        (("servers", 0, "region"), "Central India", "invalid_value"),
        (("servers", 0, "region"), "CentralIndia", "invalid_value"),
        (("servers", 0, "region"), "central\u0661", "invalid_value"),
        (("servers", 0, "state"), "Running", "invalid_value"),
        (("servers", 0, "architecture"), "Arm64", "invalid_value"),
        (("servers", 0, "os"), "Linux", "invalid_value"),
        (("servers", 0, "image"), "publisher/offer", "invalid_value"),
        (("servers", 0, "image"), "publisher//sku", "invalid_value"),
        (("servers", 0, "image"), "a/b/c/d", "invalid_value"),
        (("servers", 0, "sql_licence"), "payg", "invalid_value"),
        (("servers", 0, "vcpus"), 4.0, "wrong_type"),
        (("disks", 0, "type"), "Premium", "invalid_value"),
        (("disks", 0, "size_gib"), 128.0, "wrong_type"),
        (("disks", 0, "size_gib"), 10**30, "out_of_range"),
        (("disks", 0, "state"), "Attached", "invalid_value"),
        (("disks", 0, "attached_to"), [SERVER_A, SERVER_A], "duplicate_item"),
        (("disks", 0, "attached_to"), ["web-1"], "invalid_value"),
        (("databases", 0, "kind"), "mariadb", "invalid_value"),
        (("databases", 0, "state"), "Online", "invalid_value"),
        (("databases", 0, "capacity_unit"), "vCores", "invalid_value"),
        (("databases", 0, "licence"), "payg", "invalid_value"),
        (("databases", 0, "pool_id"), "s1/shop-rg/pool", "invalid_value"),
        (("databases", 0, "replicas"), 1.0, "wrong_type"),
        ((*COST, "status"), "not_enabled", "invalid_value"),
        ((*COST, "month"), "2026-13", "invalid_value"),
        ((*COST, "currency"), "inr", "invalid_value"),
        ((*COST, "currency"), "RUPEE", "invalid_value"),
        ((*COST, "lines", 0, "service"), "", "invalid_value"),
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
    for name in ("lines", "charges", "resources"):
        for field in ("amount", "usd"):
            path = (*COST, name, 0, field)
            error = refuse(encode(changed(*path, to=value)))
            assert (error.code, error.where) == ("invalid_number", place(path))


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        (("subscriptions",), 100),
        (("subscriptions", 0, "unread"), 8),
        (("servers",), 5_000),
        (("scale_sets",), 2_000),
        (("disks",), 20_000),
        (("disks", 0, "attached_to"), 16),
        (("databases",), 5_000),
        (("storage_accounts",), 5_000),
        (("storage_accounts", 0, "blobs"), 20),
        ((*COST, "lines"), 5_000),
        ((*COST, "charges"), 200),
        ((*COST, "resources"), 50_000),
    ],
)
def test_lists_have_the_limits_of_the_contract(path: tuple[Any, ...], limit: int) -> None:
    """At the limit the first entry is reported, one above it the list is."""
    error = refuse(encode(changed(*path, to=[0] * limit)))
    assert (error.code, error.where) == ("wrong_type", place(path) + "[0]")
    error = refuse(encode(changed(*path, to=[0] * (limit + 1))))
    assert (error.code, error.where) == ("too_many_items", place(path))


@pytest.mark.parametrize(
    ("path", "low", "high"),
    [
        (("servers", 0, "vcpus"), 1, 10_000),
        (("servers", 0, "memory_gib"), None, 100_000),
        (("servers", 0, "gpus"), 0, 100),
        (("servers", 0, "cpu", "hours"), 1, 336),
        (("servers", 0, "cpu", "maximum"), None, 100),
        (("scale_sets", 0, "vcpus"), 1, 10_000),
        (("scale_sets", 0, "memory_gib"), None, 100_000),
        (("scale_sets", 0, "gpus"), 0, 100),
        (("scale_sets", 0, "count"), 0, 10_000),
        (("disks", 0, "size_gib"), 1, 1_000_000),
        (("disks", 0, "iops"), 0, 10_000_000),
        (("disks", 0, "throughput_mibps"), 0, 10_000_000),
        (("databases", 0, "capacity"), None, 1_000_000),
        (("databases", 1, "memory_gib"), None, 100_000),
        (("databases", 0, "storage_gib"), 0, 1_000_000),
        (("databases", 0, "iops"), 0, 10_000_000),
        (("databases", 0, "replicas"), 0, 100),
        (("storage_accounts", 0, "blobs", 0, "size_bytes"), 0, 10**18),
    ],
)
def test_numbers_have_the_limits_of_the_contract(
    path: tuple[Any, ...], low: int | None, high: int
) -> None:
    accept(changed(*path, to=high))
    outside = [high + 1, -1]
    if low is not None:
        accept(changed(*path, to=low))
        outside.append(low - 1)
    for value in outside:
        error = refuse(encode(changed(*path, to=value)))
        assert (error.code, error.where) == ("out_of_range", place(path))


@pytest.mark.parametrize(
    "path",
    [
        ("servers", 0, "memory_gib"),
        ("scale_sets", 0, "memory_gib"),
        ("databases", 0, "capacity"),
        ("databases", 1, "memory_gib"),
    ],
)
def test_sizes_are_above_zero(path: tuple[Any, ...]) -> None:
    accept(changed(*path, to=0.25))
    for zero in (0, 0.0, -0.0):
        assert refuse(encode(changed(*path, to=zero))).code == "out_of_range"


@pytest.mark.parametrize("name", ["average", "p95", "maximum"])
def test_usage_is_a_percentage(name: str) -> None:
    accept(changed("servers", 0, "cpu", to=usage(average=100, p95=100, maximum=100)))
    accept(changed("servers", 0, "cpu", to=usage(average=0, p95=0, maximum=0)))
    for value in (-0.1, 100.1):
        assert refuse(encode(changed("servers", 0, "cpu", name, to=value))).code == "out_of_range"


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        (("label",), 64),
        (("subscriptions", 0, "name"), 64),
        (("servers", 0, "name"), 256),
        (("servers", 0, "size"), 64),
        (("servers", 0, "licence"), 64),
        (("servers", 0, "sql_edition"), 64),
        (("scale_sets", 0, "name"), 256),
        (("disks", 0, "tier"), 64),
        (("disks", 0, "state"), 64),
        (("databases", 0, "state"), 64),
        (("databases", 0, "engine_version"), 64),
        (("databases", 0, "sku"), 64),
        (("databases", 0, "tier"), 64),
        (("storage_accounts", 0, "kind"), 64),
        (("storage_accounts", 0, "sku"), 64),
        (("storage_accounts", 0, "default_tier"), 64),
        (("storage_accounts", 0, "blobs", 0, "tier"), 64),
        ((*COST, "lines", 0, "service"), 256),
        ((*COST, "lines", 0, "region_name"), 256),
        ((*COST, "charges", 0, "charge"), 64),
        ((*COST, "charges", 0, "pricing"), 64),
        ((*COST, "resources", 0, "category"), 256),
    ],
)
def test_texts_have_the_limits_of_the_contract(path: tuple[Any, ...], limit: int) -> None:
    accept(changed(*path, to="x" * limit))
    error = refuse(encode(changed(*path, to="x" * (limit + 1))))
    assert (error.code, error.where) == ("text_too_long", place(path))


def test_ids_images_and_regions_have_limits() -> None:
    for path, start, limit, code in (
        (("servers", 0, "id"), "s1/rg/", 400, "text_too_long"),
        (("servers", 0, "image"), "a/b/", 256, "text_too_long"),
        (("servers", 0, "region"), "", 32, "invalid_value"),
    ):
        document = changed(*path, to=start + "x" * (limit - len(start)))
        document["subscriptions"][0]["cost"]["resources"] = []
        accept(document)
        assert (
            refuse(encode(changed(*path, to=start + "x" * (limit + 1 - len(start))))).code == code
        )


def test_a_hundred_subscriptions_are_read() -> None:
    more = [
        {"key": f"s{n}", "name": "Same name", "unread": [], "cost": without_cost("no_data")}
        for n in range(1, 101)
    ]
    document = changed("subscriptions", to=more)
    assert summarise(accept(document)).subscriptions == 100


# ---------------------------------------------------------------------------
# Consistency
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "value", "code", "where"),
    [
        (("subscriptions", 1, "key"), "s1", "duplicate_item", "subscriptions[1]"),
        (("servers",), [server(), server()], "duplicate_item", "servers[1]"),
        (("scale_sets",), [scale_set(), scale_set()], "duplicate_item", "scale_sets[1]"),
        (("disks",), [disk(), disk()], "duplicate_item", "disks[1]"),
        (("databases",), [database(), database()], "duplicate_item", "databases[1]"),
        (
            ("storage_accounts",),
            [storage_account(), storage_account()],
            "duplicate_item",
            "storage_accounts[1]",
        ),
        (
            ("storage_accounts", 0, "blobs"),
            [{"tier": "Hot", "size_bytes": 1}, {"tier": "Hot", "size_bytes": 2}],
            "duplicate_item",
            "storage_accounts[0].blobs[1]",
        ),
        (("servers", 0, "id"), "s3/rg/a", "unknown_subscription", "servers[0].id"),
        (("scale_sets", 0, "id"), "s3/rg/a", "unknown_subscription", "scale_sets[0].id"),
        (("disks", 0, "id"), "s3/rg/a", "unknown_subscription", "disks[0].id"),
        (
            ("disks", 0, "attached_to"),
            [SERVER_A, "s3/rg/a"],
            "unknown_subscription",
            "disks[0].attached_to[1]",
        ),
        (("databases", 0, "id"), "s3/rg/a/b", "unknown_subscription", "databases[0].id"),
        (
            ("storage_accounts", 0, "id"),
            "s3/rg/a",
            "unknown_subscription",
            "storage_accounts[0].id",
        ),
        (("servers", 0), server(vcpus=None), "inconsistent", "servers[0]"),
        (("servers", 0), server(memory_gib=None), "inconsistent", "servers[0]"),
        (("scale_sets", 0), scale_set(vcpus=None), "inconsistent", "scale_sets[0]"),
        (("scale_sets", 0), scale_set(memory_gib=None), "inconsistent", "scale_sets[0]"),
        (("servers", 0), server(sql_edition=None), "inconsistent", "servers[0]"),
        (("servers", 0, "cpu"), usage(average=61.27), "inconsistent", "servers[0].cpu"),
        (("servers", 0, "memory"), usage(p95=61.27), "inconsistent", "servers[0].memory"),
        (("databases", 0), database(capacity=None), "inconsistent", "databases[0]"),
        (("databases", 0), database(capacity_unit=None), "inconsistent", "databases[0]"),
        (("databases", 0), database(pool_id=POOL_A), "inconsistent", "databases[0]"),
        (("databases", 0), pooled(pool_id="s2/rg/sql/pool"), "inconsistent", "databases[0]"),
        (("databases", 0), pooled(pool_id="s3/rg/sql/pool"), "inconsistent", "databases[0]"),
        (("databases", 0), pooled(id=POOL_A, kind="sql_pool"), "inconsistent", "databases[0]"),
        (("databases", 0, "memory_gib"), 8, "inconsistent", "databases[0]"),
        (("databases", 0, "id"), "s1/rg/orders", "inconsistent", "databases[0]"),
        (("databases", 1, "id"), "s1/rg/server/x", "inconsistent", "databases[1]"),
        (("subscriptions", 1, "unread"), [], "inconsistent", "subscriptions[1]"),
        (("subscriptions", 0, "unread"), ["cost"], "inconsistent", "subscriptions[0]"),
        ((*COST, "status"), "no_data", "inconsistent", "subscriptions[0].cost"),
        ((*COST, "month"), None, "inconsistent", "subscriptions[0].cost"),
        ((*COST, "currency"), None, "inconsistent", "subscriptions[0].cost"),
        ((*COST, "month"), "2026-12", "inconsistent", "subscriptions[0].cost.month"),
        ((*COST, "month"), "2026-10", "inconsistent", "subscriptions[0].cost.month"),
        ((*COST, "lines"), [line(), line()], "duplicate_item", "subscriptions[0].cost.lines[1]"),
        (
            (*COST, "charges"),
            [charge(), charge(amount="1")],
            "duplicate_item",
            "subscriptions[0].cost.charges[1]",
        ),
        (
            (*COST, "resources"),
            [resource(list=None, id=None), resource(list=None, id=None)],
            "duplicate_item",
            "subscriptions[0].cost.resources[1]",
        ),
        (
            (*COST, "resources", 0, "id"),
            SERVER_GONE,
            "unknown_resource",
            "subscriptions[0].cost.resources[0].id",
        ),
        (
            (*COST, "resources", 0),
            # in the file, but of the other subscription
            resource(list="storage_accounts", id="s2/data/shopimages"),
            "unknown_resource",
            "subscriptions[0].cost.resources[0].id",
        ),
        (
            (*COST, "resources", 0, "list"),
            "disks",  # the ID is that of a server
            "unknown_resource",
            "subscriptions[0].cost.resources[0].id",
        ),
        (
            (*COST, "resources", 0, "list"),
            None,
            "inconsistent",
            "subscriptions[0].cost.resources[0]",
        ),
        (
            (*COST, "resources", 0, "id"),
            None,
            "inconsistent",
            "subscriptions[0].cost.resources[0]",
        ),
    ],
)
def test_values_that_contradict_each_other_are_refused(
    path: tuple[Any, ...], value: Any, code: str, where: str
) -> None:
    error = refuse(encode(changed(*path, to=value)))
    assert (error.code, error.where) == (code, where)


@pytest.mark.parametrize("status", ["no_data", "denied", "error"])
def test_only_an_available_cost_has_content(status: str) -> None:
    unread = [] if status == "no_data" else ["cost"]
    base = changed("subscriptions", 0, "unread", to=unread)
    base["subscriptions"][0]["cost"] = without_cost(status)
    accept(base)
    for name, value in cost().items():
        if name != "status":
            document = copy.deepcopy(base)
            document["subscriptions"][0]["cost"][name] = value
            error = refuse(encode(document))
            assert (error.code, error.where) == ("inconsistent", "subscriptions[0].cost")


@pytest.mark.parametrize("name", ["lines", "charges", "resources"])
def test_usd_is_in_all_entries_or_in_none(name: str) -> None:
    error = refuse(encode(changed(*COST, name, 0, "usd", to=None)))
    assert (error.code, error.where) == ("inconsistent", "subscriptions[0].cost")
    document = valid()
    for part in ("lines", "charges", "resources"):
        for entry in at(document, (*COST, part)):
            entry["usd"] = None
    assert accept(document).subscriptions[0].cost.lines[0].usd is None


# ---------------------------------------------------------------------------
# GUIDs, and content in errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (FAKE_GUID, "ID"),
        (FAKE_GUID.upper(), "ID"),
        (f"disk-{FAKE_GUID}-{{{FAKE_GUID}}}", "disk-ID-{ID}"),
        (f"a{FAKE_GUID}b", "aIDb"),
        (FAKE_GUID[:-1], FAKE_GUID[:-1]),
    ],
)
def test_a_guid_in_a_text_is_replaced(name: str, expected: str) -> None:
    assert accept(changed("servers", 0, "name", to=name)).servers[0].name == expected


def test_no_text_field_keeps_a_guid() -> None:
    guid = FAKE_GUID
    more = {"service": guid, "region_name": guid}
    fields: list[tuple[tuple[Any, ...], Any]] = [
        (("label",), guid),
        (("subscriptions", 0, "name"), guid),
        (
            ("servers", 0),
            server(name=guid, size=guid, image=f"{guid}/{guid}/{guid}", licence=guid)
            | {"sql_edition": guid},
        ),
        (("scale_sets", 0), scale_set(id=f"s1/{guid}/{guid}", name=guid, size=guid, licence=guid)),
        (
            ("disks", 0),
            disk(id=f"s1/{guid}/{guid}", name=guid, tier=guid, state=guid)
            | {"attached_to": [f"s1/{guid}/{guid}"]},
        ),
        (
            ("databases", 0),
            pooled(id=f"s1/{guid}/{guid}/{guid}", name=guid, pool_id=f"s1/{guid}/{guid}/{guid}")
            | {"state": guid, "engine_version": guid, "sku": guid, "tier": guid},
        ),
        (
            ("storage_accounts", 0),
            storage_account(id=f"s2/{guid}/{guid}", name=guid, kind=guid, sku=guid)
            | {"default_tier": guid, "blobs": [{"tier": guid, "size_bytes": 1}]},
        ),
        ((*COST, "lines", 0), line(**more)),
        ((*COST, "charges", 0), charge(charge=guid, pricing=guid)),
        ((*COST, "resources", 0, "category"), guid),
    ]
    for path, value in fields:
        assert guid not in repr(accept(changed(*path, to=value)))


def test_a_reference_still_matches_an_id_whose_guid_was_replaced() -> None:
    document = changed("servers", 0, "id", to=f"s1/rg-{FAKE_GUID}/web")
    document["subscriptions"][0]["cost"]["resources"][0]["id"] = "s1/rg-ID/web"
    result = accept(document)
    assert result.servers[0].id == result.subscriptions[0].cost.resources[0].id == "s1/rg-ID/web"


def test_ids_that_become_equal_by_replacing_guids_are_refused() -> None:
    """The contract asks for unique IDs, so the collector has to keep them apart."""
    disks = [disk(id=f"s1/rg/pvc-{FAKE_GUID}"), disk(id="s1/rg/pvc-ID")]
    assert refuse(encode(changed("disks", to=disks))).code == "duplicate_item"


def test_an_error_never_contains_content_from_the_file() -> None:
    marker = "zz-private"
    for path in (
        ("label",),
        ("servers", 0, "state"),
        ("servers", 0, "id"),
        ("servers", 0, "image"),
        ("disks", 0, "attached_to"),
        (*COST, "month"),
        (*COST, "lines", 0, "amount"),
        (*COST, "resources", 0, "id"),
    ):
        assert marker not in repr(refuse(encode(changed(*path, to=marker * 60))))
    unknown = f"s9/{marker}/{marker}"
    assert marker not in repr(refuse(encode(changed("servers", 0, "id", to=unknown))))
    unknown = f"s1/{marker}/{marker}"
    assert marker not in repr(refuse(encode(changed(*COST, "resources", 0, "id", to=unknown))))
    assert marker not in repr(refuse(encode(valid() | {marker: 1})))
    assert marker not in repr(refuse(raw("Web-1", marker + "\n")))


# ---------------------------------------------------------------------------
# Warnings and summary
# ---------------------------------------------------------------------------


def with_totals(lines: str, charges: str, resources: str) -> dict[str, Any]:
    own = {
        "lines": [line(amount=lines)],
        "charges": [charge(amount=charges)],
        "resources": [resource(amount=resources)],
    }
    return changed(*COST, to=cost(**own))


@pytest.mark.parametrize(
    ("amounts", "warns"),
    [
        (("1000", "1000", "1000"), False),
        (("1000", "1010", "1000"), False),  # exactly 1 percent
        (("1000", "1010.01", "1000"), True),
        (("1010.01", "1000", "1000"), True),
        (("1000", "1000", "1010.01"), True),
        (("1000", "994", "1005"), True),  # two lists that both are near the third
        (("10", "11", "10"), False),  # exactly 1 unit
        (("10", "11.01", "10"), True),
        (("0", "1.01", "0"), True),
        (("-1000", "-1010.01", "-1000"), True),
        (("-1000", "-1010", "-1000"), False),
        (("-1", "1", "-1"), True),
    ],
)
def test_cost_lists_that_differ_are_a_warning(amounts: tuple[str, str, str], warns: bool) -> None:
    result = accept(with_totals(*amounts))
    expected = ("cost_lists_differ",) if warns else ()
    assert result.subscriptions[0].cost.warnings == expected
    assert summarise(result).warnings == ({"s1": expected} if expected else {})


def test_a_warning_names_its_subscription() -> None:
    document = with_totals("1000", "2000", "1000")
    second = cost(lines=[line()], charges=[], resources=[])
    document["subscriptions"][1] |= {"cost": second, "unread": []}
    differ = ("cost_lists_differ",)
    assert summarise(accept(document)).warnings == {"s1": differ, "s2": differ}


def test_summary_of_the_valid_file() -> None:
    summary = summarise(accept(valid()))
    assert (summary.subscriptions, summary.servers, summary.scale_sets) == (2, 1, 1)
    assert (summary.disks, summary.databases, summary.storage_accounts) == (1, 2, 1)
    assert summary.month == "2026-11"
    assert summary.cost_by_currency == {"INR": Decimal("9100.75")}
    assert list(summary.cost_by_service["INR"].items()) == [
        ("Virtual Machines", Decimal("9000.50")),
        ("Storage", Decimal("100.25")),
    ]
    assert summary.unread == {"s2": ("usage", "cost")}
    assert summary.without_cost == ("s2",)
    assert summary.warnings == {}


def test_different_currencies_are_never_added_together() -> None:
    document = valid()
    euro = cost(currency="EUR", lines=[line(amount="7")], charges=[charge(amount="7")])
    euro["resources"] = [resource(list=None, id=None, amount="7")]
    document["subscriptions"][1] |= {"cost": euro, "unread": []}
    third = {"key": "s3", "name": "More", "unread": []}
    rupee = euro | {"currency": "INR"}
    document["subscriptions"].append(third | {"cost": rupee})
    summary = summarise(accept(document))
    assert summary.cost_by_currency == {"INR": Decimal("9107.75"), "EUR": Decimal("7")}
    assert summary.cost_by_service == {
        "INR": {"Virtual Machines": Decimal("9007.50"), "Storage": Decimal("100.25")},
        "EUR": {"Virtual Machines": Decimal("7")},
    }
    assert summary.without_cost == ()


def test_missing_cost_stays_missing() -> None:
    document = changed(*COST, to=without_cost("no_data"))
    summary = summarise(accept(document))
    assert summary.month is None
    assert summary.cost_by_currency == summary.cost_by_service == {}
    assert summary.without_cost == ("s1", "s2")
    assert "s1" not in summary.unread
    # Available, but without a single line: there is no figure to show either.
    summary = summarise(accept(changed(*COST, to=cost(lines=[], charges=[], resources=[]))))
    assert summary.cost_by_currency == {}
    assert summary.without_cost == ("s1", "s2")


def test_a_cost_of_zero_is_a_real_cost() -> None:
    summary = summarise(accept(with_totals("0", "0", "0")))
    assert summary.cost_by_currency == {"INR": Decimal(0)}
    assert summary.without_cost == ("s2",)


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
        result = parse_azure_inventory(encode(document))
        if isinstance(result, AzureInventory):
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
        result = parse_azure_inventory(bytes(data))
        if isinstance(result, AzureInventory):
            summarise(result)


def compact(document: Any) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()


def large_estate() -> bytes:
    """Realistic names, over ten subscriptions, filled up with the cost of resources."""
    document = valid()
    keys = [f"s{n}" for n in range(1, 11)]

    def ids(kind: str, count: int) -> Iterator[str]:
        return (f"{keys[n % 10]}/rg-prod-{n % 97}/{kind}-prod-{n:05}" for n in range(count))

    document["servers"] = [server(id=i, name=i, memory=usage()) for i in ids("vm", 5_000)]
    document["scale_sets"] = [scale_set(id=i) for i in ids("vmss", 200)]
    document["disks"] = [
        disk(id=i, attached_to=[i.replace("disk", "vm")]) for i in ids("disk", 8_000)
    ]
    document["databases"] = [database(id=f"{i}/orders") for i in ids("sql", 1_000)]
    document["storage_accounts"] = [storage_account(id=i) for i in ids("st", 1_000)]
    billed = [
        (name, item["id"], category)
        for category in (f"Meter category {n}" for n in range(12))
        for name in ("servers", "disks", "databases", "storage_accounts")
        for item in document[name]
    ]
    document["subscriptions"] = [
        {"key": key, "name": f"Subscription {key}", "unread": []}
        | {"cost": cost(lines=[line(region_name=f"Region {n}") for n in range(500)], resources=[])}
        for key in keys
    ]
    room = azure_inventory.MAX_BYTES - len(compact(document))
    for name, resource_id, category in billed:
        entry = resource(list=name, id=resource_id, category=category)
        room -= len(compact(entry)) + 1
        if room < 0:
            break
        owner = int(resource_id.split("/")[0][1:]) - 1
        document["subscriptions"][owner]["cost"]["resources"].append(entry)
    data = compact(document)
    return data + b" " * (azure_inventory.MAX_BYTES - len(data))


@pytest.mark.benchmark
def test_the_largest_realistic_file_stays_within_time_and_memory() -> None:
    data = large_estate()
    assert len(data) == azure_inventory.MAX_BYTES
    assert len(data.rstrip()) > len(data) - 500  # full of content, not of spaces
    started = time.process_time()
    result = parse_azure_inventory(data)
    assert isinstance(result, AzureInventory), result
    summarise(result)
    seconds = time.process_time() - started
    del result
    tracemalloc.start()
    try:
        parse_azure_inventory(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"largest file: {seconds:.2f} s, peak {peak / 2**20:.0f} MiB")
    assert seconds < 10
    assert peak < 300 * 2**20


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
        assert isinstance(parse_azure_inventory(content), AzureInventoryError)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 300 * 2**20


def test_a_server_and_a_disk_with_the_same_id_keep_their_own_costs() -> None:
    document = valid()
    document["disks"][0]["id"] = SERVER_A
    costs = [resource(amount="1"), resource(list="disks", amount="2")]
    document["subscriptions"][0]["cost"]["resources"] = costs
    found = accept(document).subscriptions[0].cost.resources
    assert [(one.list, one.id, one.amount) for one in found] == [
        ("servers", SERVER_A, 1),
        ("disks", SERVER_A, 2),
    ]


DOCUMENTED = [
    *[
        (("disks", 0, "type"), one)
        for one in (
            "Standard_LRS",
            "StandardSSD_LRS",
            "StandardSSD_ZRS",
            "Premium_LRS",
            "Premium_ZRS",
            "PremiumV2_LRS",
            "UltraSSD_LRS",
        )
    ],
    *[(("servers", 0, "state"), one) for one in ("running", "stopped", "deallocated", "other")],
    *[(("servers", 0, "os"), one) for one in ("windows", "linux", "unknown")],
    *[(("servers", 0, "architecture"), one) for one in ("x64", "arm64", None)],
    *[(("servers", 0, "region"), one) for one in ("eastus2", "westus3", "global", "a")],
]


@pytest.mark.parametrize(("path", "value"), DOCUMENTED)
def test_every_documented_value_is_accepted(path: tuple[Any, ...], value: Any) -> None:
    accept(changed(*path, to=value))


@pytest.mark.parametrize("licence", ["PAYG", "AHUB", "DR", None])
def test_every_licence_of_sql_server_is_accepted(licence: str | None) -> None:
    document = valid()
    document["servers"][0] |= {"sql_edition": "unknown", "sql_licence": licence}
    accept(document)


@pytest.mark.parametrize("licence", ["LicenseIncluded", "BasePrice", None])
@pytest.mark.parametrize("kind", ["sql_managed_instance", "postgresql", "mysql"])
def test_every_kind_of_database_server_is_accepted(kind: str, licence: str | None) -> None:
    memory = None if kind == "sql_managed_instance" else 16
    one = database(id="s1/rg/db", kind=kind, pool_id=None, memory_gib=memory, licence=licence)
    document = valid()
    document["databases"].append(one)
    accept(document)


def test_a_disk_can_belong_to_a_scale_set_but_not_to_a_database() -> None:
    accept(changed("disks", 0, "attached_to", to=["s1/shop-rg/workers"]))
    refuse(encode(changed("disks", 0, "attached_to", to=["s1/shop-rg/sql/orders"])))


def test_equal_ids_of_different_kinds_need_a_number() -> None:
    document = valid()
    first, second = "s1/rg/shop-db", "s1/rg/shop-db-2"
    document["databases"] += [
        database(id=first, kind="postgresql", pool_id=None),
        database(id=second, kind="mysql", pool_id=None),
    ]
    accept(document)
    document["databases"][-1]["id"] = first
    assert refuse(encode(document)).code == "duplicate_item"


def test_only_a_postgresql_cluster_has_several_nodes() -> None:
    document = valid()
    document["databases"].append(database(id="s1/rg/db", kind="postgresql", nodes=100))
    accept(document)
    document["databases"][-1]["nodes"] = 101
    refuse(encode(document))
    document["databases"][-1] |= {"nodes": 2, "kind": "mysql"}
    assert refuse(encode(document)).code == "inconsistent"


@pytest.mark.parametrize(("day", "warns"), [("01", True), ("05", True), ("06", False)])
def test_a_month_can_still_change_in_the_first_days_of_the_next(day: str, warns: bool) -> None:
    document = changed("collected_at", to=f"2026-12-{day}T23:59:59Z")
    found = summarise(accept(document)).warnings
    assert ("month_not_final" in found.get("s1", ())) is warns


@pytest.mark.parametrize(
    ("charges", "warns"),
    [
        ([("Usage", "Reservation", "0")], True),
        ([("Usage", "SavingsPlan", "0.99")], True),
        ([("Usage", "Reservation", "1")], False),
        ([("Usage", "OnDemand", "0")], False),
        # A fully used reservation, and one that is used beside a savings plan without a cost.
        ([("Usage", "Reservation", "5000"), ("UnusedReservation", "Reservation", "0")], False),
        ([("Usage", "Reservation", "5000"), ("Usage", "SavingsPlan", "0")], True),
        ([("Refund", "Reservation", "-5000")], False),
    ],
)
def test_commitments_without_a_cost_are_a_warning(
    charges: list[tuple[str, str, str]], warns: bool
) -> None:
    document = valid()
    entry = {"usd": None}
    found = document["subscriptions"][0]["cost"]
    found["lines"] = [one | entry for one in found["lines"]]
    found["resources"] = [one | entry for one in found["resources"]]
    found["charges"] = [
        {"charge": charge, "pricing": pricing, "amount": amount, "usd": None}
        for charge, pricing, amount in charges
    ]
    warnings = accept(document).subscriptions[0].cost.warnings
    assert ("commitments_without_cost" in warnings) is warns
