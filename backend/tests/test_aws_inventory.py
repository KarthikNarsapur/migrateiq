"""The strict reader of the AWS inventory file (docs/aws-inventory-format.md). Made-up data."""

from __future__ import annotations

import copy
import json
import random
import time
import tracemalloc
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from migrateiq.core import aws_inventory
from migrateiq.core.aws_inventory import (
    AwsInventory,
    AwsInventoryError,
    parse_aws_inventory,
    summarise,
)

SERVER_A = "i-0aaaaaaaaaaaaaaa1"
SERVER_GONE = "i-0aaaaaaaaaaaaaaa9"
DISK_A = "vol-0bbbbbbbbbbbbbbb1"
FAKE_ACCOUNT = "1" * 12  # not a real account


def usage(**changes: Any) -> dict[str, Any]:
    return {"hours": 336, "average": 4.5, "p95": 20, "maximum": 61.25} | changes


def server(**changes: Any) -> dict[str, Any]:
    return {
        "id": SERVER_A,
        "name": "shop-web",
        "region": "ap-south-1",
        "state": "running",
        "type": "t2.medium",
        "platform": "Linux/UNIX",
        "operation": "RunInstances",
        "tenancy": "default",
        "lifecycle": "on-demand",
        "launched_at": "2025-03-01T08:30:00Z",
        "cpu": usage(),
        "memory": None,
    } | changes


def disk(**changes: Any) -> dict[str, Any]:
    return {
        "id": DISK_A,
        "region": "ap-south-1",
        "type": "gp2",
        "size_gib": 100,
        "iops": 300,
        "throughput_mibps": None,
        "state": "in-use",
        "created_at": "2025-02-01T08:30:00Z",
        "attached_to": [SERVER_A],
    } | changes


def database(**changes: Any) -> dict[str, Any]:
    return {
        "id": "orders",
        "kind": "instance",
        "cluster_id": None,
        "region": "ap-south-1",
        "engine": "mysql",
        "engine_version": "8.0.40",
        "status": "available",
        "class": "db.t3.medium",
        "multi_az": False,
        "licence": "general-public-license",
        "storage_type": "gp3",
        "storage_gib": 50,
        "iops": 3000,
        "throughput_mibps": 125,
        "created_at": "2025-02-02T08:30:00Z",
        "cpu": usage(),
    } | changes


def bucket(**changes: Any) -> dict[str, Any]:
    return {
        "name": "shop-images",
        "region": None,
        "storage": [{"class": "StandardStorage", "size_bytes": 5_000_000_000_000}],
        "objects": 1200,
    } | changes


def commitment(**changes: Any) -> dict[str, Any]:
    return {
        "kind": "savings_plan",
        "region": None,
        "description": "Compute",
        "product": None,
        "count": None,
        "hourly_commitment": "0.05",
        "payment": "No Upfront",
        "ends_at": "2027-06-01T00:00:00Z",
    } | changes


def line(**changes: Any) -> dict[str, Any]:
    return {
        "region": "ap-south-1",
        "service": "Compute",
        "usage_type": "APS3-BoxUsage:t2.medium",
        "amortized": "30.10",
        "net_amortized": "27.00",
        "usage": "744",
    } | changes


def payment(**changes: Any) -> dict[str, Any]:
    return {
        "region": "ap-south-1",
        "usage_type": "APS3-BoxUsage:t2.medium",
        "operation": "RunInstances",
        "purchase": "On Demand Instances",
        "amortized": "30.10",
        "usage": "744",
    } | changes


def network() -> dict[str, Any]:
    """The lists that came with version 3."""
    created = {"region": "ap-south-1", "created_at": "2025-03-01T08:30:00Z"}
    return {
        "load_balancers": [
            {
                "name": "web",
                "type": "application",
                "internet_facing": True,
                "state": "active",
                "traffic": {"hours": 336, "bytes": 5_000_000},
                **created,
            }
        ],
        "nat_gateways": [
            {
                "id": "nat-0ccccccccccccccc1",
                "public": True,
                "regional": False,
                "state": "available",
                "traffic": None,
                **created,
            }
        ],
        "addresses": [
            {
                "id": "eipalloc-0ddddddddddddddd1",
                "region": "ap-south-1",
                "attached": True,
                "server": SERVER_A,
            }
        ],
        "snapshots": [
            {
                "region": "ap-south-1",
                "count": 9,
                "unused_count": 1,
                "unused_disk_gib": 100,
                "unused": [
                    {
                        "id": "snap-0eeeeeeeeeeeeeee1",
                        "disk_gib": 100,
                        "full_bytes": None,
                        "archived": False,
                        "started_at": "2025-03-01T08:30:00Z",
                    }
                ],
            }
        ],
        "file_systems": [
            {
                "id": "fs-0fffffffffffffff1",
                "name": "shared",
                "one_zone": False,
                "standard_bytes": 1000,
                "infrequent_bytes": 0,
                "archive_bytes": 0,
                "throughput_mode": "elastic",
                "provisioned_mibps": None,
                **created,
            }
        ],
    }


