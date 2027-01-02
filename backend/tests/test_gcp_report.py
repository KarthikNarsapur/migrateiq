"""The PDF and the CSV of a Google Cloud to AWS assessment (core/gcp_report.py).

The stored document here is the example of docs/gcp-assessment-api.md, whose fields
test_gcp_estate_assessment.py compares with a real answer.
"""

from __future__ import annotations

import json
import re
import time
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core import (
    azure_words,
    estate_move,
    gcp_inventory,
    gcp_move,
    gcp_report,
    gcp_words,
    sizing,
)
from migrateiq.core.account_report import MAX_PDF_ROWS
from migrateiq.core.aws_costs import MIN_HISTORY_HOURS
from migrateiq.core.aws_move import MIN_PRICED_SHARE, MIN_REAL_TO_LIST
from migrateiq.core.gcp_move import Kind, NoSaving, Note, OtherCost, Reason
from migrateiq.core.gcp_report import build_gcp_reports
from migrateiq.core.report import FORMULA_TRIGGERS, ReportRefusedError, Reports, source_note
from migrateiq.services.gcp_estate import _NOT_IN_TOTAL
from report_helpers import GENERATED_AT, csv_cells, pdf_objects, pdf_text

DOC = Path(__file__).parents[2] / "docs" / "gcp-assessment-api.md"

# Where each code of the calculation and of the file gets its words.
WORDS: dict[str, set[str]] = {
    "KIND": set(Kind),
    "AWS_SERVICE": set(Kind),
    "REASON": set(Reason),
    "NOTE": set(Note),
    "NO_SAVING": set(NoSaving),
    "NOT_PRICED": set(gcp_move.NOT_PRICED),
    "BESIDE": set(_NOT_IN_TOTAL),
    "OTHER_COST": set(OtherCost) - set(_NOT_IN_TOTAL),
    "UNREAD": set(gcp_inventory.PARTS),
    "WARNING": {
        value for name, value in vars(gcp_inventory).items() if name.startswith("WARNING_")
    },
    "COST_STATUS": {*gcp_inventory.WITH_LINES, *gcp_inventory.WITHOUT_LINES},
    # docs/gcp-inventory-format.md and docs/gcp-assessment-api.md.
    "COMMITMENT": {"machine", "licence", "unknown"},
    "MOVE_UNAVAILABLE": {"prices_unavailable", "no_resources", "calculation_failed"},
    "CONFIDENCE": {"high", "medium", "low"} | set(sizing.Confidence),
}


def document() -> dict[str, Any]:
    found = re.search(r"```json\n(.*?)```", DOC.read_text(), re.DOTALL)
    assert found is not None
    answer = json.loads(found[1])
    return {
        "assessment_id": answer["assessment_id"],
        "kind": "gcp_estate",
        "customer_presentable": True,
        "pricing_source": "gcp-billing-export",
        "advice_pricing_source": "aws-price-list",
        "gcp": answer["gcp"],
    }


def without_move(code: str = "prices_unavailable") -> dict[str, Any]:
    made = document()
    made["gcp"] |= {"move": None, "move_unavailable": code}
    del made["advice_pricing_source"]
    return made


def item(**changes: Any) -> dict[str, Any]:
    one = document()["gcp"]["move"]["items"][0]
    assert isinstance(one, dict)
    return one | changes


def build(made: dict[str, Any]) -> Reports:
    reports = build_gcp_reports(made, generated_at=GENERATED_AT)
    pdf_objects(reports.pdf)  # a strict reader: raises if the file is broken
    return reports


def text_of(reports: Reports) -> str:
    return " ".join(pdf_text(reports.pdf))


def rows_of(reports: Reports, section: str | None = None) -> list[dict[str, str]]:
    header, *rows = csv_cells(reports.csv)
    found = [dict(zip(header, row, strict=True)) for row in rows]
    return [row for row in found if section in (None, row["Section"])]


def all_cells(reports: Reports) -> str:
    return "\n".join(value for row in rows_of(reports) for value in row.values())


def in_both(reports: Reports, *sentences: str) -> None:
    text, cells = text_of(reports), all_cells(reports)
    for sentence in sentences:
        assert sentence in text, sentence
        assert sentence in cells, sentence


