"""Helpers shared by the inventory tests."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence

from migrateiq.core.inventory import (
    MAX_CELL_LENGTH,
    ParseResult,
    Server,
)

CSV_HEADER = (
    "name,os,vcpu,memory_gb,storage_gb,cpu_utilisation_pct,memory_utilisation_pct,environment"
)
CSV_COLUMNS = CSV_HEADER.split(",")


def csv_row(
    name: str = "web-01",
    os: str = "Ubuntu 22.04",
    vcpu: str = "4",
    memory_gb: str = "16",
    storage_gb: str = "100",
    cpu: str = "35",
    memory: str = "50",
    environment: str = "production",
) -> list[str]:
    return [name, os, vcpu, memory_gb, storage_gb, cpu, memory, environment]


def to_csv(rows: Iterable[Sequence[str]], header: str | None = CSV_HEADER) -> bytes:
    """Join cells with commas. Cells containing commas or quotes must be quoted by the caller."""
    lines = [] if header is None else [header]
    lines.extend(",".join(row) for row in rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


FORBIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def assert_server_invariants(server: Server) -> None:
    """Whatever the input, an accepted Server is well formed."""
    assert 1 <= server.vcpu <= 1024
    assert 4 / 1024 <= server.memory_gb <= 24576  # 4 MiB is vSphere's smallest VM
    assert 0 <= server.storage_gb <= 1_000_000
    for util in (server.cpu_utilisation_pct, server.memory_utilisation_pct):
        assert util is None or 0 <= util <= 100
    for text in (server.name, server.os):
        assert len(text) <= MAX_CELL_LENGTH
        assert unicodedata.is_normalized("NFC", text)
        assert not any(unicodedata.category(ch) in FORBIDDEN_CATEGORIES for ch in text)
        assert text == "" or text[0] not in "=+-@\t\r"
        assert text.strip() == "" or text.strip()[0] not in "=+-@"
    assert server.name


def assert_result_well_formed(result: ParseResult) -> None:
    assert isinstance(result, ParseResult)
    if result.file_error is not None:
        assert result.servers == ()
    for server in result.servers:
        assert_server_invariants(server)
    for error in result.errors:
        assert error.row >= 1
        assert error.code