def valid() -> dict[str, Any]:
    return {
        "format": "migrateiq-aws-inventory",
        "version": 3,
        **network(),
        "collector_version": "1.2.0",
        "label": "Shop production",
        "collected_at": "2026-12-22T10:00:00Z",
        "regions": [
            {"region": "ap-south-1", "unread": []},
            {"region": "us-east-1", "unread": ["memory", "databases"]},
        ],
        "servers": [server()],
        "disks": [disk()],
        "databases": [database()],
        "buckets": [bucket()],
        "commitments": [commitment()],
        "cost": {
            "status": "available",
            "month": "2026-11",
            "currency": "USD",
            "lines": [
                line(),
                line(
                    service="Storage",
                    usage_type="APS3-TimedStorage",
                    amortized="9.3049",
                    net_amortized="9.0",
                    usage="400.5",
                ),
                line(
                    region="global",
                    service="Storage",
                    usage_type="Requests",
                    amortized="0.0000000001",
                    net_amortized="0",
                    usage="1",
                ),
            ],
            "adjustments": [
                {"type": "Credit", "amount": "-13.18"},
                {"type": "Tax", "amount": "5.40"},
                {"type": "Credit", "amount": "-1.02"},
            ],
            "servers_by_payment": [payment()],
        },
    }


def without_cost(status: str = "denied") -> dict[str, Any]:
    return {
        "status": status,
        "month": None,
        "currency": None,
        "lines": [],
        "adjustments": [],
        "servers_by_payment": [],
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


def accept(document: Any) -> AwsInventory:
    result = parse_aws_inventory(encode(document))
    assert isinstance(result, AwsInventory), result
    return result


def refuse(data: Any) -> AwsInventoryError:
    result = parse_aws_inventory(data)
    assert isinstance(result, AwsInventoryError)
    assert result.message == aws_inventory._MESSAGES[result.code]
    return result


# ---------------------------------------------------------------------------
# Accepted
# ---------------------------------------------------------------------------


def test_a_valid_file_is_read() -> None:
    result = accept(valid())
    assert result.collected_at == datetime(2026, 12, 22, 10, tzinfo=UTC)
    assert result.servers[0].cpu == aws_inventory.Usage(336, 4.5, 20.0, 61.25)
    assert result.servers[0].memory is None
    assert result.disks[0].attached_to == (SERVER_A,)
    assert result.disks[0].created_at == datetime(2025, 2, 1, 8, 30, tzinfo=UTC)
    assert result.databases[0].created_at == datetime(2025, 2, 2, 8, 30, tzinfo=UTC)
    assert result.databases[0].class_name == "db.t3.medium"
    assert result.buckets[0].storage[0].size_bytes == 5_000_000_000_000
    assert result.commitments[0].hourly_commitment == Decimal("0.05")
    assert result.cost.lines[1].amortized == Decimal("9.3049")
    assert result.cost.warnings == ()
    with pytest.raises(FrozenInstanceError):
        result.label = "x"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("disks", 0, "attached_to"), [SERVER_GONE]),
        (("disks", 0, "attached_to"), []),
        (("servers", 0, "name"), "-old @web = 1+1"),
        (("servers", 0, "id"), "i-0a1b2c3d"),
        (("servers", 0, "cpu", "average"), 4.5e-05),
        (("servers", 0, "cpu"), usage(average=5.0000000001, p95=5, maximum=5)),
        (("regions", 0, "region"), "ap-south-1"),
        (("cost", "lines", 0, "amortized"), "-999999999999.9999999999"),
        (("cost", "lines", 0, "region"), "NoRegion"),
        (("databases", 0), database(kind="cluster", cpu=None, **{"class": None})),
        (("servers",), []),
        (("servers", 0, "name"), "icon \uf8ff"),
        (("servers", 0, "name"), "new emoji \U0001fae9"),
        (("servers", 0, "cpu"), usage(average=100, p95=100, maximum=100)),
        (("disks", 0, "size_gib"), 65_536),
        (("databases", 0, "storage_gib"), 65_536),
        (("buckets", 0, "objects"), 0),
        (("buckets", 0, "storage"), [{"class": "StandardStorage", "size_bytes": 0}] * 50),
        (("cost", "lines", 0, "net_amortized"), "-0.5"),
        (("commitments", 0, "ends_at"), None),
        (("commitments", 0, "ends_at"), "2026-12-22T10:00:01Z"),
        (("commitments", 0), commitment(kind="reserved_server", hourly_commitment=None, count=2)),
        (("buckets",), [bucket(), bucket()]),
    ],
)
def test_legitimate_values_are_accepted(path: tuple[Any, ...], value: Any) -> None:
    accept(changed(*path, to=value))


def version_2() -> dict[str, Any]:
    document = valid() | {"version": 2}
    for name in network():
        del document[name]
    return document


def version_1() -> dict[str, Any]:
    document = version_2() | {"version": 1}
    del document["disks"][0]["created_at"], document["databases"][0]["created_at"]
    return document


