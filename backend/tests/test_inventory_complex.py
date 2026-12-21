"""Complex, real-world-shaped inventories: full RVTools exports, both header eras, the vInfo tab
saved as CSV (comma and semicolon locales) and near-limit sizes.

All data is synthetic and generated here (see rvtools_builders).
"""

from __future__ import annotations

import io
import random
import re
import time
from typing import Any

import openpyxl
import pytest
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from core_helpers import CSV_HEADER, csv_row
from migrateiq.core import _xlsx_safety, inventory
from migrateiq.core.inventory import RvToolsColumns, parse_csv, parse_rvtools_xlsx
from rvtools_builders import (
    OTHER_TABS,
    VINFO_3X,
    VINFO_4X,
    Vm,
    build_rvtools_workbook,
    vinfo_csv,
)
from xlsx_builders import (
    build_workbook,
    build_workbook_with_string_cell,
    members,
    rewrite_zip,
    rvtools_row,
    with_sheet_xml,
    zip_of,
)


def _code(result: Any) -> str | None:
    return result.file_error.code if result.file_error else None


def _summary(result: Any) -> list[tuple[str, int, float, float, str]]:
    return [(s.name, s.vcpu, s.memory_gb, s.storage_gb, s.os) for s in result.servers]


ESTATE = [
    Vm("app-01", cpus=4, memory_mib=16384, total_disk_mib=102400),
    Vm("db-01", cpus=16, memory_mib=131072, total_disk_mib=2097152, os_config="RHEL 9 (64-bit)"),
    Vm("web-01", cpus=2, memory_mib=4096, total_disk_mib=40960, power="poweredOff"),
    Vm("gold-image", template="True"),
    Vm("app-01-dr", srm_placeholder="True"),
    Vm("odd-mem", cpus=1, memory_mib=1536, total_disk_mib=51200.5),
    Vm("notes", annotation='Owner: ops, "prod"; ticket 12'),
    Vm("app-01", vcenter="vcenter-b.example.invalid"),  # same name, another vCenter
]
EXPECTED = [
    ("app-01", 4, 16.0, 100.0, "Microsoft Windows Server 2019 (64-bit)"),
    ("db-01", 16, 128.0, 2048.0, "RHEL 9 (64-bit)"),
    ("web-01", 2, 4.0, 40.0, "Microsoft Windows Server 2019 (64-bit)"),
    ("odd-mem", 1, 1.5, 50.00048828125, "Microsoft Windows Server 2019 (64-bit)"),
    ("notes", 4, 16.0, 100.0, "Microsoft Windows Server 2019 (64-bit)"),
    ("app-01", 4, 16.0, 100.0, "Microsoft Windows Server 2019 (64-bit)"),
]
# RVTools writes MiB as whole numbers; a vInfo CSV accepts only those (see TestCsvWholeNumbers).
ESTATE_CSV = [
    *ESTATE[:5],
    Vm("odd-mem", cpus=1, memory_mib=1536, total_disk_mib=51201),
    *ESTATE[6:],
]
EXPECTED_CSV = [
    *EXPECTED[:3],
    ("odd-mem", 1, 1.5, 50.0009765625, "Microsoft Windows Server 2019 (64-bit)"),
    *EXPECTED[4:],
]


# ---------------------------------------------------------------------------
# A full RVTools 4.x export
# ---------------------------------------------------------------------------


