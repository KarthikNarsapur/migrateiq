"""RVTools vInfo header eras. All data is synthetic and generated here."""

from __future__ import annotations

from typing import Any

import pytest

from migrateiq.core import inventory
from migrateiq.core.inventory import parse_rvtools_xlsx
from xlsx_builders import build_workbook

# Older exports label the base-2 columns MB, newer ones MiB. The values mean the same thing.
OLD_ERA = [
    "VM",
    "Powerstate",
    "Template",
    "CPUs",
    "Memory",
    "Provisioned MB",
    "In use MB",
    "OS according to the configuration file",
    "VM UUID",
]
NEW_ERA = [
    "VM",
    "Powerstate",
    "Template",
    "CPUs",
    "Memory",
    "Provisioned MiB",
    "In use MiB",
    "OS according to the configuration file",
    "VM UUID",
]


def _row(name: str = "synthetic-vm-01", cpus: Any = 4, mem: Any = 16384, prov: Any = 102400):
    return [name, "poweredOn", False, cpus, mem, prov, 51200, "Synthetic Linux (64-bit)", "uuid-0"]


def _code(result: Any) -> str | None:
    return result.file_error.code if result.file_error else None


def _servers(headers: list[str], rows: list[list[Any]]) -> Any:
    result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
    assert result.ok, result
    return result.servers


class TestBothEras:
    def test_both_eras_parse_to_the_same_result(self) -> None:
        rows = [_row("a"), _row("b", cpus=8, mem=32768, prov=204800)]
        assert _servers(OLD_ERA, rows) == _servers(NEW_ERA, rows)

    def test_values_are_base_2_in_both_eras(self) -> None:
        for headers in (OLD_ERA, NEW_ERA):
            server = _servers(headers, [_row(mem=16384, prov=102400)])[0]
            assert server.memory_gb == 16.0
            assert server.storage_gb == 100.0

    def test_headers_match_case_insensitively(self) -> None:
        shouting = [h.upper() for h in OLD_ERA]
        assert _servers(shouting, [_row()]) == _servers(NEW_ERA, [_row()])

    @pytest.mark.parametrize("memory_header", ["Memory", "Memory MB", "Memory MiB"])
    def test_memory_label_variants(self, memory_header: str) -> None:
        headers = [memory_header if h == "Memory" else h for h in NEW_ERA]
        assert _servers(headers, [_row()])[0].memory_gb == 16.0

    def test_total_disk_capacity_mb_is_accepted(self) -> None:
        headers = ["Total disk capacity MB" if h == "Provisioned MB" else h for h in OLD_ERA]
        assert _servers(headers, [_row()])[0].storage_gb == 100.0

    def test_unknown_extra_columns_are_ignored(self) -> None:
        headers = [*NEW_ERA, "Some Future Column"]
        rows = [[*_row(), "ignored"]]
        assert _servers(headers, rows) == _servers(NEW_ERA, [_row()])


class TestBadHeaders:
    @pytest.mark.parametrize("missing", ["VM", "CPUs", "Memory", "Provisioned MiB"])
    def test_a_missing_required_column_is_a_generic_file_error(self, missing: str) -> None:
        keep = [i for i, h in enumerate(NEW_ERA) if h != missing]
        headers = [NEW_ERA[i] for i in keep]
        rows = [[_row()[i] for i in keep]]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
        assert _code(result) == "missing_required_columns"
        assert result.servers == ()

    def test_the_error_never_echoes_file_content(self) -> None:
        header_marker, cell_marker = "HDR-MARKER-31", "CELL-MARKER-77"
        headers = [header_marker if h == "CPUs" else h for h in NEW_ERA]
        rows = [_row(name=cell_marker)]
        result = parse_rvtools_xlsx(build_workbook(rows, headers=headers))
        assert _code(result) == "missing_required_columns"
        text = repr(result)
        assert header_marker not in text
        assert cell_marker not in text

    @pytest.mark.parametrize("duplicate", ["CPUs", "cpus", "  CPUs "])
    def test_a_duplicate_column_after_case_folding_is_rejected(self, duplicate: str) -> None:
        headers = [*NEW_ERA, duplicate]
        result = parse_rvtools_xlsx(build_workbook([[*_row(), 2]], headers=headers))
        assert _code(result) == "duplicate_columns"
        assert result.servers == ()

    def test_a_duplicate_of_the_two_era_labels_of_one_field_is_not_a_duplicate(self) -> None:
        # Different aliases of one field are an accepted fallback chain, as before.
        headers = [*NEW_ERA, "Total disk capacity MiB"]
        assert _servers(headers, [[*_row(), 102400]])

    def test_an_oversize_cell_is_a_row_error_without_the_value(self) -> None:
        huge = "X" * (inventory.MAX_CELL_LENGTH + 1)
        result = parse_rvtools_xlsx(build_workbook([_row(name=huge)], headers=NEW_ERA))
        assert result.servers == ()
        assert result.errors
        assert huge not in repr(result)