def test_a_file_of_version_1_has_no_creation_dates_and_is_still_read() -> None:
    old, new = accept(version_1()), accept(version_2())
    assert (old.disks[0].created_at, old.databases[0].created_at) == (None, None)
    assert old.servers == new.servers and old.cost == new.cost
    unknown = version_2()
    unknown["disks"][0]["created_at"] = unknown["databases"][0]["created_at"] = None
    assert replace(accept(unknown), version=1) == old


def test_a_file_of_version_2_says_nothing_about_the_newer_services() -> None:
    old, new = accept(version_2()), accept(valid())
    assert (old.has_network, new.has_network) == (False, True)
    assert old.load_balancers == old.snapshots == ()
    assert old.servers == new.servers and old.cost == new.cost
    assert summarise(old).network is None  # which is not the same as none
    counts = {"load_balancers": 1, "nat_gateways": 1, "addresses": 1, "snapshots": 9}
    assert summarise(new).network == counts | {"file_systems": 1}


@pytest.mark.parametrize("name", list(network()))
def test_the_newer_lists_are_in_version_3_only(name: str) -> None:
    new = valid()
    del new[name]
    assert refuse(encode(new)).code == "missing_field"
    assert refuse(encode(version_2() | {name: []})).code == "unknown_field"


@pytest.mark.parametrize("part", sorted(aws_inventory.MORE_PARTS))
def test_the_newer_parts_are_in_version_3_only(part: str) -> None:
    accept(changed("regions", 0, "unread", to=[part]))
    old = version_2()
    old["regions"][0]["unread"] = [part]
    assert refuse(encode(old)).code == "invalid_value"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("load_balancers", 0, "type"), "other"),
        (("load_balancers", 0, "name"), ""),
        (("load_balancers", 0, "name"), "x" * 65),
        (("load_balancers", 0, "traffic", "hours"), 337),
        (("load_balancers", 0, "traffic", "bytes"), -1),
        (("load_balancers", 0, "traffic", "bytes"), 1.5),
        (("load_balancers", 0, "created_at"), None),
        (("nat_gateways", 0, "id"), "nat-1"),
        (("nat_gateways", 0, "state"), "deleted"),
        (("nat_gateways", 0, "public"), "yes"),
        (("addresses", 0, "id"), "203.0.113.7"),
        (("addresses", 0, "server"), "web"),
        (("addresses", 0, "attached"), False),  # but on a server
        (("snapshots", 0, "unused_count"), 2),  # but one is named
        (("snapshots", 0, "count"), 0),
        (("snapshots", 0, "unused_disk_gib"), 99),
        (("snapshots", 0, "unused", 0, "disk_gib"), 0),
        (("file_systems", 0, "id"), "fs-x"),
        (("file_systems", 0, "throughput_mode"), "fast"),
        (("file_systems", 0, "standard_bytes"), -1),
        (("file_systems", 0, "provisioned_mibps"), -1),
        (("file_systems", 0, "region"), "eu-west-1"),  # not in the list of Regions
    ],
)
def test_wrong_values_in_the_newer_lists_are_refused(path: tuple[Any, ...], value: Any) -> None:
    error = refuse(encode(changed(*path, to=value)))
    assert error.where is not None and error.where.startswith(path[0])


@pytest.mark.parametrize("name", list(network()))
def test_the_newer_lists_have_no_repeats_and_no_other_fields(name: str) -> None:
    twice = valid()
    twice[name] = twice[name] * 2
    refuse(encode(twice))
    more = valid()
    more[name][0]["ip"] = "203.0.113.7"
    assert refuse(encode(more)).code == "unknown_field"


def test_a_snapshot_is_named_once() -> None:
    document = valid()
    one = document["snapshots"][0]
    one |= {"unused": one["unused"] * 2, "unused_count": 2, "unused_disk_gib": 200}
    refuse(encode(document))


@pytest.mark.parametrize("name", ["disks", "databases"])
def test_each_version_has_exactly_its_own_fields(name: str) -> None:
    new = valid()
    del new[name][0]["created_at"]
    assert (refuse(encode(new)).code, refuse(encode(new)).where) == ("missing_field", f"{name}[0]")
    old = version_1()
    old[name][0]["created_at"] = None
    assert (refuse(encode(old)).code, refuse(encode(old)).where) == ("unknown_field", f"{name}[0]")
    error = refuse(encode(changed(name, 0, "created_at", to="yesterday")))
    assert (error.code, error.where) == ("invalid_value", f"{name}[0].created_at")


@pytest.mark.parametrize("name", ["", "  "])
def test_an_empty_name_tag_is_no_name(name: str) -> None:
    assert accept(changed("servers", 0, "name", to=name)).servers[0].name is None


def test_text_is_trimmed_and_normalised_as_in_the_server_inventory() -> None:
    assert accept(changed("servers", 0, "name", to=" cafe\u0301 ")).servers[0].name == "caf\u00e9"