class TestFullExport:
    def test_only_vinfo_is_read_and_the_figures_are_exact(self) -> None:
        result = parse_rvtools_xlsx(build_rvtools_workbook(ESTATE))
        assert result.ok, result.file_error
        assert _summary(result) == EXPECTED

    def test_storage_is_the_disk_total_not_provisioned_space(self) -> None:
        """Provisioned MiB adds swap and snapshots; the disk total is what moves to EBS."""
        result = parse_rvtools_xlsx(build_rvtools_workbook([Vm("a", provisioned_mib=999_999)]))
        assert result.servers[0].storage_gb == 100.0

    def test_templates_and_srm_placeholders_are_skipped_and_counted(self) -> None:
        result = parse_rvtools_xlsx(build_rvtools_workbook(ESTATE))
        names = [s.name for s in result.servers]
        assert "gold-image" not in names
        assert "app-01-dr" not in names
        assert result.skipped_rows == 2

    @pytest.mark.parametrize("flag", ["True", "true", True, 1])
    def test_srm_placeholder_flag_values(self, flag: Any) -> None:
        data = build_rvtools_workbook([Vm("shadow", srm_placeholder=flag), Vm("real")])
        assert [s.name for s in parse_rvtools_xlsx(data).servers] == ["real"]

    def test_powered_off_vms_are_included(self) -> None:
        """Current behaviour, pinned: powered-off VMs are costed (see the report's decision)."""
        result = parse_rvtools_xlsx(build_rvtools_workbook([Vm("off", power="poweredOff")]))
        assert [s.name for s in result.servers] == ["off"]

    def test_duplicate_names_from_two_vcenters_are_two_servers(self) -> None:
        """Current behaviour, pinned: rows are never merged by name."""
        data = build_rvtools_workbook([Vm("same"), Vm("same", vcenter="vcenter-b")])
        assert [s.name for s in parse_rvtools_xlsx(data).servers] == ["same", "same"]

    @pytest.mark.parametrize("position", [0, 5, len(OTHER_TABS)])
    def test_vinfo_is_found_wherever_it_sits(self, position: int) -> None:
        data = build_rvtools_workbook(ESTATE, vinfo_position=position)
        assert _summary(parse_rvtools_xlsx(data)) == EXPECTED

    def test_a_hidden_vinfo_tab_is_still_read(self) -> None:
        data = build_rvtools_workbook(ESTATE, hidden_tabs=("vInfo", "vMetaData"))
        assert _summary(parse_rvtools_xlsx(data)) == EXPECTED

    def test_a_longer_partition_tab_does_not_reject_the_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """vPartition, vDisk, vNetwork and vFileInfo have several rows per VM. Only vInfo's rows
        count against the row limit."""
        monkeypatch.setattr(inventory, "MAX_SCAN_ROWS", 40)
        monkeypatch.setattr(inventory, "MAX_ROWS", 20)
        data = build_rvtools_workbook(ESTATE, other_tab_rows=200)
        result = parse_rvtools_xlsx(data)
        assert result.ok, result.file_error
        assert _summary(result) == EXPECTED

    def test_vinfo_itself_over_the_row_limit_is_still_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_SCAN_ROWS", 40)
        monkeypatch.setattr(inventory, "MAX_ROWS", 20)
        data = build_rvtools_workbook([Vm(f"vm-{n}") for n in range(21)], other_tab_rows=1)
        assert _code(parse_rvtools_xlsx(data)) == "too_many_rows"

    def test_vinfo_rows_far_below_the_limit_are_rejected_when_other_tabs_are_short(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_SCAN_ROWS", 40)
        data = build_rvtools_workbook([Vm("a")], other_tab_rows=1, other_tabs=["vCPU"])
        part = "xl/worksheets/sheet1.xml"  # vInfo is the first sheet created, then vCPU
        sheet = members(data)[part].decode()
        far = '<row r="500"><c r="A500" t="inlineStr"><is><t>far</t></is></c></row>'
        patched = rewrite_zip(
            data, replace={part: sheet.replace("</sheetData>", far + "</sheetData>").encode()}
        )
        assert _code(parse_rvtools_xlsx(patched)) == "too_many_rows"


class TestPrefixedSheetXml:
    """Some writers (the Open XML SDK, EPPlus) prefix every element, e.g. <x:row>."""

    @staticmethod
    def _prefixed(xml: str) -> str:
        xml = xml.replace(
            'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
            'xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
        )
        return re.sub(r"<(/?)([A-Za-z]+)(?=[\s/>])", r"<\1x:\2", xml)

    def _workbook(self, extra_rows: str = "") -> bytes:
        data = build_rvtools_workbook([Vm("a"), Vm("b")], other_tabs=[])
        part = next(n for n in members(data) if n.startswith("xl/worksheets/sheet"))
        xml = members(data)[part].decode().replace("</sheetData>", extra_rows + "</sheetData>")
        return rewrite_zip(data, replace={part: self._prefixed(xml).encode()})

    def test_a_prefixed_sheet_is_read(self) -> None:
        result = parse_rvtools_xlsx(self._workbook())
        assert result.ok, result.file_error
        assert [s.name for s in result.servers] == ["a", "b"]

    def test_rows_beyond_the_limit_in_a_prefixed_sheet_are_rejected_not_ignored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_SCAN_ROWS", 40)
        far = '<row r="90"><c r="A90" t="inlineStr"><is><t>far-away</t></is></c></row>'
        assert _code(parse_rvtools_xlsx(self._workbook(far))) == "too_many_rows"

    def test_the_archive_row_scan_understands_prefixes(self) -> None:
        far = '<row r="90"><c r="A90" t="inlineStr"><is><t>far-away</t></is></c></row>'
        data = self._workbook(far)
        part = next(n for n in members(data) if n.startswith("xl/worksheets/sheet"))
        assert _xlsx_safety.scan_worksheet_rows(data, part, 40) == "too_many_rows"
        assert _xlsx_safety.scan_worksheet_rows(data, part, 100) is None


class TestOpenpyxlInternalsWeRelyOn:
    def test_a_read_only_sheet_names_its_archive_part(self) -> None:
        """The row scan reads exactly the part openpyxl reads, which this private attribute
        names. openpyxl is pinned; if an upgrade removes it the parser fails closed."""
        data = build_rvtools_workbook([Vm("a")], other_tabs=["vCPU"], vinfo_position=1)
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
        try:
            path = book["vInfo"]._worksheet_path
        finally:
            book.close()
        assert isinstance(path, str)
        assert path in members(data)
        assert path != next(n for n in sorted(members(data)) if n.startswith("xl/worksheets/"))

    def test_the_parser_fails_closed_without_the_attribute(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = ReadOnlyWorksheet.__init__

        def without_path(self: Any, *args: Any, **kwargs: Any) -> None:
            original(self, *args, **kwargs)
            del self._worksheet_path

        monkeypatch.setattr(ReadOnlyWorksheet, "__init__", without_path)
        result = parse_rvtools_xlsx(build_rvtools_workbook([Vm("a")], other_tabs=[]))
        assert _code(result) == "unreadable_file"
        assert result.servers == ()


# ---------------------------------------------------------------------------
# RVTools 3.x (MB columns, no disk total)
# ---------------------------------------------------------------------------


class TestOlderEra:
    def test_a_3x_export_reads_provisioned_mb(self) -> None:
        data = build_rvtools_workbook([Vm("old", provisioned_mib=122880)], headers=VINFO_3X)
        result = parse_rvtools_xlsx(data)
        assert result.ok, result.file_error
        assert _summary(result) == [
            ("old", 4, 16.0, 120.0, "Microsoft Windows Server 2019 (64-bit)")
        ]

    def test_3x_has_no_srm_column_and_still_parses(self) -> None:
        assert "SRM Placeholder" not in VINFO_3X
        data = build_rvtools_workbook([Vm("a"), Vm("t", template="True")], headers=VINFO_3X)
        result = parse_rvtools_xlsx(data)
        assert [s.name for s in result.servers] == ["a"]
        assert result.skipped_rows == 1


# ---------------------------------------------------------------------------
# Numbers as RVTools and Excel store them
# ---------------------------------------------------------------------------


class TestNumbersInWorkbooks:
    def test_numbers_stored_as_text(self) -> None:
        data = build_rvtools_workbook(
            [Vm("t", cpus="8", memory_mib="32768", total_disk_mib="2048")]
        )
        assert _summary(parse_rvtools_xlsx(data))[0][1:4] == (8, 32.0, 2.0)

    @pytest.mark.parametrize("text", ["16,384", "16.384,0", "16 384", "16384 MiB"])
    def test_grouped_or_unit_suffixed_text_is_a_row_error_not_a_guess(self, text: str) -> None:
        result = parse_rvtools_xlsx(build_rvtools_workbook([Vm("x", memory_mib=text), Vm("ok")]))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.row, e.column, e.code) for e in result.errors] == [
            (2, "memory", "invalid_number")
        ]


