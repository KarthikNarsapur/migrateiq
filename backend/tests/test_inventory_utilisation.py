"""CPU and memory utilisation from the vCPU and vMemory tabs of an RVTools export.

CPU: Overall / Max (MHz) of the vCPU tab. Memory: Consumed / Size MiB of the vMemory tab. Both
are a point-in-time sample, joined to vInfo by VM ID (with VI SDK UUID when both tabs have it),
otherwise by VM name, and never for an ambiguous key. All data is synthetic.
"""

from __future__ import annotations

from typing import Any

import pytest

from migrateiq.core import inventory
from migrateiq.core.inventory import UtilisationSource, parse_csv, parse_rvtools_xlsx
from rvtools_builders import (
    VCPU_SHORT,
    VINFO_4X,
    VMEMORY_SHORT,
    Vm,
    build_rvtools_workbook,
    vinfo_csv,
)
from xlsx_builders import members, rewrite_zip

TABS = ["vCPU", "vMemory", "vDisk", "vPartition"]


def _vm(name: str, n: int, **kwargs: Any) -> Vm:
    return Vm(name, vm_id=f"vm-{1000 + n}", **kwargs)


def _parse(vms: list[Vm], **kwargs: Any) -> Any:
    kwargs.setdefault("other_tabs", TABS)
    result = parse_rvtools_xlsx(build_rvtools_workbook(vms, **kwargs))
    assert result.file_error is None, result.file_error
    return result


def _util(result: Any) -> dict[str, tuple[float | None, float | None, str]]:
    return {
        s.name: (s.cpu_utilisation_pct, s.memory_utilisation_pct, s.utilisation_source.value)
        for s in result.servers
    }


class TestValues:
    def test_cpu_is_overall_over_max_and_memory_is_consumed_over_size(self) -> None:
        vms = [
            _vm(
                "a",
                1,
                cpu_max_mhz=153600,
                cpu_overall_mhz=98000,
                memory_mib=524288,
                mem_consumed_mib=489402,
                mem_active_mib=477102,
            ),
            _vm("b", 2, cpu_max_mhz=9600, cpu_overall_mhz=0, mem_consumed_mib=4096),
        ]
        result = _parse(vms)
        assert _util(result) == {
            "a": (63.81, 93.35, "rvtools_snapshot"),  # 63.80.. and 93.34.. rounded up
            "b": (0.0, 25.0, "rvtools_snapshot"),
        }
        assert result.utilisation_matched == 2

    def test_values_above_the_maximum_are_capped_at_100(self) -> None:
        """Overall can exceed Max with turbo boost; Consumed can exceed Size briefly."""
        result = _parse([_vm("a", 1, cpu_overall_mhz=12000, mem_consumed_mib=17000)])
        assert _util(result)["a"][:2] == (100.0, 100.0)

    @pytest.mark.parametrize("power", ["poweredOff", "suspended", ""])
    def test_vms_that_are_not_powered_on_get_no_utilisation(self, power: str) -> None:
        """Their counters read zero, which would size them down to the floor."""
        result = _parse([_vm("off", 1, power=power)])
        assert _util(result)["off"] == (None, None, "none")
        assert result.utilisation_matched == 0

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("cpu_max_mhz", 0),
            ("cpu_max_mhz", ""),
            ("cpu_max_mhz", "-1"),
            ("cpu_overall_mhz", "n/a"),
            ("cpu_overall_mhz", " 2400 MHz"),
        ],
    )
    def test_a_bad_cpu_value_leaves_cpu_unknown_without_failing_the_file(
        self, field: str, value: Any
    ) -> None:
        result = _parse([_vm("a", 1, **{field: value}), _vm("b", 2)])
        assert result.ok
        assert _util(result)["a"][0] is None
        assert _util(result)["a"][1] == 50.0  # memory still read
        assert _util(result)["b"][0] == 25.0

    @pytest.mark.parametrize(
        ("field", "value"),
        [("mem_size_mib", 0), ("mem_consumed_mib", "lots"), ("mem_consumed_mib", "")],
    )
    def test_a_bad_memory_value_leaves_memory_unknown(self, field: str, value: Any) -> None:
        result = _parse([_vm("a", 1, **{field: value})])
        assert _util(result)["a"] == (25.0, None, "rvtools_snapshot")

    def test_without_the_tabs_there_is_no_utilisation(self) -> None:
        result = _parse([_vm("a", 1)], other_tabs=["vDisk"])
        assert _util(result)["a"] == (None, None, "none")

    def test_a_tab_missing_its_columns_is_ignored(self) -> None:
        result = _parse([_vm("a", 1)], vcpu_headers=["VM", "CPUs"], vmemory_headers=["VM"])
        assert _util(result)["a"] == (None, None, "none")

    def test_one_tab_alone_is_enough_for_its_own_figure(self) -> None:
        result = _parse([_vm("a", 1)], other_tabs=["vMemory"])
        assert _util(result)["a"] == (None, 50.0, "rvtools_snapshot")

    def test_a_vinfo_csv_has_no_utilisation(self) -> None:
        result = parse_csv(vinfo_csv([_vm("a", 1)]))
        assert result.ok
        assert result.servers[0].utilisation_source is UtilisationSource.NONE
        assert result.servers[0].cpu_utilisation_pct is None


