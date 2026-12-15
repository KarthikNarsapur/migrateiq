"""Hostile CSV input: formula injection, bad encodings, unicode tricks, absurd numbers, fuzzing."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest

from core_helpers import (
    CSV_HEADER,
    assert_result_well_formed,
    csv_row,
    to_csv,
)
from migrateiq.core.inventory import Environment, parse_csv

TEXT_COLUMNS = {"name": 0, "os": 1}


def _row_with(column: str, value: str) -> list[str]:
    row = csv_row()
    index = [
        "name",
        "os",
        "vcpu",
        "memory_gb",
        "storage_gb",
        "cpu_utilisation_pct",
        "memory_utilisation_pct",
        "environment",
    ].index(column)
    row[index] = value
    return row


def _quoted(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


FORMULA_PAYLOADS = [
    "=1+1",
    "=cmd|' /C calc'!A0",
    "+1+1",
    "-2+3",
    "@SUM(A1:A9)",
    "\t=1+1",
    "\r=1+1",
    " =1+1",
    "  \t+1",
    " =1+1",  # no-break space before the formula character
    '=HYPERLINK("http://evil.example/x","click")',
    "@cmd",
    "-cmd",
]


class TestFormulaInjection:
    @pytest.mark.parametrize("payload", FORMULA_PAYLOADS)
    @pytest.mark.parametrize("column", ["name", "os", "environment"])
    def test_formula_like_text_is_rejected(self, payload: str, column: str) -> None:
        raw = to_csv([_row_with(column, _quoted(payload))])
        result = parse_csv(raw)
        assert result.servers == ()
        assert [(e.row, e.column) for e in result.errors] == [(2, column)]
        assert result.errors[0].code in {"formula_like", "invalid_environment"}

    @pytest.mark.parametrize("payload", FORMULA_PAYLOADS)
    @pytest.mark.parametrize(
        "column",
        ["vcpu", "memory_gb", "storage_gb", "cpu_utilisation_pct", "memory_utilisation_pct"],
    )
    def test_formula_like_numbers_are_rejected(self, payload: str, column: str) -> None:
        result = parse_csv(to_csv([_row_with(column, _quoted(payload))]))
        assert result.servers == ()
        assert [(e.row, e.column) for e in result.errors] == [(2, column)]

    def test_a_formula_in_one_row_does_not_poison_the_others(self) -> None:
        result = parse_csv(to_csv([csv_row("ok-1"), _row_with("name", "=1+1"), csv_row("ok-2")]))
        assert [s.name for s in result.servers] == ["ok-1", "ok-2"]
        assert [e.row for e in result.errors] == [3]

    def test_a_formula_character_inside_text_is_fine(self) -> None:
        result = parse_csv(to_csv([_row_with("name", "web=01+a@b-c")]))
        assert result.ok
        assert result.servers[0].name == "web=01+a@b-c"

    def test_payloads_never_appear_in_errors(self) -> None:
        payload = "=cmd|' /C calc'!A0"
        result = parse_csv(to_csv([_row_with("name", _quoted(payload))]))
        assert payload not in repr(result)


class TestEncodingAndStructure:
    def test_invalid_utf8(self) -> None:
        result = parse_csv(CSV_HEADER.encode() + b"\n\xff\xfe\xfa,x,1,1,1,,,\n")
        assert result.file_error is not None
        assert result.file_error.code == "invalid_encoding"

    def test_utf16_is_not_accepted(self) -> None:
        result = parse_csv((CSV_HEADER + "\n" + ",".join(csv_row()) + "\n").encode("utf-16"))
        assert result.file_error is not None
        assert result.file_error.code == "invalid_encoding"

    def test_nul_bytes_anywhere_are_rejected(self) -> None:
        raw = to_csv([csv_row("web-01")]).replace(b"web-01", b"web\x00-01")
        result = parse_csv(raw)
        assert result.file_error is not None
        assert result.file_error.code == "invalid_encoding"

    def test_unterminated_quote_does_not_raise(self) -> None:
        result = parse_csv((CSV_HEADER + '\n"unterminated,Ubuntu,4,16,100,,,\n').encode())
        assert_result_well_formed(result)
        assert result.servers == ()

    def test_enormous_field_does_not_raise(self) -> None:
        raw = (CSV_HEADER + "\n" + "a" * 2_000_000 + ",x,1,1,1,,,\n").encode()
        started = time.perf_counter()
        result = parse_csv(raw)
        assert time.perf_counter() - started < 5
        assert_result_well_formed(result)
        assert result.servers == ()

    def test_quote_in_the_middle_of_an_unquoted_field(self) -> None:
        result = parse_csv((CSV_HEADER + '\nab"c,Ubuntu,4,16,100,,,\n').encode())
        assert_result_well_formed(result)

    def test_embedded_newline_in_a_quoted_name_is_a_control_character_error(self) -> None:
        result = parse_csv(to_csv([_row_with("name", '"line1\nline2"')]))
        assert result.servers == ()
        assert result.errors[0].code == "control_characters"


class TestUnicodeAndControlCharacters:
    @pytest.mark.parametrize(
        ("label", "value"),
        [
            ("bidi override", "web‮01"),
            ("bidi isolate", "web⁦01"),
            ("zero width space", "web​01"),
            ("zero width joiner", "web‍01"),
            ("byte order mark inside", "web﻿01"),
            ("soft hyphen", "web­01"),
            ("line separator", "web 01"),
            ("paragraph separator", "web 01"),
            ("C0 control", "web\x0701"),
            ("escape", "web\x1b[31m01"),
            ("C1 control", "web\x8501"),
            ("DEL", "web\x7f01"),
            ("private use", "web01"),
            ("lone surrogate", "web\ud80001"),
            ("unassigned", "web͸01"),
            ("backspace", "web\x0801"),
        ],
    )
    def test_dangerous_code_points_are_rejected(self, label: str, value: str) -> None:
        raw = (CSV_HEADER + "\n" + ",".join(_row_with("name", _quoted(value))) + "\n").encode(
            "utf-8", errors="surrogatepass"
        )
        result = parse_csv(raw)
        assert result.servers == (), label
        assert_result_well_formed(result)

    def test_ordinary_non_latin_names_are_accepted(self) -> None:
        names = ["サーバー01", "сервер-1", "serveur-é", "خادم-1", "中文-01"]
        result = parse_csv(to_csv([csv_row(name) for name in names]))
        assert result.ok
        assert [s.name for s in result.servers] == names

    def test_names_are_normalised_to_nfc(self) -> None:
        decomposed = "café"  # e + combining acute
        result = parse_csv(to_csv([csv_row(decomposed)]))
        assert result.ok
        assert result.servers[0].name == "café"

    def test_combining_mark_flood_is_bounded_by_the_cell_limit(self) -> None:
        result = parse_csv(to_csv([csv_row("a" + "́" * 5000)]))
        assert result.servers == ()
        assert result.errors[0].code == "cell_too_long"

    def test_homoglyph_names_are_accepted_as_distinct_text(self) -> None:
        # Not a security boundary: names are labels, kept as given (NFC) and escaped on output.
        result = parse_csv(to_csv([csv_row("admin"), csv_row("аdmin")]))
        assert [s.name for s in result.servers] == ["admin", "аdmin"]


class TestNegativeAndAbsurdNumbers:
    @pytest.mark.parametrize(
        "value",
        [
            "-1",
            "-0",
            "-4",
            "+4",
            "0",
            "1025",
            "1e3",
            "1E3",
            "4.5",
            "4.",
            ".5",
            "0x10",
            "0b1",
            "1_0",
            "1,0",
            "4 cores",
            "four",
            "inf",
            "-inf",
            "nan",
            "NaN",
            "Infinity",
            "99999999999999999999999999999999",
            "1e308",
            "١٢",
            "１２",
            "④",
            "²",
            "4​",
            "4\n",
            "٤",
            "٤",
        ],
    )
    def test_vcpu(self, value: str) -> None:
        result = parse_csv(to_csv([_row_with("vcpu", _quoted(value))]))
        assert result.servers == (), value
        assert [(e.row, e.column) for e in result.errors] == [(2, "vcpu")]

    @pytest.mark.parametrize(
        "value",
        [
            "-1",
            "0",
            "0.1",
            "24577",
            "1e9",
            "inf",
            "nan",
            "99999999999999999999",
            "1_000",
            "٣٢",
            "３２",
        ],
    )
    def test_memory(self, value: str) -> None:
        result = parse_csv(to_csv([_row_with("memory_gb", _quoted(value))]))
        assert result.servers == (), value
        assert [(e.row, e.column) for e in result.errors] == [(2, "memory_gb")]

    @pytest.mark.parametrize(
        "value", ["-1", "-0.5", "1000001", "1e12", "inf", "nan", "99999999999999999999999", "1,000"]
    )
    def test_storage(self, value: str) -> None:
        result = parse_csv(to_csv([_row_with("storage_gb", _quoted(value))]))
        assert result.servers == (), value
        assert [(e.row, e.column) for e in result.errors] == [(2, "storage_gb")]

    @pytest.mark.parametrize("column", ["cpu_utilisation_pct", "memory_utilisation_pct"])
    @pytest.mark.parametrize(
        "value", ["-0.1", "-1", "100.01", "101", "1000", "1e2", "inf", "nan", "50%", "5 0"]
    )
    def test_utilisation(self, column: str, value: str) -> None:
        result = parse_csv(to_csv([_row_with(column, _quoted(value))]))
        assert result.servers == (), value
        assert [(e.row, e.column) for e in result.errors] == [(2, column)]

    @pytest.mark.parametrize(
        ("column", "value"),
        [
            ("vcpu", "1"),
            ("vcpu", "1024"),
            ("vcpu", "007"),
            ("memory_gb", "0.25"),
            ("memory_gb", "24576"),
            ("storage_gb", "0"),
            ("storage_gb", "1000000"),
            ("cpu_utilisation_pct", "0"),
            ("cpu_utilisation_pct", "100"),
            ("memory_utilisation_pct", "99.99"),
        ],
    )
    def test_boundary_values_are_accepted(self, column: str, value: str) -> None:
        result = parse_csv(to_csv([_row_with(column, value)]))
        assert result.ok, (column, value)

    def test_a_very_long_digit_string_is_rejected_quickly(self) -> None:
        started = time.perf_counter()
        result = parse_csv(to_csv([_row_with("vcpu", "9" * 200)]))
        assert time.perf_counter() - started < 1
        assert result.servers == ()

    def test_environment_values_outside_the_allowed_list(self) -> None:
        for value in ("moon", "prod; DROP TABLE", "production2", "рrod"):
            result = parse_csv(to_csv([_row_with("environment", value)]))
            assert [e.code for e in result.errors] == ["invalid_environment"], value
        assert Environment.UNSPECIFIED.value == "unspecified"


class TestNeverRaises:
    def test_random_mutations_of_a_valid_file(self) -> None:
        base = to_csv([csv_row(f"srv-{n}") for n in range(20)])
        rng = random.Random(20260101)  # noqa: S311 - deterministic fuzzing, not cryptography
        for _ in range(300):
            data = bytearray(base)
            for _ in range(rng.randint(1, 12)):
                kind = rng.choice(["flip", "drop", "insert", "truncate"])
                if not data:
                    break
                position = rng.randrange(len(data))
                if kind == "flip":
                    data[position] = rng.randrange(256)
                elif kind == "drop":
                    del data[position]
                elif kind == "insert":
                    data.insert(position, rng.randrange(256))
                else:
                    del data[position:]
            assert_result_well_formed(parse_csv(bytes(data)))

    @pytest.mark.parametrize(
        "data", [b"\x00" * 100, b"\xff" * 100, b'"' * 1000, b"," * 1000, b"\r" * 50]
    )
    def test_garbage(self, data: bytes) -> None:
        assert_result_well_formed(parse_csv(data))

    @pytest.mark.parametrize("value", [bytearray(b"name\n"), memoryview(b"name\n")])
    def test_other_bytes_like_inputs(self, value: Any) -> None:
        assert_result_well_formed(parse_csv(value))