# ---------------------------------------------------------------------------
# The vInfo tab saved as CSV
# ---------------------------------------------------------------------------


class TestVinfoSavedAsCsv:
    def test_comma_csv_with_bom_and_crlf_matches_the_workbook(self) -> None:
        result = parse_csv(vinfo_csv(ESTATE_CSV))
        assert result.ok, (result.file_error, result.errors)
        assert _summary(result) == EXPECTED_CSV
        assert result.skipped_rows == 2

    def test_semicolon_csv_matches_the_workbook(self) -> None:
        result = parse_csv(vinfo_csv(ESTATE_CSV, delimiter=";"))
        assert result.ok, (result.file_error, result.errors)
        assert _summary(result) == EXPECTED_CSV

    def test_older_era_csv(self) -> None:
        result = parse_csv(vinfo_csv([Vm("old", provisioned_mib=122880)], headers=VINFO_3X))
        assert result.ok, result.file_error
        assert result.servers[0].storage_gb == 120.0

    def test_a_formula_like_vm_name_is_a_row_error(self) -> None:
        result = parse_csv(vinfo_csv([Vm("=HYPERLINK(1)"), Vm(" @SUM(1)"), Vm("ok")]))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.row, e.column, e.code) for e in result.errors] == [
            (2, "name", "formula_like"),
            (3, "name", "formula_like"),
        ]

    def test_a_missing_required_column_names_the_rvtools_headers(self) -> None:
        headers = [h for h in VINFO_4X if h != "CPUs"]
        result = parse_csv(vinfo_csv([Vm("a")], headers=headers))
        assert _code(result) == "missing_required_columns"
        assert result.file_error is not None
        assert result.file_error.missing_columns == ("vcpu",)
        assert "CPUs" in result.file_error.message

    def test_a_duplicate_rvtools_column_is_rejected(self) -> None:
        headers = [*VINFO_4X, "cpus"]
        assert _code(parse_csv(vinfo_csv([Vm("a")], headers=headers))) == "duplicate_columns"

    def test_the_rvtools_layout_allows_the_workbook_column_limit(self) -> None:
        extra = [f"Custom {n}" for n in range(inventory.MAX_XLSX_COLUMNS - len(VINFO_4X))]
        assert parse_csv(vinfo_csv([Vm("a")], headers=[*VINFO_4X, *extra])).ok
        too_wide = [*VINFO_4X, *extra, "One too many"]
        assert _code(parse_csv(vinfo_csv([Vm("a")], headers=too_wide))) == "too_many_columns"

    def test_the_template_layout_keeps_its_own_column_limit(self) -> None:
        extra = ",".join(f"extra{n}" for n in range(inventory.MAX_CSV_COLUMNS))
        raw = (CSV_HEADER + "," + extra + "\n" + ",".join(csv_row()) + "," * 32 + "\n").encode()
        assert _code(parse_csv(raw)) == "too_many_columns"

    def test_cell_count_mismatch_is_a_row_error(self) -> None:
        raw = vinfo_csv([Vm("a")]) + b"short,row\r\n"
        result = parse_csv(raw)
        assert [(e.row, e.code) for e in result.errors] == [(3, "wrong_cell_count")]