class TestJoin:
    def test_joined_by_vm_id_even_when_names_repeat(self) -> None:
        vms = [
            _vm("same", 1, cpu_overall_mhz=960),
            _vm("same", 2, cpu_overall_mhz=4800, vcenter="vcenter-b"),
        ]
        assert [s.cpu_utilisation_pct for s in _parse(vms).servers] == [10.0, 50.0]

    def test_vm_id_is_qualified_by_the_vcenter_uuid(self) -> None:
        """VM IDs (vm-123) are unique only inside one vCenter."""
        vms = [
            Vm(
                "a",
                vm_id="vm-7",
                sdk_uuid="aaaaaaaa-0000-4000-8000-000000000001",
                cpu_overall_mhz=960,
            ),
            Vm(
                "b",
                vm_id="vm-7",
                sdk_uuid="bbbbbbbb-0000-4000-8000-000000000002",
                cpu_overall_mhz=4800,
            ),
        ]
        assert [s.cpu_utilisation_pct for s in _parse(vms).servers] == [10.0, 50.0]

    def test_a_duplicate_key_gets_no_utilisation(self) -> None:
        vms = [Vm("a", vm_id="vm-7"), Vm("b", vm_id="vm-7"), _vm("c", 3)]
        util = _util(_parse(vms))
        assert util["a"] == util["b"] == (None, None, "none")
        assert util["c"][0] == 25.0

    def test_falls_back_to_the_name_when_the_tabs_have_no_vm_id(self) -> None:
        vms = [_vm("a", 1, cpu_overall_mhz=4800), _vm("b", 2)]
        result = _parse(vms, vcpu_headers=VCPU_SHORT, vmemory_headers=VMEMORY_SHORT)
        assert _util(result) == {
            "a": (50.0, 50.0, "rvtools_snapshot"),
            "b": (25.0, 50.0, "rvtools_snapshot"),
        }

    def test_a_repeated_name_is_never_joined_by_name(self) -> None:
        vms = [_vm("dup", 1), _vm("dup", 2), _vm("ok", 3)]
        result = _parse(vms, vcpu_headers=VCPU_SHORT, vmemory_headers=VMEMORY_SHORT)
        assert [s.utilisation_source.value for s in result.servers] == [
            "none",
            "none",
            "rvtools_snapshot",
        ]

    def test_a_template_sharing_a_name_with_a_vm_makes_the_name_ambiguous(self) -> None:
        vms = [_vm("img", 1, template="True"), _vm("img", 2)]
        result = _parse(vms, vcpu_headers=VCPU_SHORT, vmemory_headers=VMEMORY_SHORT)
        assert _util(result) == {"img": (None, None, "none")}

    def test_a_blank_vm_id_does_not_fall_back_to_the_name(self) -> None:
        result = _parse([Vm("a", vm_id="")])
        assert _util(result)["a"] == (None, None, "none")