def test_an_instance_and_a_cluster_may_share_an_identifier() -> None:
    cluster = database(kind="cluster", cpu=None, **{"class": None})
    accept(changed("databases", to=[database(), cluster]))


@pytest.mark.parametrize(
    ("name", "build"), [("servers", server), ("disks", disk), ("databases", database)]
)
def test_the_same_id_may_appear_in_two_regions(name: str, build: Any) -> None:
    accept(changed(name, to=[build(), build(region="us-east-1")]))


@pytest.mark.parametrize(
    ("collected_at", "month", "accepted"),
    [
        ("2026-12-01T00:00:00Z", "2026-11", True),
        ("2026-12-31T23:59:59Z", "2026-11", True),
        ("2027-01-01T00:00:00Z", "2026-12", True),
        ("2027-01-31T23:59:59Z", "2026-11", False),
        ("2027-01-15T00:00:00Z", "2027-01", False),
        ("2027-01-15T00:00:00Z", "2027-12", False),
        ("2026-12-22T10:00:00Z", "2026-10", False),
        ("2026-12-22T10:00:00Z", "2025-11", False),
        ("2026-12-22T10:00:00Z", "2019-01", False),
        ("2026-12-22T10:00:00Z", "0000-01", False),
        ("0001-01-01T00:00:00Z", "2026-11", False),
    ],
)
def test_the_cost_month_is_the_last_full_month(
    collected_at: str, month: str, accepted: bool
) -> None:
    document = changed("cost", "month", to=month) | {"collected_at": collected_at}
    if accepted:
        assert accept(document).cost.month == month
    else:
        error = refuse(encode(document))
        assert (error.code, error.where) == ("inconsistent", "cost.month")


# ---------------------------------------------------------------------------
# Refused before or while decoding
# ---------------------------------------------------------------------------


def raw(old: str, new: str) -> bytes:
    text = json.dumps(valid())
    assert old in text
    return text.replace(old, new, 1).encode()


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (None, "invalid_input"),
        ("{}", "invalid_input"),
        (b"", "empty_file"),
        (b" " * (aws_inventory.MAX_BYTES + 1), "file_too_large"),
        (b"\xff\xfe{}", "invalid_encoding"),
        (b'"\xed\xa0\x80"', "invalid_encoding"),
        (b"\xef\xbb\xbf" + encode(valid()), "malformed_json"),
        (b"{", "malformed_json"),
        (encode(valid()) + b"{}", "malformed_json"),
        (b"[" * 6 + b"]" * 6, "too_complex"),
        (b"[" * 5_000_000, "too_complex"),
        (b'{"a":' * 1_000_000, "too_complex"),
        (b"]" * 5_000_000, "too_complex"),
        (b"[" + b"[]," * 400_000 + b"0]", "too_complex"),
        (b"[" + b"0," * 700_000 + b"0]", "too_complex"),
        (b"[]", "not_an_inventory"),
        (b"null", "not_an_inventory"),
        (b"{}", "not_an_inventory"),
        (raw('"format": "migrateiq-aws-inventory"', '"format": []'), "not_an_inventory"),
        (raw('"version": 3', '"version": 4'), "unsupported_version"),
        (raw('"version": 3', '"version": true'), "unsupported_version"),
        (raw('"version": 3', '"version": 3.0'), "unsupported_version"),
        (raw('"version": 3', '"version": 3, "version": 3'), "duplicate_field"),
        (raw('"size_gib": 100', '"size_gib": 1, "size_gib": 1'), "duplicate_field"),
        (raw('"size_gib": 100', '"size_gib": NaN'), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": -Infinity'), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": 1e999'), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": ' + "9" * 33), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": ' + "9" * 5_000_000), "invalid_number"),
        (raw('"size_gib": 100', '"size_gib": 0.' + "1" * 5_000_000), "invalid_number"),
        (raw("shop-web", "shop\nweb"), "malformed_json"),
    ],
    ids=lambda value: value if isinstance(value, str) and len(value) < 40 else "data",
)
def test_a_hostile_or_foreign_file_is_refused(data: Any, code: str) -> None:
    assert refuse(data).code == code


