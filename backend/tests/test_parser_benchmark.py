"""Parser speed on the worst workbook the limits allow.

The benchmark workbook has 5,000 rows and 120 columns (600,000 cells) in 9.5 MiB, close to the
10 MiB limit, with the columns the parser uses spread across the sheet and strings stored inline,
which is the slowest accepted format to read.

Measured on a developer machine: about 6 seconds, of which about 0.3 is the archive safety scan,
about 1.7 is openpyxl opening the workbook and about 4.6 is openpyxl reading the cells. Nearly
all of that is openpyxl parsing the XML of every cell, which no change in our own code removes:
reading only the columns we use and detecting formulas at archive level moved the total by 2 to 3
percent. See docs/assessment-flow.md.

A wall clock threshold would fail on slow CI runners, so the test compares the parser with
openpyxl opening the same workbook and iterating every cell on the same machine. That is the
work openpyxl must do whatever we ask of it, so the parser may add the safety scan and its own
checks on top, but a large increase over it means our code regressed. The absolute ceiling is
only a sanity check. benchmarks/parse_inventory.py prints the real numbers.
"""

from __future__ import annotations

import io
import time

import openpyxl
import pytest

from migrateiq.core import inventory
from xlsx_builders import (
    BENCHMARK_COLUMNS,
    BENCHMARK_ROWS,
    build_benchmark_workbook,
)

MAXIMUM_RATIO = 1.35
ABSOLUTE_CEILING_SECONDS = 25.0

pytestmark = pytest.mark.benchmark


@pytest.fixture(scope="module")
def workbook() -> bytes:
    return build_benchmark_workbook()


def _openpyxl_alone_seconds(data: bytes) -> float:
    """What openpyxl needs to open the workbook and walk every cell, with none of our code."""
    started = time.perf_counter()
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    for _ in book["vInfo"].iter_rows(min_row=2, max_col=BENCHMARK_COLUMNS):
        pass
    book.close()
    return time.perf_counter() - started


def test_the_benchmark_workbook_is_the_worst_case_the_limits_allow(workbook: bytes) -> None:
    assert 9 * 1024 * 1024 <= len(workbook) <= inventory.MAX_XLSX_BYTES
    assert BENCHMARK_ROWS * BENCHMARK_COLUMNS == 600_000


def test_the_parser_stays_close_to_what_openpyxl_costs_on_its_own(workbook: bytes) -> None:
    baseline = _openpyxl_alone_seconds(workbook)
    started = time.perf_counter()
    result = inventory.parse_rvtools_xlsx(workbook)
    parse = time.perf_counter() - started
    assert result.ok
    assert len(result.servers) == BENCHMARK_ROWS
    assert result.cells_visited == BENCHMARK_ROWS * BENCHMARK_COLUMNS + BENCHMARK_COLUMNS
    ratio = parse / baseline
    print(f"\nparse {parse:.2f}s, openpyxl alone {baseline:.2f}s, ratio {ratio:.2f}")
    assert ratio <= MAXIMUM_RATIO, f"{parse:.2f}s against {baseline:.2f}s"
    assert parse < ABSOLUTE_CEILING_SECONDS