class TestLimitsAndSafety:
    def test_a_vcpu_tab_over_the_row_limit_rejects_the_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inventory, "MAX_SCAN_ROWS", 40)
        data = build_rvtools_workbook([_vm("a", 1)], other_tabs=["vCPU"])
        part = "xl/worksheets/sheet2.xml"
        sheet = members(data)[part].decode()
        far = '<row r="500"><c r="A500" t="inlineStr"><is><t>far</t></is></c></row>'
        patched = rewrite_zip(
            data, replace={part: sheet.replace("</sheetData>", far + "</sheetData>").encode()}
        )
        assert parse_rvtools_xlsx(patched).file_error.code == "too_many_rows"

    def test_a_vcpu_tab_too_wide_rejects_the_file(self) -> None:
        wide = [*VCPU_SHORT, *[f"x{n}" for n in range(inventory.MAX_XLSX_COLUMNS)]]
        data = build_rvtools_workbook([_vm("a", 1)], other_tabs=["vCPU"], vcpu_headers=wide)
        assert parse_rvtools_xlsx(data).file_error.code == "too_many_columns"

    def test_a_formula_in_the_vcpu_tab_rejects_the_file(self) -> None:
        data = build_rvtools_workbook([_vm("a", 1, cpu_overall_mhz="=9600/2")], other_tabs=["vCPU"])
        assert parse_rvtools_xlsx(data).file_error.code == "formulas_not_allowed"

    def test_utilisation_values_never_appear_in_errors(self) -> None:
        result = _parse([_vm("a", 1, cpu_overall_mhz="SECRET-MARKER-42")])
        assert "SECRET-MARKER-42" not in repr(result)

    def test_the_template_csv_marks_its_utilisation_as_declared(self) -> None:
        from core_helpers import csv_row, to_csv

        result = parse_csv(to_csv([csv_row("a"), csv_row("b", cpu="", memory="")]))
        assert [s.utilisation_source for s in result.servers] == [
            UtilisationSource.DECLARED,
            UtilisationSource.NONE,
        ]


class TestInUseStorage:
    def test_in_use_storage_is_exposed_from_vinfo(self) -> None:
        result = _parse([_vm("a", 1, in_use_mib=61440)])
        assert result.servers[0].storage_in_use_gb == 60.0
        assert result.servers[0].storage_gb == 100.0  # the basis is unchanged

    def test_a_bad_in_use_value_is_unknown_not_an_error(self) -> None:
        result = _parse([_vm("a", 1, in_use_mib="?")])
        assert result.ok
        assert result.servers[0].storage_in_use_gb is None

    def test_the_csv_vinfo_layout_exposes_it_too(self) -> None:
        result = parse_csv(vinfo_csv([_vm("a", 1, in_use_mib=10240)], headers=VINFO_4X))
        assert result.servers[0].storage_in_use_gb == 10.0