class TestWords:
    @pytest.mark.parametrize("name", WORDS)
    def test_every_code_has_words_and_no_words_are_left_over(self, name: str) -> None:
        """A new code of the mapping fails here until core/gcp_words.py has its sentence."""
        assert set(getattr(gcp_words, name)) == WORDS[name]
        assert all(getattr(gcp_words, name).values())

    def test_every_table_and_every_enum_is_checked(self) -> None:
        tables = {name for name, value in vars(gcp_words).items() if isinstance(value, dict)}
        assert tables - {"__builtins__", "__annotations__"} == WORDS.keys()
        enums = {
            one
            for one in vars(gcp_move).values()
            if isinstance(one, type)
            and issubclass(one, StrEnum)
            and one.__module__ == gcp_move.__name__
        }
        # The last is a part of NOT_PRICED.
        assert enums == {Kind, Reason, Note, NoSaving, OtherCost, gcp_move.AlsoNotPriced}

    def test_it_has_every_name_that_the_layout_reads(self) -> None:
        # Apart from the parts of a bill that Azure does not have.
        names = {name for name in vars(azure_words) if name.isupper()}
        assert names <= vars(gcp_words).keys()

    def test_the_numbers_in_the_words_are_those_of_the_calculation(self) -> None:
        reason, note = gcp_words.REASON, gcp_words.NOTE
        for text, number in (
            (gcp_words.NO_SAVING["share_too_small"], MIN_PRICED_SHARE),
            (reason["price_far_below_cost"], MIN_REAL_TO_LIST),
        ):
            assert f" than {number:.0%}".replace("%", " percent") in text
        assert MIN_HISTORY_HOURS == 7 * 24 and "one week" in note["short_history"]
        assert estate_move.USAGE_WINDOW.days == 14 and "14 days" in note["ran_part_of_the_time"]
        for storage in (estate_move.RDS_STRIPED_GIB - 1, estate_move.RDS_STRIPED_GIB):
            iops, mibps = estate_move.rds_speed("postgres", Decimal(storage))
            assert f"{iops:,} IOPS and {mibps} MiB/s" in note["performance_not_included"]
        assert f"{estate_move.RDS_STRIPED_GIB} GiB" in note["performance_not_included"]
        assert "first five days" in reason["discount_not_final"]
        assert f"{estate_move.MAX_DATABASE_GIB // 1024} TiB" in note["storage_above_limit"]
        assert gcp_inventory.LAST_DAY_OF_CHANGES == 5
        assert "first five days" in gcp_words.WARNING["month_not_final"]

    def test_a_bill_that_was_not_read_names_each_cause_of_the_collector(self) -> None:
        """docs/gcp-inventory-format.md, the table of `status`."""
        not_asked, error = (gcp_words.COST_STATUS[one] for one in ("not_asked", "error"))
        assert "too large" in not_asked and "1 TiB" in not_asked
        assert "does not fit into the file" in error and "again" not in error

    def test_every_code_can_be_shown(self) -> None:
        made = document()
        estate, move = made["gcp"], made["gcp"]["move"]
        move["items"] = [
            *(item(reasons=[reason], notes=[]) for reason in Reason),
            *(item(notes=[note]) for note in Note),
        ]
        move["items_count"] = len(move["items"])
        move["not_compared"] = [{"kind": "disks", "reason": one, "items": 2} for one in Reason]
        move["not_priced"] = list(gcp_move.NOT_PRICED)
        move["other_costs"] = [
            {"currency": "INR", "code": one, "amount": "1.00"} for one in gcp_words.OTHER_COST
        ]
        estate["cost"][0]["not_in_total"] = [
            {"code": one, "amount": "1.00"} for one in gcp_words.BESIDE
        ]
        estate["projects"][0]["unread"] = list(gcp_words.UNREAD)
        estate["billing_accounts"] = [
            {
                "key": f"b{n + 1}",
                "cost_status": status,
                "warnings": list(gcp_words.WARNING) if n == 0 else [],
                "other_projects": False,
            }
            for n, status in enumerate(gcp_words.COST_STATUS)
        ]
        reports = build(made)
        statuses = dict(gcp_words.COST_STATUS)
        del statuses["available"]
        in_both(
            reports,
            *gcp_words.REASON.values(),
            *gcp_words.WARNING.values(),
            *gcp_words.NOT_PRICED.values(),
            *gcp_words.OTHER_COST.values(),
            *gcp_words.BESIDE.values(),
            *statuses.values(),
        )
        cells = all_cells(reports)
        assert all(sentence in cells for sentence in gcp_words.NOTE.values())
        code = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b")
        assert code.findall(text_of(reports)) == code.findall(cells) == []

    def test_every_note_is_in_the_pdf(self) -> None:
        notes = list(Note)
        for start in range(0, len(notes), 8):
            made = document()
            made["gcp"]["move"]["items"] = [item(notes=notes[start : start + 8])]
            text = text_of(build(made))
            assert all(gcp_words.NOTE[note] in text for note in notes[start : start + 8])

    @pytest.mark.parametrize("code", NoSaving)
    def test_no_saving_has_its_reason(self, code: str) -> None:
        made = document()
        made["gcp"]["move"]["comparison"] |= {
            "no_saving": code,
            "saving_on_demand": None,
            "saving_savings_plan": None,
        }
        in_both(build(made), f"We state no saving. {gcp_words.NO_SAVING[code]}")

    def test_a_code_from_a_newer_document_gets_a_general_text(self) -> None:
        made, new = document(), "new_code"
        estate, move = made["gcp"], made["gcp"]["move"]
        estate["projects"][0]["unread"] = [new]
        estate["billing_accounts"][0] |= {"warnings": [new], "cost_status": new}
        estate["cost"][0]["not_in_total"] = [{"code": new, "amount": "1.00"}]
        move["items"] = [item(kind=new, reasons=[new], notes=[new], confidence=new)]
        move["not_compared"] = [{"kind": new, "reason": new, "items": 1}]
        move["not_priced"] = [new]
        move["other_costs"] = [{"currency": "INR", "code": new, "amount": "1.00"}]
        move["commitments"][0]["category"] = new
        move["comparison"] |= {
            "no_saving": new,
            "saving_on_demand": None,
            "saving_savings_plan": None,
        }
        reports = build(made)
        others = {
            value
            for name, value in vars(gcp_words).items()
            if name.startswith("OTHER_") and isinstance(value, str)
        }
        others -= {
            gcp_words.OTHER_PROJECTS,
            gcp_words.OTHER_AWS_SERVICE,  # only with a price and no type
            gcp_words.OTHER_CONFIDENCE,  # in lower case in the PDF
        }
        in_both(reports, *others, *gcp_words.OTHER_KIND)
        assert new not in text_of(reports) + all_cells(reports)
        in_both(build(without_move(new)), gcp_words.OTHER_MOVE_UNAVAILABLE)


