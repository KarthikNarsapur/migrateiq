from __future__ import annotations

from typing import Any

import pytest

from core_helpers import (
    CSV_COLUMNS,
    CSV_HEADER,
    assert_result_well_formed,
    csv_row,
    to_csv,
)
from migrateiq.core import inventory
from migrateiq.core.inventory import (
    MAX_CELL_LENGTH,
    MAX_ROWS,
    Environment,
    parse_csv,
)


class TestValidFiles:
    def test_template_parses_into_typed_servers(self) -> None:
        result = parse_csv(
            to_csv(
                [
                    csv_row("web-01", "Ubuntu 22.04", "4", "16", "100", "35", "50", "production"),
                    csv_row(
                        "db-01", "Windows Server 2022", "8", "64.5", "500.25", "60", "70", "dev"
                    ),
                ]
            )
        )
        assert result.ok
        assert result.rows_read == 2
        first, second = result.servers
        assert (first.name, first.os, first.vcpu) == ("web-01", "Ubuntu 22.04", 4)
        assert (first.memory_gb, first.storage_gb) == (16.0, 100.0)
        assert (first.cpu_utilisation_pct, first.memory_utilisation_pct) == (35.0, 50.0)
        assert first.environment is Environment.PRODUCTION
        assert (second.memory_gb, second.storage_gb) == (64.5, 500.25)
        assert second.environment is Environment.DEVELOPMENT

    def test_utf8_bom_and_crlf_line_endings(self) -> None:
        raw = ("﻿" + CSV_HEADER + "\r\n" + ",".join(csv_row()) + "\r\n").encode("utf-8")
        assert parse_csv(raw).ok

    def test_quoted_commas_and_quotes_in_names(self) -> None:
        raw = (CSV_HEADER + '\n"web, ""primary"" 01",Ubuntu,2,8,50,10,10,test\n').encode()
        result = parse_csv(raw)
        assert result.ok
        assert result.servers[0].name == 'web, "primary" 01'

    def test_header_is_case_and_whitespace_insensitive_and_extra_columns_are_ignored(self) -> None:
        header = (
            " Name , OS ,VCPU,Memory_GB,Storage_GB,"
            "CPU_Utilisation_Pct,Memory_Utilisation_Pct,Environment,notes"
        )
        raw = (header + "\n" + ",".join(csv_row()) + ",ignored\n").encode()
        result = parse_csv(raw)
        assert result.ok
        assert len(result.servers) == 1

    def test_blank_utilisation_and_environment_are_allowed(self) -> None:
        result = parse_csv(to_csv([csv_row(cpu="", memory="", environment="")]))
        assert result.ok
        server = result.servers[0]
        assert server.cpu_utilisation_pct is None
        assert server.memory_utilisation_pct is None
        assert server.environment is Environment.UNSPECIFIED

    def test_blank_os_is_allowed(self) -> None:
        result = parse_csv(to_csv([csv_row(os="")]))
        assert result.ok
        assert result.servers[0].os == ""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("prod", Environment.PRODUCTION),
            ("Production", Environment.PRODUCTION),
            ("staging", Environment.STAGING),
            ("uat", Environment.STAGING),
            ("dev", Environment.DEVELOPMENT),
            ("Development", Environment.DEVELOPMENT),
            ("test", Environment.TEST),
            ("QA", Environment.TEST),
            ("dr", Environment.DR),
        ],
    )
    def test_environment_names_are_normalised(self, text: str, expected: Environment) -> None:
        result = parse_csv(to_csv([csv_row(environment=text)]))
        assert result.servers[0].environment is expected

    def test_blank_lines_are_skipped_and_counted(self) -> None:
        raw = (CSV_HEADER + "\n\n" + ",".join(csv_row()) + "\n,,,,,,,\n").encode()
        result = parse_csv(raw)
        assert result.ok
        assert len(result.servers) == 1
        assert result.skipped_rows == 2

    def test_duplicate_server_names_are_allowed(self) -> None:
        result = parse_csv(to_csv([csv_row("same"), csv_row("same")]))
        assert result.ok
        assert len(result.servers) == 2