@pytest.mark.parametrize("unit", ['"', '\\"', '"\\', "\\", '"",', '"a"', "{", "[]"])
def test_decoding_time_is_bounded_for_repeated_text(unit: str) -> None:
    """Quadratic work in the string scan would take hours here, not seconds."""
    for start in ("", '"'):
        data = (start + unit * (aws_inventory.MAX_BYTES // len(unit) - 1)).encode()
        started = time.process_time()
        refuse(data)
        assert time.process_time() - started < 10


def test_brackets_inside_text_do_not_count_as_nesting() -> None:
    name = '[[[[[[[[{{{{ \\" ,,,, "'
    assert accept(changed("servers", 0, "name", to=name)).servers[0].name == name


# ---------------------------------------------------------------------------
# Refused fields
# ---------------------------------------------------------------------------

OBJECTS = [
    ((), ""),
    (("regions", 0), "regions[0]"),
    (("servers", 0), "servers[0]"),
    (("servers", 0, "cpu"), "servers[0].cpu"),
    (("disks", 0), "disks[0]"),
    (("databases", 0), "databases[0]"),
    (("buckets", 0), "buckets[0]"),
    (("buckets", 0, "storage", 0), "buckets[0].storage[0]"),
    (("commitments", 0), "commitments[0]"),
    (("cost",), "cost"),
    (("cost", "lines", 0), "cost.lines[0]"),
    (("cost", "adjustments", 0), "cost.adjustments[0]"),
    (("cost", "servers_by_payment", 0), "cost.servers_by_payment[0]"),
]


@pytest.mark.parametrize(("path", "where"), OBJECTS, ids=lambda v: v if isinstance(v, str) else "")
def test_every_object_has_exactly_the_fields_of_the_contract(
    path: tuple[Any, ...], where: str
) -> None:
    def target(document: Any) -> Any:
        for step in path:
            document = document[step]
        return document

    document = valid()
    target(document)["secret-name"] = 1
    error = refuse(encode(document))
    assert (error.code, error.where) == ("unknown_field", where)

    for name in target(valid()):
        document = valid()
        del target(document)[name]
        expected = {"format": "not_an_inventory", "version": "unsupported_version"}
        code = "missing_field" if path else expected.get(name, "missing_field")
        assert refuse(encode(document)).code == code

    # No field takes an object or list of the wrong kind, and none raises on one.
    for name in target(valid()):
        for wrong in ({"a": 1}, [[1]], True if name != "multi_az" else 1):
            document = valid()
            target(document)[name] = wrong
            refuse(encode(document))


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        (("collector_version",), "1.0", "invalid_value"),
        (("label",), "", "invalid_value"),
        (("label",), " ", "invalid_value"),
        (("label",), "x" * 65, "text_too_long"),
        (("label",), None, "wrong_type"),
        (("collected_at",), "2026-13-01T00:00:00Z", "invalid_value"),
        (("collected_at",), "2026-12-22T10:00:00+00:00", "invalid_value"),
        (("collected_at",), "2026-12-22", "invalid_value"),
        (("collected_at",), "2026-12-22T10:00:00Z\n", "invalid_value"),
        (("collected_at",), "٢٠٢٦-12-22T10:00:00Z", "invalid_value"),
        (("regions",), [], "invalid_value"),
        (("regions", 1, "region"), "ap-south-1", "duplicate_item"),
        (("regions", 0, "region"), "Mumbai", "invalid_value"),
        (("regions", 0, "unread"), ["servers", "servers"], "duplicate_item"),
        (("regions", 0, "unread"), ["lambda"], "invalid_value"),
        (("servers",), [server(), server()], "duplicate_item"),
        (("servers", 0, "id"), "i-xyz", "invalid_value"),
        (("servers", 0, "name"), "x" * 257, "text_too_long"),
        (("servers", 0, "name"), "a\x00b", "control_characters"),
        (("servers", 0, "name"), "a\tb", "control_characters"),
        (("servers", 0, "name"), "a\u202eb", "control_characters"),
        (("servers", 0, "name"), "a\u200bb", "control_characters"),
        (("servers", 0, "name"), "a\u2028b", "control_characters"),
        (("servers", 0, "name"), "a\ud800b", "control_characters"),
        (("servers", 0, "region"), "eu-west-1", "unknown_region"),
        (("servers", 0, "state"), "terminated", "invalid_value"),
        (("servers", 0, "tenancy"), "Default", "invalid_value"),
        (("servers", 0, "cpu"), usage(hours=0), "out_of_range"),
        (("servers", 0, "cpu"), usage(hours=337), "out_of_range"),
        (("servers", 0, "cpu"), usage(hours=1.0), "wrong_type"),
        (("servers", 0, "cpu"), usage(average=-0.1), "out_of_range"),
        (("servers", 0, "cpu"), usage(maximum=100.1), "out_of_range"),
        (("servers", 0, "cpu"), usage(average=500), "out_of_range"),
        (("servers", 0, "cpu"), usage(p95=500), "out_of_range"),
        (("servers", 0, "cpu"), usage(average=61.27), "inconsistent"),
        (("servers", 0, "cpu"), usage(p95=61.27), "inconsistent"),
        (("servers", 0, "cpu"), usage(average="4.5"), "wrong_type"),
        (("servers", 0, "cpu"), usage(average=70), "inconsistent"),
        (("servers", 0, "cpu"), usage(p95=70), "inconsistent"),
        (("disks",), [disk(), disk()], "duplicate_item"),
        (("disks", 0, "region"), "eu-west-1", "unknown_region"),
        (("disks", 0, "type"), "gp4", "invalid_value"),
        (("disks", 0, "size_gib"), True, "wrong_type"),
        (("disks", 0, "size_gib"), 100.0, "wrong_type"),
        (("disks", 0, "size_gib"), 0, "out_of_range"),
        (("disks", 0, "size_gib"), 10**30, "out_of_range"),
        (("disks", 0, "iops"), -1, "out_of_range"),
        (("disks", 0, "attached_to"), [SERVER_A, SERVER_A], "duplicate_item"),
        (("disks", 0, "attached_to"), [SERVER_A] * 17, "too_many_items"),
        (("databases",), [database(), database()], "duplicate_item"),
        (("databases", 0, "region"), "eu-west-1", "unknown_region"),
        (("databases", 0, "multi_az"), 1, "wrong_type"),
        (("databases", 0, "multi_az"), None, "wrong_type"),
        (("databases", 0, "class"), None, "inconsistent"),
        (("databases", 0, "kind"), "cluster", "inconsistent"),
        (("databases", 0), database(kind="cluster", cpu=None, cluster_id="c"), "inconsistent"),
        (("buckets", 0, "storage"), None, "wrong_type"),
        (("buckets", 0, "storage"), bucket()["storage"] * 51, "too_many_items"),
        (("buckets", 0, "objects"), -1, "out_of_range"),
        (("commitments", 0, "region"), "eu-west-1", "unknown_region"),
        (("commitments", 0, "count"), 0, "out_of_range"),
        (("commitments", 0, "ends_at"), "2026-12-22T10:00:00Z", "inconsistent"),
        (("commitments", 0, "ends_at"), "2025-06-01T00:00:00Z", "inconsistent"),
        (("commitments", 0, "hourly_commitment"), "-1", "out_of_range"),
        (("commitments", 0, "hourly_commitment"), None, "inconsistent"),
        (("commitments", 0, "kind"), "reserved_server", "inconsistent"),
        (("cost", "month"), None, "inconsistent"),
        (("cost", "currency"), None, "inconsistent"),
        (("cost", "currency"), "EUR", "invalid_value"),
        (("cost", "month"), "2026-13", "invalid_value"),
        (("cost", "month"), "2026-12", "inconsistent"),
        (("cost", "status"), "ok", "invalid_value"),
        (("cost", "status"), "denied", "inconsistent"),
        (("cost",), without_cost() | {"month": "2026-11"}, "inconsistent"),
        (("cost",), without_cost() | {"lines": [line()]}, "inconsistent"),
        (
            ("cost",),
            without_cost() | {"adjustments": [{"type": "a", "amount": "1"}]},
            "inconsistent",
        ),
        (("cost",), without_cost() | {"servers_by_payment": [payment()]}, "inconsistent"),
    ],
)
def test_a_wrong_value_is_refused(path: tuple[Any, ...], value: Any, code: str) -> None:
    assert refuse(encode(changed(*path, to=value))).code == code


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (9.3, "wrong_type"),
        (9, "wrong_type"),
        (None, "wrong_type"),
        ("", "invalid_number"),
        ("1e5", "invalid_number"),
        ("NaN", "invalid_number"),
        ("Infinity", "invalid_number"),
        ("+1", "invalid_number"),
        (" 1", "invalid_number"),
        ("1\n", "invalid_number"),
        ("1.", "invalid_number"),
        (".5", "invalid_number"),
        ("1_000", "invalid_number"),
        ("1,000", "invalid_number"),
        ("\u0661", "invalid_number"),
        ("1" * 13, "invalid_number"),
        ("0." + "1" * 11, "invalid_number"),
        ("9" * 1_000_000, "invalid_number"),
    ],
    ids=lambda value: ascii(value)[:20],
)
def test_money_and_usage_are_plain_decimal_strings(value: Any, code: str) -> None:
    for name in ("amortized", "usage"):
        error = refuse(encode(changed("cost", "lines", 1, name, to=value)))
        assert (error.code, error.where) == (code, f"cost.lines[1].{name}")


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        (("regions",), 60),
        (("servers",), 5_000),
        (("disks",), 20_000),
        (("databases",), 2_000),
        (("buckets",), 10_000),
        (("commitments",), 2_000),
        (("cost", "lines"), 20_000),
        (("cost", "adjustments"), 50),
        (("cost", "servers_by_payment"), 5_000),
    ],
)
def test_lists_have_the_limits_of_the_contract(path: tuple[str, ...], limit: int) -> None:
    """At the limit the first entry is reported, one above it the list is."""
    error = refuse(encode(changed(*path, to=[0] * limit)))
    assert (error.code, error.where) == ("wrong_type", ".".join(path) + "[0]")
    error = refuse(encode(changed(*path, to=[0] * (limit + 1))))
    assert (error.code, error.where) == ("too_many_items", ".".join(path))