class TestReviewFindings:
    def test_the_control_a_unique_vm_id_with_the_tab_row_is_joined(self) -> None:
        vms = [Vm("a", vm_id="vm-1"), Vm("b", vm_id="vm-2")]
        result = _parse(vms, tab_vms=vms[1:])
        assert [s.utilisation_source.value for s in result.servers] == [
            "none",
            "rvtools_snapshot",
        ]

    def test_a_vm_id_repeated_in_vinfo_gets_no_utilisation_even_if_the_tab_has_it_once(
        self,
    ) -> None:
        """Two vCenters without VI SDK UUID can both have vm-1; the tab row belongs to only one."""
        headers = [h for h in VINFO_4X if h != "VI SDK UUID"]
        vms = [Vm("a", vm_id="vm-1"), Vm("b", vm_id="vm-1")]
        data = build_rvtools_workbook(
            vms, headers=headers, other_tabs=["vCPU", "vMemory"], tab_vms=vms[1:]
        )
        result = parse_rvtools_xlsx(data)
        assert result.file_error is None
        assert [s.utilisation_source.value for s in result.servers] == ["none", "none"]

    def test_a_template_sharing_the_vm_id_makes_it_ambiguous(self) -> None:
        vms = [Vm("img", vm_id="vm-1", template="True"), Vm("a", vm_id="vm-1")]
        result = _parse(vms, tab_vms=vms[1:])
        assert _util(result) == {"a": (None, None, "none")}

    def test_an_error_row_sharing_the_vm_id_makes_it_ambiguous(self) -> None:
        vms = [Vm("bad", vm_id="vm-1", cpus=0), Vm("a", vm_id="vm-1")]
        result = parse_rvtools_xlsx(
            build_rvtools_workbook(vms, other_tabs=["vCPU", "vMemory"], tab_vms=vms[1:])
        )
        assert [s.name for s in result.servers] == ["a"]
        assert result.servers[0].utilisation_source.value == "none"

    @pytest.mark.parametrize("value", [-500, -0.5, -1e-9])
    def test_negative_counters_give_no_utilisation(self, value: Any) -> None:
        result = _parse([_vm("a", 1, cpu_overall_mhz=value, mem_consumed_mib=value)])
        assert _util(result)["a"] == (None, None, "none")

    @pytest.mark.parametrize("value", [-9600, -0.5])
    def test_a_negative_maximum_gives_no_utilisation(self, value: Any) -> None:
        result = _parse([_vm("a", 1, cpu_max_mhz=value, mem_size_mib=value)])
        assert _util(result)["a"] == (None, None, "none")

    @pytest.mark.parametrize("value", [-1, -1024.5])
    def test_negative_numeric_cells_are_refused_in_vinfo(self, value: Any) -> None:
        result = parse_rvtools_xlsx(
            build_rvtools_workbook([Vm("a", total_disk_mib=value)], other_tabs=[])
        )
        assert result.servers == ()
        assert [(e.column, e.code) for e in result.errors] == [("storage", "out_of_range")]

    def test_negative_in_use_storage_is_unknown(self) -> None:
        result = _parse([_vm("a", 1, in_use_mib=-0.5)])
        assert result.servers[0].storage_in_use_gb is None

    @pytest.mark.parametrize("value", [-0.0, -1, -1e-300])
    def test_negative_spreadsheet_numbers_are_refused(self, value: Any) -> None:
        with pytest.raises(inventory._BadCellError) as excinfo:
            inventory._decimal(value)
        assert excinfo.value.code == "out_of_range"

    def test_a_stored_negative_zero_is_refused(self) -> None:
        """openpyxl's writer turns -0.0 into "-0" (read back as 0); other writers keep -0.0."""
        data = build_rvtools_workbook([_vm("a", 1, total_disk_mib=77777)], other_tabs=[])
        sheet = members(data)["xl/worksheets/sheet1.xml"].decode()
        assert "<v>77777</v>" in sheet
        patched = rewrite_zip(
            data,
            replace={
                "xl/worksheets/sheet1.xml": sheet.replace("<v>77777</v>", "<v>-0.0</v>").encode()
            },
        )
        result = parse_rvtools_xlsx(patched)
        assert result.servers == ()
        assert [(e.column, e.code) for e in result.errors] == [("storage", "out_of_range")]

    @pytest.mark.parametrize(("part", "whole"), [("-0.0", 100), (-1, 100), (5, "-0.0"), (5, -1)])
    def test_percent_refuses_negatives(self, part: Any, whole: Any) -> None:
        part = -0.0 if part == "-0.0" else part
        whole = -0.0 if whole == "-0.0" else whole
        assert inventory._percent(part, whole) is None


class TestNumericKeys:
    def test_a_numeric_and_a_text_vm_id_that_read_the_same_are_ambiguous(self) -> None:
        vms = [Vm("a", vm_id="1234"), Vm("b", vm_id=1234)]
        result = _parse(vms, tab_vms=vms[1:])
        assert [s.utilisation_source.value for s in result.servers] == ["none", "none"]

    def test_a_numeric_vm_id_joins_when_unique(self) -> None:
        vms = [Vm("a", vm_id=1234), Vm("b", vm_id=99)]
        result = _parse(vms)
        assert [s.utilisation_source.value for s in result.servers] == [
            "rvtools_snapshot",
            "rvtools_snapshot",
        ]

    def test_a_numeric_name_counts_against_the_same_text_name(self) -> None:
        """A numeric VM cell is a row error, but it still makes the text name ambiguous."""
        vms = [_vm("1234", 1), Vm(1234, vm_id="vm-2")]  # type: ignore[arg-type]
        result = _parse(vms, vcpu_headers=VCPU_SHORT, vmemory_headers=VMEMORY_SHORT)
        assert [s.name for s in result.servers] == ["1234"]
        assert result.servers[0].utilisation_source.value == "none"