# ---------------------------------------------------------------------------
# Semicolon CSV (Excel in locales whose decimal separator is a comma)
# ---------------------------------------------------------------------------


def _semicolon_template(*rows: list[str]) -> bytes:
    lines = [CSV_HEADER.replace(",", ";"), *(";".join(row) for row in rows)]
    return ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")


class TestSemicolonTemplate:
    def test_decimal_commas_are_read(self) -> None:
        result = parse_csv(
            _semicolon_template(
                csv_row("a", memory_gb="4,5", storage_gb="100,25", cpu="35,5", memory="50")
            )
        )
        assert result.ok, result.errors
        server = result.servers[0]
        assert (server.memory_gb, server.storage_gb, server.cpu_utilisation_pct) == (
            4.5,
            100.25,
            35.5,
        )

    @pytest.mark.parametrize("value", ["1.024", "1.024,5", "4.5", "1,024,5", "1 024"])
    def test_dots_and_grouping_are_rejected_not_guessed(self, value: str) -> None:
        """In these locales a dot groups thousands, so 1.024 may mean 1024: refuse it."""
        result = parse_csv(_semicolon_template(csv_row("a", storage_gb=value), csv_row("ok")))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.row, e.column, e.code) for e in result.errors] == [
            (2, "storage_gb", "invalid_number")
        ]

    def test_vcpu_must_still_be_whole(self) -> None:
        result = parse_csv(_semicolon_template(csv_row("a", vcpu="2,5")))
        assert [(e.column, e.code) for e in result.errors] == [("vcpu", "invalid_number")]

    def test_a_comma_file_still_rejects_decimal_commas(self) -> None:
        raw = (CSV_HEADER + '\na,Linux,2,"4,5",100,,,\n').encode()
        result = parse_csv(raw)
        assert [(e.column, e.code) for e in result.errors] == [("memory_gb", "invalid_number")]

    def test_a_comma_file_with_semicolons_inside_names_stays_a_comma_file(self) -> None:
        raw = (CSV_HEADER + "\nweb;01,Linux,2,4,100,,,\n").encode()
        result = parse_csv(raw)
        assert result.ok
        assert result.servers[0].name == "web;01"

    def test_an_unrecognised_semicolon_header_is_still_a_missing_columns_error(self) -> None:
        raw = b"server;cpu;ram\r\na;2;4\r\n"
        assert _code(parse_csv(raw)) == "missing_required_columns"

    def test_formula_like_text_is_still_rejected(self) -> None:
        result = parse_csv(_semicolon_template(csv_row("=1+1"), csv_row("ok")))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.column, e.code) for e in result.errors] == [("name", "formula_like")]


# ---------------------------------------------------------------------------
# Near the limits
# ---------------------------------------------------------------------------


@pytest.mark.benchmark
class TestNearLimitSizes:
    def test_a_full_export_with_the_maximum_vms_and_a_longer_partition_tab(self) -> None:
        vms = [
            Vm(
                f"vm-{n:05d}",
                cpus=1 + n % 16,
                memory_mib=1024 * (1 + n % 64),
                total_disk_mib=10240 * (1 + n % 50),
            )
            for n in range(inventory.MAX_ROWS)
        ]
        data = build_rvtools_workbook(
            vms, other_tabs=["vCPU", "vDisk", "vPartition", "vNetwork"], other_tab_rows=12_000
        )
        assert len(data) <= inventory.MAX_XLSX_BYTES
        started = time.perf_counter()
        result = parse_rvtools_xlsx(data)
        elapsed = time.perf_counter() - started
        assert result.ok, result.file_error
        assert len(result.servers) == inventory.MAX_ROWS
        assert result.servers[17].vcpu == 2
        assert result.servers[17].memory_gb == 18.0
        assert result.servers[17].storage_gb == 180.0
        assert elapsed < 25

    def test_a_large_vinfo_csv_inside_the_size_limit(self) -> None:
        vms = [Vm(f"vm-{n:05d}") for n in range(2000)]
        data = vinfo_csv(vms)
        assert len(data) <= inventory.MAX_CSV_BYTES
        started = time.perf_counter()
        result = parse_csv(data)
        assert time.perf_counter() - started < 10
        assert result.ok
        assert len(result.servers) == 2000
        assert result.cells_visited == 2001 * len(VINFO_4X)