def test_an_error_never_contains_content_from_the_file() -> None:
    marker = "zz-private"
    for path in (("label",), ("servers", 0, "state"), ("disks", 0, "id"), ("cost", "month")):
        assert marker not in repr(refuse(encode(changed(*path, to=marker * 60))))
    assert marker not in repr(refuse(encode(valid() | {marker: 1})))
    assert marker not in repr(refuse(raw("shop-web", marker + "\n")))


# ---------------------------------------------------------------------------
# Account IDs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (FAKE_ACCOUNT, "ACCOUNT"),
        (f"logs-{FAKE_ACCOUNT}-ap-south-1", "logs-ACCOUNT-ap-south-1"),
        (f"a_{FAKE_ACCOUNT}_{FAKE_ACCOUNT}", "a_ACCOUNT_ACCOUNT"),
        (f"arn:aws:iam::{FAKE_ACCOUNT}:role", "arn:aws:iam::ACCOUNT:role"),
        ("build-" + "1" * 11, "build-" + "1" * 11),
        ("build-" + "1" * 13, "build-" + "1" * 13),
        (f"vol-0a{FAKE_ACCOUNT}bcd", f"vol-0a{FAKE_ACCOUNT}bcd"),
    ],
)
def test_account_ids_are_replaced_in_text(text: str, expected: str) -> None:
    assert accept(changed("servers", 0, "name", to=text)).servers[0].name == expected
    assert accept(changed("buckets", 0, "name", to=text)).buckets[0].name == expected