class TestRefusal:
    """CLAUDE.md rule 13."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"kind": "azure_estate"},
            {"kind": None},
            {"customer_presentable": False},
            {"customer_presentable": 1},
            {"customer_presentable": None},
            {"pricing_source": "fixture"},
            {"pricing_source": "azure-cost-management"},
            {"pricing_source": None},
            {"advice_pricing_source": "fixture"},
            {"advice_pricing_source": None},
            {"gcp_pricing_source": "gcp-list-prices"},
        ],
    )
    def test_a_result_that_is_not_presentable_is_refused(self, changes: dict[str, Any]) -> None:
        with pytest.raises(ReportRefusedError):
            build(document() | changes)

    def test_totals_without_the_month_of_a_bill_are_refused(self) -> None:
        made = document()
        made["gcp"]["month"] = None
        with pytest.raises(ReportRefusedError):
            build(made)

    @pytest.mark.parametrize("source", [None, "gcp-list-prices", "azure-retail-prices"])
    def test_an_estimate_is_refused_until_there_is_a_source_for_it(self, source: Any) -> None:
        made = document() | {"gcp_pricing_source": source}
        made["gcp"]["move"]["gcp_prices_as_of"] = "2026-12-28"
        with pytest.raises(ReportRefusedError):
            build(made)

    def test_the_bill_alone_needs_no_price_list(self) -> None:
        in_both(build(without_move()), gcp_words.MOVE_UNAVAILABLE["prices_unavailable"])


class TestContent:
    def test_the_pdf_has_every_part_in_order(self) -> None:
        text = text_of(build(document()))
        places = [
            text.index(title)
            for title in (
                "MigrateIQ Google Cloud to AWS assessment",
                gcp_report.PREVIEW,
                "Today's cost, November 2026",
                "The comparison with AWS, a month",
                "Google bills a commitment until it ends",
                "What is not compared, and why",
                "What we did not analyse",
                "The items",
                "What was read from Google Cloud",
                "Only in the bill",
                "Data to move",
                "Not in any AWS price here",
                "Cost by Google Cloud service in INR",
            )
        ]
        assert places == sorted(places)

    def test_both_files_say_what_the_figures_leave_out(self) -> None:
        in_both(
            build(document()),
            gcp_report.PREVIEW,
            gcp_report.TODAY,
            source_note("Google Cloud", connected=False),
            gcp_report.ONLY_COMPARED,
            gcp_report.SHARES,
            gcp_report.NOT_ANALYSED,
            gcp_report.HIDDEN,
            gcp_report.DATA_OUT,
            gcp_report.SEE_WARNINGS,
            gcp_words.OTHER_PROJECTS,
            gcp_words.COUNTED,
            "Not read, or only in part: Spanner.",
        )

    def test_the_source_stands_between_the_total_and_the_comparison(self) -> None:
        reports = build(document())
        text, note = text_of(reports), source_note("Google Cloud", connected=False)
        assert "file" in note and "did not check" in note and "real cost" not in text
        assert text.index("Total in INR") < text.index(note) < text.index("The comparison with")
        in_both(build(without_move()), note)

    def test_a_reading_by_us_does_not_speak_of_an_uploaded_file(self) -> None:
        reports = build_gcp_reports(document(), generated_at=GENERATED_AT, connected=True)
        in_both(reports, source_note("Google Cloud", connected=True))
        assert "uploaded" not in text_of(reports) + all_cells(reports)

    def test_the_total_is_in_the_currency_and_the_comparison_in_dollars(self) -> None:
        reports = build(document())
        text = text_of(reports)
        assert "Total in INR INR 21,400.00" in text
        assert "Their cost today USD 188.24" in text
        assert "one-time credits, such as those of a free trial INR -1,000.00" in text
        assert "Not in this total: tax INR 3,672.00" in text
        beside = {row["Item"]: row for row in rows_of(reports, "Not in today's cost")}
        assert beside["tax"]["Today (last month, in the currency)"] == "3672.00"
        assert beside["tax"]["Currency"] == "INR"

    def test_running_commitments_stand_beside_the_saving(self) -> None:
        reports = build(document())
        text = text_of(reports)
        notes = "The saving does not take that off. It ends on 1 March 2028."
        in_both(reports, notes)
        saving, table = text.index("Saving, with Savings Plans"), text.index("n2-three-years")
        assert saving < text.index(notes) < table < text.index("What is not compared")
        assert "Machines, 36 months" in text and "4 vCPU, 16 GiB of memory" in text
        (row,) = rows_of(reports, "Commitment")
        assert row["Detail"] == "Ends: 1 March 2028" and row["ID"].endswith("/n2-three-years")

    def test_without_a_saving_the_commitments_do_not_speak_of_one(self) -> None:
        made = document()
        made["gcp"]["move"]["comparison"] |= {
            "no_saving": "no_usd",
            "saving_on_demand": None,
            "saving_savings_plan": None,
        }
        reports = build(made)
        in_both(
            reports,
            "We state no saving.",
            "also after a move to AWS. It ends on 1 March 2028.",
        )
        assert gcp_words.COMMITMENTS_AND_SAVING not in text_of(reports) + all_cells(reports)

    def test_several_commitments_give_the_first_and_the_last_date(self) -> None:
        made = document()
        move = made["gcp"]["move"]
        one = move["commitments"][0]
        move["commitments"] = [
            one | {"ends_at": "2027-02-01T08:00:00Z", "auto_renew": True},
            one,
            one | {"ends_at": None, "months": None, "category": "licence", "state": "creating"},
        ]
        move["spend_based_commitments"] = True
        in_both(
            build(made),
            "You have 3 commitments",
            "The first ends on 1 February 2027, the last on 1 March 2028."
            " The end date of 1 is not known.",
            "1 February 2027, and renews itself",
            "Licences, not active yet",
            "End not known",
            gcp_words.SPEND_BASED_COMMITMENTS,
        )

    def test_commitments_that_end_on_one_day_have_one_date(self) -> None:
        made = document()
        made["gcp"]["move"]["commitments"] *= 2
        in_both(build(made), "You have 2 commitments", "The end date is 1 March 2028.")

    def test_without_commitments_nothing_is_said_about_them(self) -> None:
        made = document()
        made["gcp"]["move"]["commitments"] = []
        assert "Google bills a commitment" not in text_of(build(made)) + all_cells(build(made))

    @pytest.mark.parametrize("status", sorted(gcp_inventory.WITHOUT_LINES))
    def test_a_bill_that_was_not_read_is_never_a_cost_of_zero(self, status: str) -> None:
        made = document()
        estate = made["gcp"]
        payer = {"key": "b2", "cost_status": status, "warnings": [], "other_projects": None}
        estate["billing_accounts"].append(payer)
        in_both(
            build(made),
            "This is without 1 of 2 billing accounts, whose cost is not known.",
            gcp_words.COST_STATUS[status],
        )
        estate |= {"billing_accounts": [payer], "cost": [], "month": None}
        estate["move"]["totals"] = []
        estate["projects"][0]["billing_account"] = "b2"
        text = text_of(build(made))
        assert "Total Not known" in text and "The file has no cost" in text
        assert "This is about billing account b2." in text

    def test_a_file_without_any_billing_account(self) -> None:
        made = without_move()
        made["gcp"] |= {"billing_accounts": [], "cost": [], "month": None}
        made["gcp"]["projects"][0] |= {"billing_account": None, "unread": ["billing_account"]}
        in_both(build(made), "Not read, or only in part: the billing account.")

    @pytest.mark.parametrize(
        ("part", "label"),
        [
            ("disks", "Disks"),
            ("sql_instances", "Databases"),
            ("alloydb", "Databases"),
            ("spanner_instances", "Databases"),
            ("buckets", "Buckets"),
            ("storage_used", "Buckets"),
            ("storage_used", "Databases"),
        ],
    )
    def test_what_was_not_read_is_not_0_gb(self, part: str, label: str) -> None:
        made = document()
        sizes = ("disks_gb", "databases_gb", "buckets_gb")
        made["gcp"]["move"]["data"] |= dict.fromkeys(sizes, "0.00")
        made["gcp"]["projects"][0]["unread"] = [part]
        reports = build(made)
        data = {row["Item"]: row["Size (GB)"] for row in rows_of(reports, "Data to move")}
        assert data[label] == "Not known"
        in_both(reports, f"Without what could not be read of: {gcp_words.UNREAD[part]}.")

    def test_what_we_gave_to_no_resource_is_not_called_analysed(self) -> None:
        made = document()
        made["gcp"]["move"]["not_analysed"] = []
        reports = build(made)
        in_both(reports, gcp_report.NOT_ANALYSED)
        assert "There is no cost that we did not analyse" not in all_cells(reports)


class TestLimits:
    def test_the_pdf_says_what_it_leaves_out_and_the_csv_has_everything(self) -> None:
        made = document()
        move = made["gcp"]["move"]
        many = MAX_PDF_ROWS + 5
        move["commitments"] = [
            move["commitments"][0] | {"id": f"p1/asia-south1/c{n}"} for n in range(many)
        ]
        reports = build(made)
        assert f"Showing the first {MAX_PDF_ROWS} of {many}." in text_of(reports)
        assert len(rows_of(reports, "Commitment")) == many

    def test_the_largest_result_stays_fast(self) -> None:
        made = document()
        move, project = made["gcp"]["move"], made["gcp"]["projects"][0]
        move["items"] = [item(id=f"p1/asia-south1-a/web-{n}") for n in range(5_000)]
        move["items_count"] = 26_000
        move["commitments"] = move["commitments"] * 2_000
        made["gcp"]["projects"] = [project | {"key": f"p{n + 1}"} for n in range(500)]
        started = time.process_time()
        reports = build(made)
        assert time.process_time() - started < 10
        assert len(rows_of(reports, "Item")) == 5_001

    @pytest.mark.parametrize("name", [*(f"{one}cmd" for one in FORMULA_TRIGGERS), ") Tj (x\\"])
    def test_a_hostile_name_breaks_neither_file(self, name: str) -> None:
        made = document()
        estate, move = made["gcp"], made["gcp"]["move"]
        estate["label"] = name
        estate["projects"][0]["name"] = name
        estate["cost"][0]["by_service"][0]["name"] = name
        move["not_analysed"][0]["category"] = name
        move["counted"][0]["service"] = name
        move["commitments"][0]["id"] = name
        move["items"][0] |= {"id": name, "resources": [name]}
        for row in csv_cells(build(made).csv):
            for cell in row:
                number = re.fullmatch(r"-?[0-9.]+", cell)
                assert number or not cell.startswith(tuple(FORMULA_TRIGGERS)), cell