# ---------------------------------------------------------------------------
# Review findings
# ---------------------------------------------------------------------------


def _relocate_first_sheet(data: bytes, new_part: str) -> bytes:
    """Move xl/worksheets/sheet1.xml to `new_part`, keeping the workbook consistent."""
    parts = members(data)
    old_part = "xl/worksheets/sheet1.xml"
    parts[new_part] = parts.pop(old_part)
    rels = "xl/_rels/workbook.xml.rels"
    parts[rels] = parts[rels].replace(b"worksheets/sheet1.xml", new_part[3:].encode())
    types = "[Content_Types].xml"
    parts[types] = parts[types].replace(b"/" + old_part.encode(), b"/" + new_part.encode())
    sheet_rels = "xl/worksheets/_rels/sheet1.xml.rels"
    parts.pop(sheet_rels, None)
    return zip_of(parts)


class TestSheetPartLocation:
    def test_a_sheet_stored_outside_the_worksheets_folder_is_refused(self) -> None:
        """The archive formula scan covers xl/worksheets/ only, so nothing else may be read."""
        data = _relocate_first_sheet(build_workbook(), "xl/data/s1.xml")
        result = parse_rvtools_xlsx(data)
        assert _code(result) == "unreadable_file"
        assert result.servers == ()

    def test_the_control_still_parses(self) -> None:
        data = _relocate_first_sheet(build_workbook(), "xl/worksheets/moved.xml")
        assert parse_rvtools_xlsx(data).ok

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("xl/worksheets/sheet1.xml", True),
            ("xl/worksheets/sub/sheet1.xml", True),
            ("XL/Worksheets/Sheet1.XML", True),
            ("xl/data/s1.xml", False),
            ("xl/worksheets/../data/s1.xml", False),
            ("/xl/worksheets/sheet1.xml", False),
            ("xl/worksheets/sheet1.bin", False),
            ("xl\\worksheets\\sheet1.xml", True),
        ],
    )
    def test_which_parts_count_as_scanned_worksheets(self, name: str, expected: bool) -> None:
        assert _xlsx_safety.is_scanned_worksheet(name) is expected


class TestRowScanAttributeSyntax:
    @pytest.mark.parametrize(
        "row",
        [
            "<row r='90'>",
            '<row r = "90">',
            "<row r\t=\n'90'>",
            '<row spans="1:8" ' + 'x:dyDescent="0.25" ' * 40 + 'r="90">',
            "<x:row r='90'>",
        ],
    )
    def test_row_numbers_in_any_attribute_syntax_are_seen(self, row: str) -> None:
        payload = ("<sheetData>" + row + "</row></sheetData>").encode()
        data = zip_of({"xl/worksheets/sheet1.xml": payload})
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 40) == (
            "too_many_rows"
        )
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) is None

    def test_the_owners_single_quote_case_is_caught_by_the_scan_and_the_reader(self) -> None:
        data = build_workbook([rvtools_row("a"), rvtools_row("b")])
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        far = re.sub(r'<row r="3"', "<row r='200000'", sheet)
        far = re.sub(r'r="([A-H])3"', r'r="\g<1>200000"', far)
        patched = rewrite_zip(data, replace={"xl/worksheets/sheet1.xml": far.encode()})
        assert (
            _xlsx_safety.scan_worksheet_rows(
                patched, "xl/worksheets/sheet1.xml", inventory.MAX_SCAN_ROWS + 1
            )
            == "too_many_rows"
        )
        assert _code(parse_rvtools_xlsx(patched)) == "too_many_rows"


def _minimal_archive(sheet: bytes) -> bytes:
    return zip_of(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"<workbook/>",
            "xl/worksheets/sheet1.xml": sheet,
        }
    )


class TestElementPrefixBound:
    def test_a_formula_with_a_32_character_prefix_is_found_across_a_read_boundary(self) -> None:
        prefix = "p" * 32
        element = f"<{prefix}:f>1+1</{prefix}:f>".encode()
        for offset in range(1, 48):
            sheet = b" " * (64 * 1024 - offset) + element
            assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) == (
                "formulas_not_allowed"
            ), offset

    @pytest.mark.parametrize("length", [33, 40, 5000])
    def test_a_longer_prefix_is_refused_so_it_cannot_hide_a_formula(self, length: int) -> None:
        prefix = "p" * length
        for offset in (0, 64 * 1024 - 20):
            sheet = b" " * offset + f"<{prefix}:f>1+1</{prefix}:f>".encode()
            assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) == "unsafe_xml"

    def test_real_extension_elements_are_not_long_names(self) -> None:
        sheet = (
            b'<worksheet><extLst><ext uri="x"><x14:conditionalFormattings>'
            b"<x14:conditionalFormatting><xm:sqref>A1</xm:sqref></x14:conditionalFormatting>"
            b"</x14:conditionalFormattings></ext></extLst></worksheet>"
        )
        assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) is None

    def test_a_long_run_of_name_characters_is_scanned_quickly(self) -> None:
        sheet = (b"<" + b"a" * 2000) * 2000
        started = time.perf_counter()
        _xlsx_safety.inspect_archive(_minimal_archive(sheet))
        assert time.perf_counter() - started < 3