class TestRowErrors:
    def test_errors_carry_row_numbers_and_columns_and_valid_rows_survive(self) -> None:
        result = parse_csv(
            to_csv(
                [
                    csv_row("good-1"),
                    csv_row("bad-vcpu", vcpu="0"),
                    csv_row("good-2"),
                    csv_row("bad-env", environment="moon"),
                    csv_row("bad-both", memory_gb="abc", cpu="101"),
                ]
            )
        )
        assert [s.name for s in result.servers] == ["good-1", "good-2"]
        found = {(e.row, e.column) for e in result.errors}
        assert found == {
            (3, "vcpu"),
            (5, "environment"),
            (6, "memory_gb"),
            (6, "cpu_utilisation_pct"),
        }
        assert result.file_error is None
        assert not result.ok

    def test_header_is_row_one(self) -> None:
        result = parse_csv(to_csv([csv_row(vcpu="x")]))
        assert [e.row for e in result.errors] == [2]

    def test_errors_never_echo_cell_content(self) -> None:
        marker = "UNIQUE-MARKER-9f2c"
        result = parse_csv(to_csv([csv_row(name=marker, vcpu=marker, environment=marker)]))
        assert result.errors
        for error in result.errors:
            assert marker not in error.message
            assert marker not in error.code
            assert marker not in repr(error)

    def test_missing_required_value(self) -> None:
        result = parse_csv(to_csv([csv_row(name=""), csv_row(vcpu="")]))
        assert {(e.row, e.column, e.code) for e in result.errors} == {
            (2, "name", "missing_value"),
            (3, "vcpu", "missing_value"),
        }

    @pytest.mark.parametrize("row", [["only", "three", "cells"], csv_row() + ["extra"]])
    def test_wrong_cell_count_is_a_row_error(self, row: list[str]) -> None:
        result = parse_csv(to_csv([csv_row("good"), row]))
        assert [s.name for s in result.servers] == ["good"]
        assert [(e.row, e.code) for e in result.errors] == [(3, "wrong_cell_count")]

    def test_error_list_is_capped_and_marked_truncated(self) -> None:
        result = parse_csv(to_csv([csv_row(vcpu="x") for _ in range(1000)]))
        assert len(result.errors) == inventory.MAX_ERRORS
        assert result.errors_truncated
        assert result.servers == ()


class TestFileLevelErrors:
    @pytest.mark.parametrize("data", [b"", b"\n\n", b"   \n"])
    def test_empty_files(self, data: bytes) -> None:
        result = parse_csv(data)
        assert result.file_error is not None
        assert result.file_error.code == "empty_file"
        assert result.servers == ()

    def test_header_only_has_no_data_rows(self) -> None:
        result = parse_csv(to_csv([]))
        assert result.file_error is not None
        assert result.file_error.code == "no_data_rows"

    def test_missing_required_columns_are_named(self) -> None:
        header = "name,os,vcpu"
        result = parse_csv(f"{header}\nweb,Ubuntu,4\n".encode())
        assert result.file_error is not None
        assert result.file_error.code == "missing_required_columns"
        assert set(result.file_error.missing_columns) == {
            "memory_gb",
            "storage_gb",
            "cpu_utilisation_pct",
            "memory_utilisation_pct",
            "environment",
        }

    def test_duplicate_required_columns_are_rejected(self) -> None:
        header = CSV_HEADER + ",vcpu"
        result = parse_csv((header + "\n" + ",".join(csv_row()) + ",8\n").encode())
        assert result.file_error is not None
        assert result.file_error.code == "duplicate_columns"

    @pytest.mark.parametrize("value", ["not bytes", None, 123, ["a"]])
    def test_wrong_argument_types_do_not_raise(self, value: Any) -> None:
        result = parse_csv(value)
        assert result.file_error is not None
        assert result.file_error.code == "invalid_input"


