"""Time the xlsx parser on the worst-case benchmark workbook.

    python benchmarks/parse_inventory.py [--runs 3] [--target-seconds 8]

Timings on a shared or virtualised machine drift, and later runs in one process can be much
slower than the first, so compare the best run and the ratio, not a single figure.

Prints the best of several runs, the cost of openpyxl on its own, the ratio between them and the
peak memory. Exits with status 1 if the best run is slower than --target-seconds. The benchmark
workbook has 5,000 rows and 120 columns (9.5 MiB, 600,000 cells), strings stored inline.
"""

from __future__ import annotations

import argparse
import io
import resource
import sys
import time
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from migrateiq.core import inventory  # noqa: E402
from xlsx_builders import BENCHMARK_COLUMNS, build_benchmark_workbook  # noqa: E402


def openpyxl_alone(data: bytes) -> float:
    started = time.perf_counter()
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    for _ in book["vInfo"].iter_rows(min_row=2, max_col=BENCHMARK_COLUMNS):
        pass
    book.close()
    return time.perf_counter() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--target-seconds", type=float, default=8.0)
    arguments = parser.parse_args()

    data = build_benchmark_workbook()
    print(f"workbook: {len(data) / 2**20:.1f} MiB")
    parses: list[float] = []
    alone: list[float] = []
    for _ in range(arguments.runs):
        alone.append(openpyxl_alone(data))
        started = time.perf_counter()
        result = inventory.parse_rvtools_xlsx(data)
        parses.append(time.perf_counter() - started)
        if not result.ok:
            print(f"FAIL: the benchmark workbook did not parse: {result.file_error}")
            return 1
    best, floor = min(parses), min(alone)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"parser           best {best:.2f}s   all {[round(t, 2) for t in parses]}")
    print(f"openpyxl alone   best {floor:.2f}s   all {[round(t, 2) for t in alone]}")
    print(
        f"ratio {best / floor:.2f}   cells visited {result.cells_visited}   peak RSS {peak:.0f} MiB"
    )
    if best > arguments.target_seconds:
        print(f"FAIL: slower than the {arguments.target_seconds}s target")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