class TestCsvWholeNumbers:
    """RVTools writes MiB and vCPU counts as whole numbers. In a vInfo CSV anything else is a row
    error, so a grouped "102,400" is never read as 102.4 (semicolon) or refused only by luck."""

    @pytest.mark.parametrize("delimiter", [",", ";"])
    @pytest.mark.parametrize(
        ("field", "value", "column"),
        [
            ("total_disk_mib", "102,400", "storage"),
            ("total_disk_mib", "102400.5", "storage"),
            ("total_disk_mib", "102400,5", "storage"),
            ("memory_mib", "16,384", "memory"),
            ("memory_mib", "16384.0", "memory"),
            ("cpus", "4,0", "vcpu"),
            ("cpus", "4.0", "vcpu"),
        ],
    )
    def test_fractions_and_grouping_are_row_errors(
        self, delimiter: str, field: str, value: str, column: str
    ) -> None:
        result = parse_csv(vinfo_csv([Vm("x", **{field: value}), Vm("ok")], delimiter=delimiter))
        assert [s.name for s in result.servers] == ["ok"]
        assert [(e.row, e.column, e.code) for e in result.errors] == [(2, column, "invalid_number")]

    @pytest.mark.parametrize("delimiter", [",", ";"])
    def test_a_fractional_in_use_value_is_unknown(self, delimiter: str) -> None:
        result = parse_csv(vinfo_csv([Vm("x", in_use_mib="61440,5")], delimiter=delimiter))
        assert result.ok
        assert result.servers[0].storage_in_use_gb is None

    def test_the_workbook_still_accepts_numeric_fractions(self) -> None:
        data = build_rvtools_workbook([Vm("x", total_disk_mib=51200.5)], other_tabs=[])
        assert parse_rvtools_xlsx(data).servers[0].storage_gb == 50.00048828125

    def test_the_template_keeps_its_decimals(self) -> None:
        result = parse_csv((CSV_HEADER + "\na,Linux,2,4.5,100.25,,,\n").encode())
        assert result.ok


# ---------------------------------------------------------------------------
# Second review
# ---------------------------------------------------------------------------


def _junk_rows(size: int) -> bytes:
    """`<row<` followed by three name characters, repeated: no `>` anywhere."""
    rng = random.Random(1)  # noqa: S311 - reproducible test data, not cryptography
    alphabet = b"abcdefghijklmnopqrstuvwxyz0123456789"
    unit = 8
    return b"".join(
        b"<row<" + bytes(rng.choice(alphabet) for _ in range(3)) for _ in range(size // unit)
    )


class TestRegexCost:
    """Every scan pattern is bounded and stops at the next tag, so its cost stays linear."""

    @pytest.mark.parametrize("prefix", [b"", b"x:"])
    def test_an_unclosed_row_flood_is_scanned_quickly(self, prefix: bytes) -> None:
        sheet = _junk_rows(256 * 1024).replace(b"<row<", b"<" + prefix + b"row<")
        data = _minimal_archive(sheet)
        started = time.process_time()
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 10_001) is None
        _xlsx_safety.inspect_archive(data)
        assert time.process_time() - started < 1

    @pytest.mark.parametrize(
        "unit",
        [b"<row ", b"<row r", b"<row r=", b"<row r='", b"<x:", b"<" + b"a" * 31, b"</", b"<ab:f"],
    )
    def test_other_partial_tags_are_scanned_quickly(self, unit: bytes) -> None:
        sheet = unit * (256 * 1024 // len(unit))
        data = _minimal_archive(sheet)
        started = time.process_time()
        _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 10_001)
        _xlsx_safety.inspect_archive(data)
        assert time.process_time() - started < 1

    def test_a_row_tag_with_long_attributes_before_r_is_still_seen(self) -> None:
        tag = b'<row spans="1:8" ' + b'x14ac:dyDescent="0.25" ' * 100 + b'r="90">'
        data = _minimal_archive(b"<sheetData>" + tag + b"</row></sheetData>")
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 40) == (
            "too_many_rows"
        )