class TestLimits:
    def test_file_size_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        data = to_csv([csv_row()])
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", len(data))
        assert parse_csv(data).ok
        monkeypatch.setattr(inventory, "MAX_CSV_BYTES", len(data) - 1)
        result = parse_csv(data)
        assert result.file_error is not None
        assert result.file_error.code == "file_too_large"
        assert result.servers == ()

    def test_oversized_file_is_rejected_before_it_is_decoded(self) -> None:
        result = parse_csv(b"\xff" * (inventory.MAX_CSV_BYTES + 1))
        assert result.file_error is not None
        assert result.file_error.code == "file_too_large"

    def test_exactly_the_maximum_number_of_rows_is_accepted(self) -> None:
        result = parse_csv(to_csv([csv_row(f"srv-{n}") for n in range(MAX_ROWS)]))
        assert result.ok
        assert len(result.servers) == MAX_ROWS

    def test_one_row_over_the_maximum_rejects_the_whole_file(self) -> None:
        result = parse_csv(to_csv([csv_row(f"srv-{n}") for n in range(MAX_ROWS + 1)]))
        assert result.file_error is not None
        assert result.file_error.code == "too_many_rows"
        assert result.servers == ()

    def test_blank_lines_do_not_bypass_the_row_limit(self) -> None:
        raw = (CSV_HEADER + "\n" + "\n" * (inventory.MAX_SCAN_ROWS + 10)).encode()
        result = parse_csv(raw)
        assert result.file_error is not None
        assert result.file_error.code == "too_many_rows"

    def test_column_limit(self) -> None:
        extra = [f"extra{n}" for n in range(inventory.MAX_CSV_COLUMNS)]
        header = ",".join(CSV_COLUMNS + extra)
        result = parse_csv((header + "\n" + ",".join(csv_row()) + "\n").encode())
        assert result.file_error is not None
        assert result.file_error.code == "too_many_columns"

    def test_cell_length_limit(self) -> None:
        ok = csv_row(name="a" * MAX_CELL_LENGTH)
        too_long = csv_row(name="a" * (MAX_CELL_LENGTH + 1))
        result = parse_csv(to_csv([ok, too_long]))
        assert len(result.servers) == 1
        assert [(e.row, e.column, e.code) for e in result.errors] == [(3, "name", "cell_too_long")]

    def test_cell_length_counts_characters_not_bytes(self) -> None:
        result = parse_csv(to_csv([csv_row(name="é" * MAX_CELL_LENGTH)]))
        assert result.ok


class TestCellsVisited:
    def test_parsing_work_is_bounded_deterministically(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_CELLS_VISITED", 50)
        data = to_csv([csv_row(f"srv-{n}") for n in range(100)])
        first = parse_csv(data)
        second = parse_csv(data)
        assert first.file_error is not None
        assert first.file_error.code == "too_many_cells"
        assert first.servers == ()
        # header (8) plus whole rows of 8: the first total above 50 is 8 + 8 * 6 = 56
        assert first.cells_visited == 56
        assert second.cells_visited == first.cells_visited
        assert second.file_error == first.file_error

    def test_a_single_huge_row_cannot_exhaust_the_budget_check(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_CELLS_VISITED", 1000)
        raw = CSV_HEADER.encode() + b"\n" + b"," * 100_000 + b"\n"
        result = parse_csv(raw)
        assert result.file_error is not None
        assert result.file_error.code == "too_many_cells"

    def test_a_normal_file_stays_well_inside_the_budget(self) -> None:
        result = parse_csv(to_csv([csv_row(f"srv-{n}") for n in range(MAX_ROWS)]))
        assert result.cells_visited == 8 * (MAX_ROWS + 1)
        assert result.cells_visited < inventory.MAX_CELLS_VISITED
        assert_result_well_formed(result)