def test_no_text_field_keeps_an_account_id() -> None:
    text = f"x {FAKE_ACCOUNT}"
    fields = [
        (("label",), text),
        (("servers", 0), server(type=text, platform=text, operation=text)),
        (
            ("databases", 0),
            database(id=text, cluster_id=text, engine=text, engine_version=text, status=text)
            | {"class": text, "licence": text, "storage_type": text},
        ),
        (("buckets", 0, "storage", 0, "class"), text),
        (("commitments", 0), commitment(description=text, product=text, payment=text)),
        (("cost", "lines", 0), line(region=text, service=text, usage_type=text)),
        (("cost", "adjustments", 0, "type"), text),
        (
            ("cost", "servers_by_payment", 0),
            payment(region=text, usage_type=text, operation=text, purchase=text),
        ),
    ]
    for path, value in fields:
        assert FAKE_ACCOUNT not in repr(accept(changed(*path, to=value)))


def test_an_all_digit_resource_id_is_kept() -> None:
    all_digits = "i-" + "1" * 17
    assert accept(changed("servers", 0, "id", to=all_digits)).servers[0].id == all_digits


def test_database_names_that_become_equal_by_replacing_account_ids_are_not_duplicates() -> None:
    databases = [database(id=f"db-{FAKE_ACCOUNT}"), database(id="db-ACCOUNT")]
    assert len(accept(changed("databases", to=databases)).databases) == 2


def test_numbers_of_twelve_digits_are_kept() -> None:
    assert accept(changed("buckets", 0, "objects", to=int(FAKE_ACCOUNT))).buckets[0].objects == int(
        FAKE_ACCOUNT
    )
    result = accept(changed("cost", "lines", 0, "usage", to=FAKE_ACCOUNT))
    assert result.cost.lines[0].usage == Decimal(FAKE_ACCOUNT)


def test_discount_records_do_not_change_the_totals() -> None:
    discount = [{"type": "Enterprise Discount Program Discount", "amount": "-3.10"}]
    summary = summarise(accept(changed("cost", "adjustments", to=discount)))
    assert summary.net_monthly_cost == Decimal("36.00")
    assert summary.monthly_cost == Decimal("39.4049000001")
    assert summary.credits is None


# ---------------------------------------------------------------------------
# Payments against lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payments", "warns"),
    [
        ([], False),
        ([payment(amortized="10"), payment(amortized="20.11", usage="0")], False),  # rounding
        ([payment(amortized="10"), payment(amortized="20.12", usage="0")], True),
        ([payment(usage="744.02")], True),
        ([payment(usage_type="APS3-BoxUsage:m5.large")], True),
        ([payment(region="us-east-1")], True),
    ],
)
def test_payments_above_the_lines_are_a_warning(
    payments: list[dict[str, Any]], warns: bool
) -> None:
    result = accept(changed("cost", "servers_by_payment", to=payments))
    expected = ("servers_by_payment_exceeds_lines",) if warns else ()
    assert result.cost.warnings == summarise(result).warnings == expected


def test_a_negative_line_alone_is_not_a_warning() -> None:
    lines = [line(), line(service="Discount", usage_type="Other", amortized="-5")]
    assert accept(changed("cost", "lines", to=lines)).cost.warnings == ()


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_summary_of_the_valid_file() -> None:
    summary = summarise(accept(valid()))
    counts = (summary.servers, summary.disks, summary.databases, summary.buckets)
    assert (*counts, summary.commitments) == (1, 1, 1, 1, 1)
    assert (summary.month, summary.currency) == ("2026-11", "USD")
    assert summary.monthly_cost == Decimal("39.4049000001")
    assert summary.net_monthly_cost == Decimal("36.00")
    assert summary.credits == Decimal("-14.20")
    assert summary.adjustments == {"Tax": Decimal("5.40"), "Credit": Decimal("-14.20")}
    assert list(summary.cost_by_service.items()) == [
        ("Compute", Decimal("30.10")),
        ("Storage", Decimal("9.3049000001")),
    ]
    assert list(summary.cost_by_region.items()) == [
        ("ap-south-1", Decimal("39.4049")),
        ("global", Decimal("0.0000000001")),
    ]
    assert summary.unread == {"us-east-1": ("memory", "databases")}
    assert summary.incomplete
    assert not summary.without_real_cost