class TestNonAsciiTagNames:
    @pytest.mark.parametrize(
        "element",
        [
            "<\u00fc:f>1+1</\u00fc:f>",
            "<a\u00fc:f>1+1</a\u00fc:f>",
            '<\u00fc:row r="50"/>',
            "<f\u00fc/>",
            "</\u00fc:f>",
        ],
    )
    def test_a_worksheet_tag_with_a_non_ascii_name_is_refused(self, element: str) -> None:
        sheet = ("<worksheet><sheetData>" + element + "</sheetData></worksheet>").encode()
        assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) == "unsafe_xml"

    def test_through_the_parser_the_hidden_formula_rejects_the_file(self) -> None:
        def insert(xml: str) -> str:
            namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
            xml = xml.replace("<worksheet ", f'<worksheet xmlns:\u00fc="{namespace}" ', 1)
            row = '<row r="50"><c r="Z50"><\u00fc:f>1+1</\u00fc:f><v>2</v></c></row>'
            return xml.replace("</sheetData>", row + "</sheetData>")

        data = with_sheet_xml(build_workbook(), insert)
        assert _code(parse_rvtools_xlsx(data)) == "unsafe_xml"

    def test_non_ascii_text_and_attribute_values_are_fine(self) -> None:
        sheet = (
            '<worksheet><sheetData><row r="2"><c r="A2" t="inlineStr" x="\u00fc">'
            "<is><t>caf\u00e9 \u00fc &lt;\u00fc:f&gt;</t></is></c></row></sheetData></worksheet>"
        ).encode()
        assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) is None

    def test_non_ascii_sheet_text_in_a_real_workbook_parses(self) -> None:
        result = parse_rvtools_xlsx(build_workbook([rvtools_row("serveur-\u00e9t\u00e9")]))
        assert result.ok
        assert result.servers[0].name == "serveur-\u00e9t\u00e9"


class TestRowNumberValues:
    @pytest.mark.parametrize("value", ["9e9", "abc", "1.5", "-1", " 7", "0x10", "9" * 13])
    def test_a_row_number_that_is_not_plain_digits_is_too_many_rows(self, value: str) -> None:
        sheet = f'<sheetData><row r="{value}"></row></sheetData>'.encode()
        data = _minimal_archive(sheet)
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) == (
            "too_many_rows"
        )

    def test_a_plain_row_number_within_the_limit_passes(self) -> None:
        data = _minimal_archive(b"<sheetData><row r='7'></row></sheetData>")
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) is None


class TestRowTagBounds:
    """Every row start tag must fit the scan tail, so its r attribute is always seen."""

    def test_whitespace_around_the_equals_sign_cannot_push_r_out_of_the_tail(self) -> None:
        sheet = b"<sheetData><row r" + b" " * 70_000 + b'="20000"></row></sheetData>'
        data = _minimal_archive(sheet)
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) is not None

    @pytest.mark.parametrize("before, after", [(1, 1), (64, 64), (200, 200), (0, 900), (0, 3000)])
    def test_whitespace_inside_a_tag_that_fits_still_reads_r(self, before: int, after: int) -> None:
        tag = b"<row r" + b" " * before + b"=" + b" " * after + b'"20000">'
        for offset in (0, 1, 30_000, 64 * 1024 - 3):
            sheet = b" " * offset + b"<sheetData>" + tag + b"</row></sheetData>"
            data = _minimal_archive(sheet)
            assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) == (
                "too_many_rows"
            ), (before, after, offset)

    def test_an_over_long_row_start_tag_is_refused(self) -> None:
        tag = b'<row r="1" ' + b'a="b" ' * 600 + b">"
        data = _minimal_archive(b"<sheetData>" + tag + b"</row></sheetData>")
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) == (
            "unsafe_xml"
        )

    def test_the_longest_allowed_row_tag_fits_the_tail(self) -> None:
        prefix_and_name = 1 + _xlsx_safety._MAX_PREFIX + len("row") + 1
        longest = prefix_and_name + _xlsx_safety._MAX_ROW_TAG + 1
        assert longest < _xlsx_safety._ROW_TAIL

    def test_a_real_row_start_tag_passes(self) -> None:
        tag = b'<x:row r="7" spans="1:91" s="1" customFormat="1" ht="15" x14ac:dyDescent="0.25">'
        data = _minimal_archive(b"<sheetData>" + tag + b"</x:row></sheetData>")
        assert _xlsx_safety.scan_worksheet_rows(data, "xl/worksheets/sheet1.xml", 100) is None


def _with_formula(xml: str) -> str:
    assert "<v>" in xml
    return xml.replace("<v>", "<f>1+1</f><v>", 1)


def _reencoded_sheet(data: bytes, encoding: str, bom: bytes) -> bytes:
    """The workbook with sheet1.xml holding a formula and saved in another encoding."""
    parts = members(data)
    xml = _with_formula(parts["xl/worksheets/sheet1.xml"].decode())
    xml = re.sub(r"encoding=[\"'][^\"']*[\"']", 'encoding="UTF-16"', xml, count=1)
    parts["xl/worksheets/sheet1.xml"] = bom + xml.encode(encoding)
    return zip_of(parts)


