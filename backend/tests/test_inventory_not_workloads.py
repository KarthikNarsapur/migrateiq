"""Rows every real vCenter export can hold that are not servers to migrate: vSphere's own cluster
VMs (vCLS) and entries vCenter can no longer read. One of them must not reject the whole file,
nothing else may be dropped with them, and what was left out is counted and shown."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.inventory import ParseResult, SkipReason, parse_csv, parse_rvtools_xlsx
from migrateiq.core.price_snapshot import SnapshotPricingProvider, load_snapshot
from migrateiq.core.report import build_reports
from migrateiq.core.sizing import SizingStatus, size_servers
from migrateiq.core.tco import compute_tco
from migrateiq.services.processing import result_document
from rvtools_builders import VINFO_3X, Vm, build_rvtools_workbook, vinfo_csv

VCLS_UUID = "vCLS-0a1b2c3d-1111-4222-8333-0123456789ab"
SNAPSHOT = Path(__file__).parents[1] / "src/migrateiq/core/price_snapshots/ap-south-1.json"
ID = "00000000-0000-4000-8000-000000000000"


def _prices() -> SnapshotPricingProvider:
    generated = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["generated_at"]
    moment = datetime.strptime(generated, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return load_snapshot(SNAPSHOT, now=moment + timedelta(days=1))


def _xlsx(vms: list[Vm]) -> ParseResult:
    return parse_rvtools_xlsx(build_rvtools_workbook(vms))


def _csv(vms: list[Vm]) -> ParseResult:
    return parse_csv(vinfo_csv(vms))


NO_DISK = {"cpus": 2, "memory_mib": 4096, "total_disk_mib": None, "provisioned_mib": None}
PARSERS = pytest.mark.parametrize("parse", [_xlsx, _csv], ids=["xlsx", "csv"])
Parse = Callable[[list[Vm]], ParseResult]


def _dead(name: str = "gone", **changes: Any) -> Vm:
    fields: dict[str, Any] = {
        "cpus": 0,
        "memory_mib": 0,
        "total_disk_mib": 0,
        "power": "poweredOff",
        "connection": "inaccessible",
        **changes,
    }
    return Vm(name, **fields)


@PARSERS
class TestClusterVms:
    @pytest.mark.parametrize("name", [VCLS_UUID, VCLS_UUID.upper(), "vCLS (1)", "vCLS (12)"])
    def test_left_out_and_counted(self, parse: Parse, name: str) -> None:
        result = parse([Vm("app"), Vm(name, cpus=1, memory_mib=128, total_disk_mib=2048)])
        assert result.ok, (result.file_error, result.errors)
        assert [s.name for s in result.servers] == ["app"]
        assert result.skipped_by_reason == {SkipReason.CLUSTER_VM: 1}
        assert result.skipped_rows == 1

    @pytest.mark.parametrize(
        "name",
        ["vCLS", "vCLS-app", "vcls-web-01", f"{VCLS_UUID}-db", f"my-{VCLS_UUID}", "vCLS (1) db"],
    )
    def test_a_customer_server_with_a_similar_name_is_kept(self, parse: Parse, name: str) -> None:
        result = parse([Vm(name)])
        assert result.ok
        assert [s.name for s in result.servers] == [name]
        assert result.skipped_by_reason == {}


@PARSERS
def test_an_over_long_name_is_an_error_not_a_cluster_vm(parse: Parse) -> None:
    result = parse([Vm("vCLS (1)" + " " * 2000)])
    assert [e.code for e in result.errors] == ["cell_too_long"]


@PARSERS
class TestUnreadableEntries:
    @pytest.mark.parametrize("state", ["inaccessible", "orphaned", "invalid", " Inaccessible "])
    @pytest.mark.parametrize(
        "changes",
        [{}, {"cpus": None, "memory_mib": None}, {"cpus": 4}, {"memory_mib": 4096}, NO_DISK],
    )
    def test_left_out_and_counted(self, parse: Parse, state: str, changes: Any) -> None:
        result = parse([Vm("app"), _dead(connection=state, **changes)])
        assert result.ok, (result.file_error, result.errors)
        assert [s.name for s in result.servers] == ["app"]
        assert result.skipped_by_reason == {SkipReason.UNREADABLE: 1}

    @pytest.mark.parametrize("state", ["inaccessible", "orphaned", "invalid"])
    def test_an_entry_that_still_has_its_size_is_kept(self, parse: Parse, state: str) -> None:
        result = parse([Vm("app", connection=state)])
        assert result.ok
        assert [s.name for s in result.servers] == ["app"]

    def test_a_diskless_entry_is_kept(self, parse: Parse) -> None:
        result = parse([Vm("pxe", total_disk_mib=0, connection="orphaned")])
        assert [s.name for s in result.servers] == ["pxe"]

    @pytest.mark.parametrize("state", ["connected", "disconnected", "", None, "other"])
    def test_a_missing_size_is_still_an_error_otherwise(self, parse: Parse, state: Any) -> None:
        """A server we should have been able to read is never dropped silently."""
        result = parse([Vm("app"), _dead("lost", connection=state)])
        assert {(e.column, e.code) for e in result.errors} == {
            ("vcpu", "out_of_range"),
            ("memory", "out_of_range"),
        }

    @pytest.mark.parametrize("bad", ["abc", "-1", "0x0"])
    def test_text_that_is_not_a_size_is_still_an_error(self, parse: Parse, bad: str) -> None:
        result = parse([Vm("app"), Vm("odd", memory_mib=bad, connection="orphaned")])
        assert [e.column for e in result.errors] == ["memory"]


@PARSERS
class TestCounts:
    def test_every_reason_is_counted_once(self, parse: Parse) -> None:
        result = parse(
            [
                Vm("app"),
                Vm("image", template="True"),
                Vm("image-2", template="True", srm_placeholder="True"),
                Vm("app-dr", srm_placeholder="True"),
                Vm(VCLS_UUID, memory_mib=128),
                _dead(),
            ]
        )
        assert result.ok
        assert result.skipped_by_reason == {
            SkipReason.TEMPLATE: 2,
            SkipReason.SRM_PLACEHOLDER: 1,
            SkipReason.CLUSTER_VM: 1,
            SkipReason.UNREADABLE: 1,
        }
        assert result.skipped_rows == 5

    def test_a_file_with_nothing_else_has_no_servers(self, parse: Parse) -> None:
        result = parse([Vm(VCLS_UUID, memory_mib=128), _dead()])
        assert result.file_error is not None
        assert result.file_error.code == "no_data_rows"


@PARSERS
class TestSmallAppliances:
    @pytest.mark.parametrize("mib", [4, 64, 128, 255])
    def test_a_vm_below_256_mib_is_sized(self, parse: Parse, mib: int) -> None:
        result = parse([Vm("router", cpus=1, memory_mib=mib)])
        assert result.ok, result.errors
        assert result.servers[0].memory_gb == mib / 1024
        sized = size_servers(result.servers, _prices()).results[0]
        assert sized.status is SizingStatus.SIZED

    @pytest.mark.parametrize("mib", [0, 1, 3])
    def test_below_the_smallest_vsphere_vm_is_an_error(self, parse: Parse, mib: int) -> None:
        assert [e.code for e in parse([Vm("router", memory_mib=mib)]).errors] == ["out_of_range"]


def test_an_export_without_a_connection_column_still_reads() -> None:
    headers = [h for h in VINFO_3X if h != "Connection state"]
    result = parse_csv(vinfo_csv([Vm("app"), Vm(VCLS_UUID)], headers=headers))
    assert result.ok
    assert [s.name for s in result.servers] == ["app"]


def _document(vms: list[Vm]) -> dict[str, Any]:
    parsed = _xlsx(vms)
    report = size_servers(parsed.servers, _prices())
    tco = compute_tco(Decimal(1000), report)
    return result_document(ID, parsed.servers, report, tco, parsed.skipped_by_reason)


class TestTheCustomerIsTold:
    def test_the_counts_are_in_the_result_and_both_reports(self) -> None:
        document = _document(
            [Vm("app"), Vm("image", template="True"), Vm(VCLS_UUID), _dead(), _dead("gone-2")]
        )
        item = next(a for a in document["assumptions"] if a["id"] == "rows_left_out")
        assert item["value"] == "1 template, 1 vSphere cluster VM (vCLS), 2 unreadable entries"
        reports = build_reports(document, generated_at=datetime(2026, 12, 22, tzinfo=UTC))
        assert item["value"].encode() in reports.csv
        assert b"unreadable entries" in reports.pdf

    def test_a_tiny_memory_is_not_shown_as_zero(self) -> None:
        document = _document([Vm("router", cpus=1, memory_mib=4, total_disk_mib=0)])
        reports = build_reports(document, generated_at=datetime(2026, 12, 22, tzinfo=UTC))
        row = next(r for r in reports.csv.decode("utf-8-sig").splitlines() if "router" in r)
        assert '"1","0.01","0.00"' in row  # vCPU, memory, and a storage that really is zero

    def test_nothing_is_said_when_nothing_was_left_out(self) -> None:
        assert "rows_left_out" not in {a["id"] for a in _document([Vm("app")])["assumptions"]}