def test_costs_are_listed_highest_first() -> None:
    lines = [
        line(region="a", service="A", amortized="1"),
        line(region="b", service="B", amortized="3"),
        line(region="c", service="C", amortized="2"),
    ]
    summary = summarise(accept(changed("cost", "lines", to=lines)))
    assert list(summary.cost_by_service) == ["B", "C", "A"]
    assert list(summary.cost_by_region) == ["b", "c", "a"]


@pytest.mark.parametrize("status", ["not_enabled", "denied", "no_data", "error"])
def test_missing_cost_stays_missing(status: str) -> None:
    document = valid() | {
        "cost": without_cost(status),
        "regions": [{"region": "ap-south-1", "unread": []}],
    }
    summary = summarise(accept(document))
    assert summary.without_real_cost
    assert not summary.incomplete
    assert (summary.monthly_cost, summary.net_monthly_cost, summary.credits) == (None, None, None)
    assert (summary.month, summary.currency) == (None, None)
    assert summary.adjustments == summary.cost_by_service == summary.cost_by_region == {}


def test_a_net_total_needs_every_line() -> None:
    summary = summarise(accept(changed("cost", "lines", 2, "net_amortized", to=None)))
    assert summary.net_monthly_cost is None
    assert summary.monthly_cost == Decimal("39.4049000001")


def test_no_credit_is_none_and_no_lines_is_no_cost() -> None:
    assert summarise(accept(changed("cost", "adjustments", to=[]))).credits is None
    document = changed("cost", "lines", to=[])
    document["cost"]["servers_by_payment"] = []
    assert summarise(accept(document)).without_real_cost


def test_a_cost_of_zero_is_a_real_cost() -> None:
    document = changed("cost", "lines", to=[line(amortized="0", net_amortized="0")])
    summary = summarise(accept(document))
    assert summary.monthly_cost == summary.net_monthly_cost == 0
    assert not summary.without_real_cost


def test_the_largest_amounts_are_added_exactly() -> None:
    lines = [line(amortized="999999999999.9999999999")] * 20_000
    total = summarise(accept(changed("cost", "lines", to=lines))).monthly_cost
    assert total == Decimal("19999999999999999.9999980000")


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
        result = parse_aws_inventory(encode(document))
        if isinstance(result, AwsInventory):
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
        result = parse_aws_inventory(bytes(data))
        if isinstance(result, AwsInventory):
            summarise(result)


def largest() -> bytes:
    """The main lists at their limits, filled up to 10 MiB with non-ASCII names. All cost lines
    together with all the rest do not fit."""
    document = valid()
    document["servers"] = [
        server(id=f"i-{n:017x}", memory=usage(), name="") for n in range(aws_inventory.MAX_SERVERS)
    ]
    document["disks"] = [disk(id=f"vol-{n:017x}") for n in range(aws_inventory.MAX_DISKS)]
    document["databases"] = [database(id=f"db-{n}") for n in range(aws_inventory.MAX_DATABASES)]
    document["buckets"] = [bucket(name=f"b-{n}") for n in range(aws_inventory.MAX_BUCKETS)]
    document["commitments"] = [commitment()] * aws_inventory.MAX_COMMITMENTS
    document["cost"]["lines"] = [
        line(usage_type=f"u-{n}", service="S") for n in range(aws_inventory.MAX_LINES - 1_000)
    ]

    def size() -> int:
        return len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())

    room = aws_inventory.MAX_BYTES - size()
    assert room > 0
    for item in document["servers"]:
        characters = min(room // 3, 256)
        item["name"] = "ह" * characters
        room -= 3 * characters
    # Spaces are valid JSON and fill the rest.
    text = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    return text.encode() + b" " * (aws_inventory.MAX_BYTES - size())


def test_the_largest_file_stays_within_time_and_memory() -> None:
    data = largest()
    assert len(data) == aws_inventory.MAX_BYTES
    started = time.process_time()
    result = parse_aws_inventory(data)
    assert isinstance(result, AwsInventory), result
    summarise(result)
    seconds = time.process_time() - started
    del result
    print(f"largest file: {seconds:.2f} s")
    assert seconds < 10


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(largest, id="largest valid file"),
        pytest.param(lambda: b"[" + b'{"a":{}},' * 149_000 + b"0]", id="objects"),
        pytest.param(
            lambda: b"{" + b",".join(b'"%d":""' % n for n in range(590_000)) + b"}", id="fields"
        ),
        pytest.param(lambda: b'"' + "😀".encode() + b"a" * 10_000_000 + b'"', id="wide text"),
    ],
)
def test_memory_is_bounded(data: Any) -> None:
    content = data()
    tracemalloc.start()
    try:
        parse_aws_inventory(content)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"peak: {peak / 2**20:.0f} MiB")
    assert peak < 300 * 2**20