class TestWideEncodings:
    """UTF-16 and UTF-32 put NULs between ASCII characters, hiding <f> from every byte pattern,
    yet the XML parser reads them. Worksheet and other XML parts must be single-byte-ASCII
    compatible: a UTF-16/32 BOM or any NUL byte is unsafe_xml."""

    @pytest.mark.parametrize(
        "encoding, bom",
        [
            ("utf-16-le", b"\xff\xfe"),
            ("utf-16-be", b"\xfe\xff"),
            ("utf-16-le", b""),
            ("utf-16-be", b""),
        ],
    )
    def test_a_utf16_worksheet_with_a_formula_is_refused(self, encoding: str, bom: bytes) -> None:
        data = _reencoded_sheet(build_workbook(), encoding, bom)
        assert _xlsx_safety.inspect_archive(data) == "unsafe_xml"
        result = parse_rvtools_xlsx(data)
        assert result.file_error is not None
        assert result.file_error.code == "unsafe_xml"

    def test_the_xml_parser_does_read_the_utf16_sheet(self) -> None:
        """The reason for the rule: openpyxl reads the hidden formula."""
        data = _reencoded_sheet(build_workbook(), "utf-16-le", b"\xff\xfe")
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
        values = [c.value for row in book["vInfo"].iter_rows() for c in row]
        book.close()
        assert "=1+1" in values

    def test_the_same_formula_in_utf8_is_found_by_the_formula_scan(self) -> None:
        data = with_sheet_xml(build_workbook(), _with_formula)
        assert _xlsx_safety.inspect_archive(data) == "formulas_not_allowed"

    @pytest.mark.parametrize(
        "bom", [b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"]
    )
    def test_a_wide_bom_on_a_worksheet_is_refused(self, bom: bytes) -> None:
        assert _xlsx_safety.inspect_archive(_minimal_archive(bom + b"<worksheet/>")) == (
            "unsafe_xml"
        )

    @pytest.mark.parametrize("offset", [0, 1, 64 * 1024 - 1, 64 * 1024, 200_000])
    def test_a_nul_byte_anywhere_in_a_worksheet_is_refused(self, offset: int) -> None:
        sheet = b" " * offset + b"\x00" + b" " * 100
        assert _xlsx_safety.inspect_archive(_minimal_archive(sheet)) == "unsafe_xml"

    @pytest.mark.parametrize("member", ["xl/workbook.xml", "[Content_Types].xml"])
    def test_other_xml_parts_are_held_to_the_same_rule(self, member: str) -> None:
        parts = {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"<workbook/>",
            "xl/worksheets/sheet1.xml": b"<worksheet/>",
        }
        parts[member] = b"\xff\xfe" + "<!DOCTYPE x>".encode("utf-16-le")
        assert _xlsx_safety.inspect_archive(zip_of(parts)) == "unsafe_xml"
        parts[member] = "<x/>".encode("utf-16-le")
        assert _xlsx_safety.inspect_archive(zip_of(parts)) == "unsafe_xml"

    def test_utf8_text_with_accents_and_a_utf8_bom_still_pass(self) -> None:
        assert (
            _xlsx_safety.inspect_archive(
                _minimal_archive(
                    "\ufeff<worksheet><c><is><t>é ü 日本</t></is></c></worksheet>".encode()
                )
            )
            is None
        )
        result = parse_rvtools_xlsx(build_workbook_with_string_cell("Café-01"))
        assert result.ok, result.file_error


class TestCsvWholeNumbersFollowTheFieldConfig:
    def _columns(self) -> RvToolsColumns:
        return RvToolsColumns.from_mapping(
            {
                "version": 1,
                "fields": {
                    "name": {"required": True, "aliases": ["VM"]},
                    "vcpu": {"required": True, "aliases": ["Cores"]},
                    "memory": {"required": True, "aliases": ["RAM GB"]},
                    "storage": {"required": True, "aliases": ["Disk MiB"], "divisor": 1024},
                    "os": {"required": True, "aliases": ["Guest OS"]},
                },
            }
        )

    def test_a_field_in_whole_units_of_a_divided_unit_must_be_whole(self) -> None:
        raw = b"VM,Cores,RAM GB,Disk MiB,Guest OS\r\na,2,4.5,10240.5,Linux\r\n"
        result = parse_csv(raw, columns=self._columns())
        assert [(e.column, e.code) for e in result.errors] == [("storage", "invalid_number")]

    def test_a_field_already_in_gb_keeps_its_decimals(self) -> None:
        raw = b"VM,Cores,RAM GB,Disk MiB,Guest OS\r\na,2,4.5,10240,Linux\r\n"
        result = parse_csv(raw, columns=self._columns())
        assert result.ok, result.errors
        assert (result.servers[0].memory_gb, result.servers[0].storage_gb) == (4.5, 10.0)
