"""openpyxl must parse workbook XML through defusedxml, never lxml.

With lxml importable, openpyxl parses workbook.xml, [Content_Types].xml and docProps through
lxml with resolve_entities=False instead of defusedxml, so the defusedxml layer of the XML
defence silently disappears for those parts. The parser refuses to run in that configuration,
and lxml must never reach the Lambda package.
"""

from __future__ import annotations

import re
from pathlib import Path

import openpyxl
import pytest

from migrateiq.core import _xlsx_safety
from migrateiq.core.inventory import parse_rvtools_xlsx
from xlsx_builders import build_workbook

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path", ["requirements-runtime.txt", "requirements-dev.txt", "pyproject.toml"]
)
def test_lxml_is_not_a_dependency(path: str) -> None:
    text = (BACKEND / path).read_text(encoding="utf-8").lower()
    assert not re.search(r"(^|[\s\"'])lxml\s*(==|>=|<=|~=|\[|$|[\s\"',])", text, re.MULTILINE)


def test_the_tests_run_with_openpyxl_on_defusedxml() -> None:
    assert openpyxl.LXML is False
    assert openpyxl.DEFUSEDXML is True
    assert _xlsx_safety.xml_defence_active()


def test_the_defence_is_off_when_openpyxl_uses_lxml(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openpyxl, "LXML", True)
    assert not _xlsx_safety.xml_defence_active()
    result = parse_rvtools_xlsx(build_workbook())
    assert result.file_error is not None
    assert result.file_error.code == "unsafe_configuration"
