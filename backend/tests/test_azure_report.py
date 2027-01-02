"""The PDF and the CSV of an Azure to AWS assessment (core/azure_report.py)."""

from __future__ import annotations

import copy
import re
import time
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pytest

from migrateiq.core import (
    azure_inventory,
    azure_move,
    azure_report,
    azure_words,
    estate_move,
    sizing,
)
from migrateiq.core.account_report import MAX_PDF_ROWS
from migrateiq.core.azure_move import AzureMovePlan, Kind, NoSaving, Note, Reason
from migrateiq.core.azure_report import build_azure_reports
from migrateiq.core.report import FORMULA_TRIGGERS, ReportRefusedError, Reports, source_note
from report_helpers import GENERATED_AT, csv_cells, pdf_objects, pdf_text
from test_azure_move import (
    POSTGRESQL,
    STORAGE,
    VM,
    account,
    costs,
    flexible,
    move,
    paid,
    subscription,
    vm,
    volume,
)

ID = "0b7e6a3c-5d0f-4c1b-9a43-2f1c7d9e8a10"

# Where each code of the calculation gets its words.
WORDS: dict[str, set[str]] = {
    "KIND": set(Kind),
    "AWS_SERVICE": set(Kind),
    "REASON": set(Reason),
    "NOTE": set(Note),
    "NO_SAVING": set(NoSaving),
    "NOT_PRICED": set(azure_move.NOT_PRICED),
    "UNREAD": set(azure_inventory.PARTS),
    "WARNING": {
        value for name, value in vars(azure_inventory).items() if name.startswith("WARNING_")
    },
    # docs/azure-inventory-format.md and docs/azure-assessment-api.md.
    "COST_STATUS": {"available", "no_data", "denied", "error"},
    "MOVE_UNAVAILABLE": {"prices_unavailable", "no_resources", "calculation_failed"},
    "CONFIDENCE": {"high", "medium", "low"} | set(sizing.Confidence),
}


# -- The stored document ----------------------------------------------------------------------


def money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def item(**changes: Any) -> dict[str, Any]:
    one = {
        "kind": "servers",
        "id": "s1/web/web-1",
        "region": "centralindia",
        "resources": ["s1/web/web-1"],
        "resources_count": 1,
        "target": "m7i.large",
        "count": 1,
        "multi_az": False,
        "currency": "INR",
        "today": "8000.00",
        "today_usd": "95.00",
        "aws_on_demand": "70.00",
        "aws_savings_plan": "52.00",
        "reasons": [],
        "notes": ["short_history"],
        "confidence": "low",
    }
    return one | changes


def body(**changes: Any) -> dict[str, Any]:
    """The example of docs/azure-assessment-api.md."""
    azure: dict[str, Any] = {
        "label": "Production",
        "collected_at": "2026-12-22T10:00:00Z",
        "target_region": "ap-south-1",
        "complete": False,
        "month": "2026-11",
        "subscriptions": [
            {
                "key": "s1",
                "name": "Main",
                "unread": ["databases"],
                "warnings": ["month_not_final"],
                "cost_status": "available",
            }
        ],
        "counts": {
            "servers": 1,
            "scale_sets": 0,
            "disks": 1,
            "databases": 0,
            "storage_accounts": 1,
        },
        "cost": [
            {
                "currency": "INR",
                "total": "9120.00",
                "by_service": [{"name": "Virtual Machines", "amount": "8000.00"}],
            }
        ],
        "move": {
            "prices_as_of": "2026-12-22",
            "totals": [
                {
                    "currency": "INR",
                    "total": "9120.00",
                    "compared": "8000.00",
                    "not_compared": "1000.00",
                    "not_analysed": "120.00",
                    "compared_share": "0.88",
                }
            ],
            "comparison": {
                "items": 1,
                "today_usd": "95.00",
                "low_confidence_usd": "38.00",
                "aws_on_demand": "70.00",
                "aws_savings_plan": "52.00",
                "saving_on_demand": "25.00",
                "saving_savings_plan": "43.00",
                "no_saving": None,
            },
            "aws_on_demand": "82.00",
            "aws_savings_plan": "64.00",
            "without_aws_price": 1,
            "items": [
                item(),
                item(
                    kind="disks",
                    id="s1/web/data",
                    resources=["s1/web/data"],
                    target="gp3",
                    today="900.00",
                    today_usd="10.70",
                    aws_on_demand="12.00",
                    aws_savings_plan=None,
                    reasons=["zone_copies"],
                    notes=[],
                    confidence="normal",
                ),
                item(
                    kind="storage_accounts",
                    id="s1/web/files",
                    resources=["s1/web/files"],
                    target=None,
                    today=None,
                    today_usd=None,
                    currency=None,
                    aws_on_demand=None,
                    aws_savings_plan=None,
                    reasons=["no_blobs", "no_cost"],
                    notes=["today_has_requests"],
                    confidence="normal",
                ),
            ],
            "items_count": 3,
            "not_compared": [
                {"kind": "disks", "reason": "zone_copies", "items": 1},
                {"kind": "storage_accounts", "reason": "no_blobs", "items": 1},
                {"kind": "storage_accounts", "reason": "no_cost", "items": 1},
            ],
            "not_analysed": [{"currency": "INR", "category": "Bandwidth", "amount": "120.00"}],
            "data": {
                "disks_gb": "128.00",
                "databases_gb": "0.00",
                "blobs_gb": "12.00",
                "total_gb": "140.00",
                "unknown_sizes": 0,
            },
            "not_priced": [str(code) for code in azure_move.NOT_PRICED],
        },
        "move_unavailable": None,
    }
    return azure | changes


def document(azure: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "assessment_id": ID,
        "kind": "azure_estate",
        "customer_presentable": True,
        "pricing_source": "azure-cost-management",
        "advice_pricing_source": "aws-price-list",
        "azure": azure or body(),
    }


def without_move(code: str = "prices_unavailable", **changes: Any) -> dict[str, Any]:
    made = document(body(move=None, move_unavailable=code, **changes))
    del made["advice_pricing_source"]
    return made


# These reasons and notes come from a bill (docs/azure-assessment-api.md).
OF_A_BILL = {
    Reason.NO_COST,
    Reason.NEW,
    Reason.COUNT_CAN_DIFFER,
    Reason.PRICE_FAR_BELOW_COST,
    Reason.COST_NOT_ONLY_BLOBS,
    Reason.COST_NOT_ONLY_DISK,
    Reason.FASTER_THAN_PRICED,
    Reason.UNPRICED_REPLICAS,
    Reason.EXTENDED_SUPPORT,
    Note.TODAY_HAS_BACKUPS,
    Note.TODAY_CAN_HAVE_BURSTING,
    Note.TODAY_HAS_REQUESTS,
}


def estimate() -> dict[str, Any]:
    """A result without any cost in the file, with every reason and note that it can have."""
    base = body()["subscriptions"][0] | {"warnings": []}
    statuses = [base | {"cost_status": code} for code in ("no_data", "denied", "error")]
    made = document(body(month=None, cost=[], subscriptions=statuses))
    made["azure_pricing_source"] = "azure-retail-prices"
    result = made["azure"]["move"]
    result["azure_prices_as_of"] = "2026-12-28"
    result["totals"] = [result["totals"][0] | {"currency": "USD", "not_analysed": "0.00"}]
    result["not_analysed"] = []
    reasons, notes = ([one for one in codes if one not in OF_A_BILL] for codes in (Reason, Note))
    result["items"] = [
        item(currency="USD", today="95.00", notes=[]),
        *(item(currency="USD", reasons=[reason], notes=[]) for reason in reasons),
        *(item(currency="USD", notes=[note]) for note in notes),
    ]
    result["items_count"] = len(result["items"])
    result["not_compared"] = [{"kind": "disks", "reason": one, "items": 1} for one in reasons]
    return made


def of_plan(plan: AzureMovePlan) -> dict[str, Any]:
    """The real result of the calculation, in the form of the contract."""
    found = body()
    result = found["move"]
    result["totals"] = [
        {
            "currency": one.currency,
            **{
                name: money(getattr(one, name))
                for name in ("total", "compared", "not_compared", "not_analysed")
            },
            "compared_share": money(one.compared_share),
        }
        for one in plan.totals
    ]
    names = ("today_usd", "low_confidence_usd", "aws_on_demand", "aws_savings_plan")
    result["comparison"] = {
        "items": plan.comparison.items,
        "no_saving": plan.comparison.no_saving,
        **{
            name: money(getattr(plan.comparison, name))
            for name in (*names, "saving_on_demand", "saving_savings_plan")
        },
    }
    result["items"] = [
        item(
            **{
                name: getattr(one, name)
                for name in ("kind", "id", "region", "target", "count", "multi_az", "currency")
            },
            **{
                name: money(getattr(one, name))
                for name in ("today", "today_usd", "aws_on_demand", "aws_savings_plan")
            },
            resources=list(one.resources),
            resources_count=len(one.resources),
            reasons=list(one.reasons),
            notes=list(one.notes),
            confidence=one.confidence,
        )
        for one in plan.items
    ]
    result["items_count"] = len(plan.items)
    reasons = Counter((one.kind, reason) for one in plan.items for reason in one.reasons)
    result["not_compared"] = [
        {"kind": kind, "reason": reason, "items": count}
        for (kind, reason), count in reasons.most_common()
    ]
    result["not_analysed"] = [
        {"currency": one.currency, "category": one.category, "amount": money(one.amount)}
        for one in plan.not_analysed
    ]
    result["aws_on_demand"] = money(plan.aws_on_demand)
    result["aws_savings_plan"] = money(plan.aws_savings_plan)
    result["without_aws_price"] = plan.without_aws_price
    return document(found)


def build(made: dict[str, Any]) -> Reports:
    reports = build_azure_reports(made, generated_at=GENERATED_AT)
    pdf_objects(reports.pdf)  # a strict reader: raises if the file is broken
    return reports


def text_of(reports: Reports) -> str:
    return " ".join(pdf_text(reports.pdf))


def rows_of(reports: Reports, section: str | None = None) -> list[dict[str, str]]:
    header, *rows = csv_cells(reports.csv)
    bill = list(azure_report.CSV_COLUMNS)
    assert header in (bill, [azure_report.ESTIMATE.get(name, name) for name in bill])
    found = [dict(zip(header, row, strict=True)) for row in rows]
    return [row for row in found if section in (None, row["Section"])]


def all_cells(reports: Reports) -> str:
    return "\n".join(value for row in rows_of(reports) for value in row.values())


def in_both(reports: Reports, *sentences: str) -> None:
    text, cells = text_of(reports), all_cells(reports)
    for sentence in sentences:
        assert sentence in text, sentence
        assert sentence in cells, sentence


# -- Words ------------------------------------------------------------------------------------


class TestWords:
    @pytest.mark.parametrize("name", WORDS)
    def test_every_code_has_words_and_no_words_are_left_over(self, name: str) -> None:
        assert set(getattr(azure_words, name)) == WORDS[name]

    def test_every_table_and_every_enum_is_checked(self) -> None:
        tables = {name for name, value in vars(azure_words).items() if isinstance(value, dict)}
        assert tables - {"__builtins__", "__annotations__"} == WORDS.keys()
        enums = {
            one
            for one in vars(azure_move).values()
            if isinstance(one, type)
            and issubclass(one, StrEnum)
            and one.__module__ == azure_move.__name__
        }
        # The last is a part of NOT_PRICED.
        assert enums == {Kind, Reason, Note, NoSaving, azure_move.AlsoNotPriced}

    def test_the_numbers_in_the_words_are_those_of_the_calculation(self) -> None:
        reason, note = azure_words.REASON, azure_words.NOTE
        for text, number in (
            (azure_words.NO_SAVING["share_too_small"], azure_move.MIN_PRICED_SHARE),
            (azure_words.NO_SAVING["too_few_azure_prices"], azure_move.MIN_PRICED_SHARE),
            (reason["price_far_below_cost"], azure_move.MIN_REAL_TO_LIST),
            (reason["cost_not_only_blobs"], azure_move.MIN_BLOB_TO_COST),
            (reason["cost_not_only_disk"], azure_move.MIN_BURST_DISK_TO_COST),
        ):
            assert f" than {number:.0%}".replace("%", " percent") in text
        assert azure_move.MIN_HISTORY_HOURS == 7 * 24 and "one week" in note["short_history"]
        assert azure_move.USAGE_WINDOW.days == 14 and "14 days" in note["ran_part_of_the_time"]
        striped = estate_move.RDS_STRIPED_IOPS, estate_move.RDS_STRIPED_GIB
        included = f"{azure_move.GP3_IOPS:,} IOPS, or {striped[0]:,} for"
        for text in (note["performance_not_included"], reason["faster_than_priced"]):
            assert included in text and f"at least {striped[1]} GiB" in text
        assert f"{azure_move.MAX_FREE_BURST_GIB} GiB" in note["today_can_have_bursting"]
        assert f"{azure_move.STANDARD_EDITION_GIB} GiB" in note["above_standard_edition"]
        assert f"{azure_move.MANY_DATABASES} databases" in note["many_databases"]
        assert f"{azure_move.MAX_DATABASE_GIB // 1024} TiB" in note["storage_above_limit"]
        assert azure_inventory.LAST_DAY_OF_CHANGES == 5
        assert "first five days" in azure_words.WARNING["month_not_final"]
        for text in (azure_report.HOURS, azure_report.ESTIMATE[azure_report.HOURS]):
            assert f"{sizing.HOURS_PER_MONTH} hours" in text

    def test_every_code_can_be_shown(self) -> None:
        made = document()
        result = made["azure"]["move"]
        result["items"] = [
            *(item(reasons=[reason], notes=[]) for reason in Reason),
            *(item(notes=[note]) for note in Note),
        ]
        result["items_count"] = len(result["items"])
        result["not_compared"] = [
            {"kind": "disks", "reason": reason, "items": 2} for reason in Reason
        ]
        base = made["azure"]["subscriptions"][0]
        made["azure"]["subscriptions"] = [
            *(base | {"cost_status": status} for status in azure_words.COST_STATUS),
            base | {"unread": list(azure_words.UNREAD), "warnings": list(azure_words.WARNING)},
        ]
        reports = build(made)
        shown = dict(azure_words.COST_STATUS)
        del shown["available"]
        in_both(
            reports,
            *azure_words.REASON.values(),
            *azure_words.WARNING.values(),
            *azure_words.NOT_PRICED.values(),
            *shown.values(),
        )
        cells = all_cells(reports)
        assert all(sentence in cells for sentence in azure_words.NOTE.values())
        code = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b")
        assert code.findall(text_of(reports)) == code.findall(cells) == []

    def test_every_note_is_in_the_pdf(self) -> None:
        notes = list(Note)
        for start in range(0, len(notes), 8):
            made = document()
            made["azure"]["move"]["items"] = [item(notes=notes[start : start + 8])]
            text = text_of(build(made))
            assert all(azure_words.NOTE[note] in text for note in notes[start : start + 8])

    def test_a_code_from_a_newer_document_gets_a_general_text(self) -> None:
        made = document()
        azure, result = made["azure"], made["azure"]["move"]
        new = "new_code"
        azure["subscriptions"][0] |= {"unread": [new], "warnings": [new], "cost_status": new}
        result["items"] = [item(kind=new, reasons=[new], notes=[new], confidence=new)]
        result["not_compared"] = [{"kind": new, "reason": new, "items": 1}]
        result["not_priced"] = [new]
        result["comparison"] |= {
            "no_saving": new,
            "saving_on_demand": None,
            "saving_savings_plan": None,
        }
        reports = build(made)
        in_both(
            reports,
            azure_words.OTHER_REASON,
            azure_words.OTHER_NOTE,
            azure_words.OTHER_UNREAD,
            azure_words.OTHER_WARNING,
            azure_words.OTHER_COST_STATUS,
            azure_words.OTHER_NOT_PRICED,
            azure_words.OTHER_NO_SAVING,
            *azure_words.OTHER_KIND,
        )
        assert new not in text_of(reports) + all_cells(reports)
        in_both(build(without_move(new)), azure_words.OTHER_MOVE_UNAVAILABLE)


# -- Refusal ----------------------------------------------------------------------------------


class TestRefusal:
    """CLAUDE.md rule 13."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"kind": "aws_account"},
            {"kind": None},
            {"customer_presentable": False},
            {"customer_presentable": 1},
            {"customer_presentable": "true"},
            {"customer_presentable": None},
            {"pricing_source": "fixture"},
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "aws-cost-explorer"},
            {"pricing_source": None},
            {"advice_pricing_source": "fixture"},
            {"advice_pricing_source": None},
        ],
    )
    def test_a_result_that_is_not_presentable_is_refused(self, changes: dict[str, Any]) -> None:
        with pytest.raises(ReportRefusedError):
            build(document() | changes)

    @pytest.mark.parametrize(
        "field", ["kind", "customer_presentable", "pricing_source", "advice_pricing_source"]
    )
    def test_a_missing_field_is_refused(self, field: str) -> None:
        made = document()
        del made[field]
        with pytest.raises(ReportRefusedError):
            build(made)

    def test_another_kind_of_document_is_refused_before_it_is_read(self) -> None:
        with pytest.raises(ReportRefusedError):
            build_azure_reports({"kind": "aws_account", "aws": {}}, generated_at=GENERATED_AT)

    @pytest.mark.parametrize("source", [None, "fixture", "azure-cost-management", "aws-price-list"])
    def test_an_estimate_needs_the_list_prices_of_microsoft(self, source: str | None) -> None:
        with pytest.raises(ReportRefusedError):
            build(estimate() | {"azure_pricing_source": source})
        made = estimate()
        del made["azure_pricing_source"]
        with pytest.raises(ReportRefusedError):
            build(made)
        build(estimate())

    def test_the_bill_alone_needs_no_price_list(self) -> None:
        assert "INR 9,120.00" in text_of(build(without_move()))


# -- Content ----------------------------------------------------------------------------------


class TestContent:
    def test_the_pdf_has_every_part_in_order(self) -> None:
        text = text_of(build(document()))
        titles = [
            "Preview",
            "Today's cost, November 2026",
            "The comparison with AWS, a month",
            "What is not compared, and why",
            "What we did not analyse",
            "The items",
            "What was read from Azure",
            "Data to move",
            "Not in any AWS price here",
            "Cost by Azure service in INR, November 2026",
        ]
        places = [text.index(title) for title in titles]
        assert places == sorted(places)

    def test_both_files_have_the_same_facts(self) -> None:
        in_both(
            build(document()),
            azure_report.PREVIEW,
            azure_report.TODAY,
            source_note("Azure", connected=False),
            azure_report.HOURS,
            azure_report.HIDDEN,
            azure_report.NOT_ANALYSED,
            azure_report.NOT_COMPARED,
            azure_report.SAVINGS_PLAN,
            azure_report.ONLY_COMPARED,
            azure_report.INCOMPLETE,
            azure_report.SEE_WARNINGS,
            azure_words.WARNING["month_not_final"],
            azure_words.REASON["zone_copies"],
            azure_words.NOTE["short_history"],
            "Not read, or only in part: databases.",
            "AWS prices of 22 December 2026 for Asia Pacific (Mumbai), ap-south-1",
            "1 item has no AWS price and is not in them.",
            "88%",
            "Bandwidth",
            "Virtual Machines",
            "Main",
        )

    def test_only_with_something_not_compared_it_says_so(self) -> None:
        made = document()
        result = made["azure"]["move"]
        result["without_aws_price"] = 0
        in_both(build(made), azure_report.ALL_PRICED)
        result["not_compared"] = []
        reports = build(made)
        in_both(reports, azure_report.ALL_COMPARED)
        assert "never subtract" not in text_of(reports) + all_cells(reports)
        (row,) = (r for r in rows_of(reports) if r["Item"] == "All items with an AWS price")
        assert (row["AWS on demand (USD a month)"], row["Notes"]) == ("82.00", "")

    def test_the_saving_has_its_limits_beside_it(self) -> None:
        text = text_of(build(document()))
        assert "Saving, on demand USD 25.00, 26.3% of today's cost" in text
        assert "Saving, with Savings Plans USD 43.00, 45.3% of today's cost" in text
        assert "with an unsure AWS price USD 38.00, 40.0% of it" in text
        assert "INR 9,120.00 8,000.00 1,000.00 120.00 88%" in text
        rows = {row["Item"]: row for row in rows_of(build(document()), "Comparison")}
        compared = rows["Compared items"]
        amounts = {name: compared[name] for name in compared if "USD" in name}
        assert amounts == {
            "Today (last month, USD)": "95.00",
            "AWS on demand (USD a month)": "70.00",
            "AWS with Savings Plan (USD a month)": "52.00",
            "Saving on demand (USD a month)": "25.00",
            "Saving with Savings Plan (USD a month)": "43.00",
        }
        unsure = rows["Part of today's cost with an unsure AWS price"]
        assert unsure["Today (last month, USD)"] == "38.00"

    def test_a_saving_below_zero_says_that_aws_costs_more(self) -> None:
        made = document()
        made["azure"]["move"]["comparison"] |= {
            "saving_on_demand": "-1912.50",
            "saving_savings_plan": "0.00",
        }
        reports = build(made)
        in_both(reports, "None: AWS costs USD 1,912.50 more", "None: AWS costs the same")
        assert "USD -1" not in text_of(reports)
        (row,) = [r for r in rows_of(reports, "Comparison") if r["Item"] == "Compared items"]
        assert row["Saving on demand (USD a month)"] == "'-1912.50"

    @pytest.mark.parametrize("code", NoSaving)
    def test_no_saving_has_its_reason(self, code: str) -> None:
        made = document()
        made["azure"]["move"]["comparison"] |= {
            "no_saving": code,
            "saving_on_demand": None,
            "saving_savings_plan": None,
        }
        if code == NoSaving.NOTHING_COMPARED:
            made["azure"]["move"]["comparison"] |= {
                "items": 0,
                **dict.fromkeys(
                    ("today_usd", "low_confidence_usd", "aws_on_demand", "aws_savings_plan")
                ),
            }
        reports = build(made)
        in_both(reports, f"We state no saving. {azure_words.NO_SAVING[code]}")
        assert "Saving, on demand" not in text_of(reports)

    def test_currencies_stay_apart(self) -> None:
        made = document()
        azure = made["azure"]
        azure["cost"].append({"currency": "EUR", "total": "80.00", "by_service": []})
        azure["move"]["totals"].append(azure["move"]["totals"][0] | {"currency": "EUR"})
        azure["move"]["not_analysed"].append(
            {"currency": "EUR", "category": "Bandwidth", "amount": "0.00"}
        )
        reports = build(made)
        text = text_of(reports)
        assert "Total in INR INR 9,120.00 Total in EUR EUR 80.00" in text
        assert "1 more row rounds to EUR 0.00." in text
        assert "9200.00" not in all_cells(reports) and "9,200.00" not in text
        totals = [r for r in rows_of(reports, "Today's cost") if r["Item"] == "Total"]
        column = "Today (last month, in the currency)"
        assert [(r["Currency"], r[column]) for r in totals] == [
            ("INR", "9120.00"),
            ("EUR", "80.00"),
        ]

    @pytest.mark.parametrize("code", azure_words.MOVE_UNAVAILABLE)
    def test_without_a_comparison_it_says_why(self, code: str) -> None:
        reports = build(without_move(code))
        in_both(reports, azure_words.MOVE_UNAVAILABLE[code], azure_report.HIDDEN, "Main")
        assert "Data to move" not in text_of(reports)
        assert not rows_of(reports, "Item") + rows_of(reports, "Data to move")

    def test_a_group_names_its_resources_and_how_many_more(self) -> None:
        made = document()
        names = [f"s1/rg/sql/db{n}" for n in range(20)]
        group = item(kind="databases", id="s1/rg/sql", target="db.m6i.large", multi_az=True)
        group |= {"resources": names, "resources_count": 30, "aws_savings_plan": None}
        made["azure"]["move"]["items"] = [group]
        reports = build(made)
        text = text_of(reports)
        assert "Amazon RDS db.m6i.large Multi-AZ Confidence: low" in text
        assert f"It stands for 30 resources: {', '.join(names[:5])} and 25 more." in text
        (row,) = [r for r in rows_of(reports, "Item") if r["ID"]]
        assert row["Azure resources"].split("; ") == names
        assert "10 more resources" in row["Notes"]

    def test_the_real_calculation(self) -> None:
        plan = move(
            paid("servers", "web", VM, "500"),
            paid("disks", "data", STORAGE, "20"),
            paid("databases", "pg", POSTGRESQL, "400"),
            paid("storage_accounts", "images", STORAGE, "3.10"),
            paid(None, None, "Bandwidth", "12.34"),
            servers=[vm(), vm("off", state="deallocated")],
            disks=[volume(attached_to=["s1/rg/web"])],
            databases=[flexible()],
            storage_accounts=[account()],
        )
        assert plan.comparison.no_saving is None
        reports = build(of_plan(plan))
        items = {row["ID"]: row for row in rows_of(reports, "Item")}
        assert items["s1/rg/web"]["Compared"] == "Yes"
        assert items["s1/rg/images"]["Detail"] == "Amazon S3"
        assert items["s1/rg/off"]["AWS on demand (USD a month)"] == "Not priced"
        assert items["s1/rg/off"]["Confidence"] == ""
        assert f"USD {plan.comparison.saving_on_demand:,}" in text_of(reports)

    def test_the_real_calculation_without_usd(self) -> None:
        rows = [paid("servers", "web", VM, "500") | {"usd": None}]
        plan = move(
            subscriptions=[subscription("s1", costs(rows, "INR"))],
            servers=[vm()],
            disks=[volume(attached_to=["s1/rg/web"])],
        )
        reports = build(of_plan(plan))
        in_both(reports, azure_words.NO_SAVING["no_usd"])


# -- An estimate ------------------------------------------------------------------------------


class TestEstimate:
    """Without a cost in the file, the Azure side is list prices."""

    def test_nothing_calls_a_list_price_the_cost_of_today(self) -> None:
        reports = build(estimate())
        # The first three say what is missing. The last is a heading, for a cost that is not known.
        right = (
            azure_report.PREVIEW,
            azure_report.NO_COST,
            azure_words.COST_STATUS["no_data"],
            "Today's cost",
        )
        wrong = re.compile(
            r"today's cost|cost today|\btoday \(|last month|real (cost|month)"
            r"|(the|whole|azure) bill|cost that we analysed|no cost that|28 to 31",
            re.IGNORECASE,
        )
        cells = "\n".join(cell for row in csv_cells(reports.csv) for cell in row)
        # In the CSV the heading is on the total and on its three notes.
        for shown, headings in ((text_of(reports), 1), (cells, 4)):
            assert shown.count("Today's cost") == headings
            for sentence in right:
                assert sentence in shown
                shown = shown.replace(sentence, "")
            assert wrong.search(shown) is None, wrong.search(shown)

    def test_it_says_what_the_figures_are_before_them(self) -> None:
        reports = build(estimate())
        said = (
            "This is an estimate. The file has no cost, so the Azure side is Microsoft's public"
            " list prices of 28 December 2026, for a month of 730 hours. It is not what you pay."
            " Discounts, reservations, savings plans, disk operations, storage requests, backups"
            " and network traffic are not in it."
        )
        text = text_of(reports)
        assert text.index(said) < text.index("Items that we compared")
        assert rows_of(reports, "Comparison")[0]["Notes"] == said
        assert "Total Not known" in text
        assert "This is an estimate" not in text_of(build(document()))

    def test_every_text_is_whole(self) -> None:
        reports = build(estimate())
        text = text_of(reports)
        assert "..." not in text
        assert "Azure resource AWS match Azure list Azure (USD) AWS (USD)" in text
        assert "Saving, on demand USD 25.00, 26.3% of the Azure list price" in text
        item_row = rows_of(reports, "Item")[0]
        assert item_row["Azure list price (a month, in the currency)"] == "95.00"
        assert item_row["Azure list price (USD a month)"] == "95.00"
        said = azure_report.ESTIMATE
        in_both(
            reports,
            *(
                said[one]
                for one in (
                    azure_report.HOURS,
                    azure_report.ONLY_COMPARED,
                    azure_report.ALL_PRICED,
                    azure_report.SHARES,
                    azure_report.ALL_ANALYSED,
                )
            ),
            azure_words.REASON["no_azure_price"],
        )
        assert said[azure_report.ITEMS] in text

    def test_a_result_with_a_bill_has_the_words_of_a_bill(self) -> None:
        made = document()
        made["azure"]["move"]["azure_prices_as_of"] = None
        assert build(made) == build(document())


# -- What is missing --------------------------------------------------------------------------


class TestMissing:
    """An amount that is not known is never 0."""

    def test_every_amount_is_null(self) -> None:
        amounts = {"total", "compared", "not_compared", "not_analysed", "compared_share", "amount"}
        amounts |= {"today_usd", "today", "low_confidence_usd", "aws_on_demand", "aws_savings_plan"}
        amounts |= {"saving_on_demand", "saving_savings_plan"}
        amounts |= {"disks_gb", "databases_gb", "blobs_gb", "total_gb"}

        def nothing(value: Any) -> Any:
            if isinstance(value, list):
                return [nothing(one) for one in value]
            if isinstance(value, dict):
                return {
                    key: None
                    if key in amounts and not isinstance(one, list | dict)
                    else nothing(one)
                    for key, one in value.items()
                }
            return value

        made = document()
        made["azure"] = nothing(made["azure"]) | {"month": None}
        reports = build(made)
        text = text_of(reports)
        for shown in (text, all_cells(reports)):
            assert "None" not in shown and "0.00" not in shown and "nan" not in shown.lower()
        assert "Total in INR Not known" in text
        assert "Saving, on demand Not known" in text

    def test_a_total_without_savings_plans_says_why(self) -> None:
        made = document()
        made["azure"]["move"]["comparison"] |= {
            "aws_savings_plan": None,
            "saving_savings_plan": None,
        }
        reports = build(made)
        in_both(reports, azure_report.NO_PLAN_TOTAL)
        assert "Saving, with Savings Plans Not known" in text_of(reports)

    def test_an_item_without_a_cost_or_a_price(self) -> None:
        reports = build(document())
        row = rows_of(reports, "Item")[2]
        assert row["Today (last month, in the currency)"] == "Not known"
        assert row["Today (last month, USD)"] == "Not known"
        assert row["AWS on demand (USD a month)"] == "Not priced"
        assert row["Detail"] == "No AWS match"
        assert row["AWS with Savings Plan (USD a month)"] == "Servers only"
        assert "No AWS match Not known Not known Not priced Servers only" in text_of(reports)

    def test_a_server_without_a_savings_plan_price(self) -> None:
        made = document()
        made["azure"]["move"]["items"] = [item(aws_savings_plan=None)]
        (row,) = [r for r in rows_of(build(made), "Item") if r["ID"]]
        assert row["AWS with Savings Plan (USD a month)"] == "Not priced"

    def test_what_was_not_read_is_not_0_gb(self) -> None:
        made = document()
        reports = build(made)
        sizes = {row["Item"]: row["Size (GB)"] for row in rows_of(reports, "Data to move")}
        assert sizes["Databases"] == "Not known" and sizes["Total"] == "140.00"
        in_both(reports, "Without what could not be read of: databases.")
        made["azure"]["subscriptions"][0]["unread"] = []
        sizes = {row["Item"]: row["Size (GB)"] for row in rows_of(build(made), "Data to move")}
        assert sizes["Databases"] == "0.00"  # there are none

    def test_an_unknown_size_is_not_0_gb(self) -> None:
        made = document()
        made["azure"]["subscriptions"][0]["unread"] = []
        made["azure"]["move"]["data"] |= {
            "disks_gb": "0.00",
            "blobs_gb": "0.00",
            "total_gb": "0.00",
            "unknown_sizes": 1,
        }
        reports = build(made)
        sizes = {row["Item"]: row["Size (GB)"] for row in rows_of(reports, "Data to move")}
        assert (sizes["Blobs"], sizes["Total"]) == ("Not known", "Not known")
        in_both(reports, "Without 1 item of unknown size.")

    def test_a_subscription_without_costs_is_not_called_unknown(self) -> None:
        made = document()
        base = made["azure"]["subscriptions"][0]
        made["azure"]["subscriptions"].append(base | {"key": "s2", "cost_status": "no_data"})
        reports = build(made)
        assert "whose cost is not known" not in text_of(reports)
        in_both(reports, azure_words.COST_STATUS["no_data"])

    def test_a_little_is_not_a_share_of_zero(self) -> None:
        made = document()
        made["azure"]["move"]["totals"][0] |= {"compared": "9.00", "compared_share": "0.00"}
        in_both(build(made), "less than 1%")

    def test_a_subscription_without_a_cost_is_named_beside_the_total(self) -> None:
        made = document()
        base = made["azure"]["subscriptions"][0]
        made["azure"]["subscriptions"].append(
            base | {"key": "s2", "name": "Data", "unread": ["cost"], "cost_status": "denied"}
        )
        in_both(
            build(made),
            "This is without 1 of 2 subscriptions, whose cost is not known.",
            azure_words.COST_STATUS["denied"],
        )

    def test_an_empty_file(self) -> None:
        reports = build(without_move("no_resources", cost=[], month=None, complete=True))
        in_both(reports, azure_report.NO_COST, azure_words.MOVE_UNAVAILABLE["no_resources"])
        assert "Total Not known" in text_of(reports)


# -- Long lists -------------------------------------------------------------------------------


class TestLongLists:
    def test_the_pdf_says_what_it_leaves_out_and_the_csv_has_the_whole_result(self) -> None:
        made = document()
        result = made["azure"]["move"]
        result["items"] = [item(id=f"s1/rg/web{n}.") for n in range(60)]
        result["items_count"] = 70
        base = made["azure"]["subscriptions"][0] | {"unread": [], "warnings": []}
        made["azure"]["subscriptions"] = [
            *(base | {"key": f"s{n}", "name": f"Sub{n}."} for n in range(1, 100)),
            base | {"key": "s100", "name": "Last.", "unread": ["disks"]},
        ]
        reports = build(made)
        text = text_of(reports)
        assert "Showing the first 50 of 70. This PDF leaves out 20." in text
        assert "The CSV file has the first 60." in text
        assert text.count("s1/rg/web") == MAX_PDF_ROWS
        assert "Showing the first 50 of 100. This PDF leaves out 50. The CSV file has 100." in text
        assert "Last. s100" in text  # the one with something to know comes first
        rows = rows_of(reports, "Item")
        assert len(rows) == 61 and (rows[-1]["Item"], rows[-1]["Count"]) == ("More items", "10")
        assert len(rows_of(reports, "Subscription")) == 100

    def test_the_largest_result_stays_small_and_fast(self) -> None:
        """Every list at its limit, with the longest texts. A resource is in one item only, so
        5,000 databases cannot fill more than 250 items with 20 of them."""
        made = document()
        azure, result = made["azure"], made["azure"]["move"]
        name = "\U0001f600" * 400
        one = item(kind="databases", id=name, resources=[name], notes=list(Note))
        one["reasons"] = list(Reason)
        group = one | {"resources": [name] * 20, "resources_count": 5_000}
        result |= {"items": [group] * 250 + [one] * 4_750, "items_count": 37_000}
        result["not_compared"] = [
            {"kind": kind, "reason": reason, "items": 5} for kind in Kind for reason in Reason
        ]
        category = {"currency": "INR", "category": name[:256], "amount": "9.00"}
        result["not_analysed"] = [category] * 51
        azure["cost"][0]["by_service"] = [{"name": name[:256], "amount": "9.00"}] * 51
        base = azure["subscriptions"][0] | {"name": name[:64]}
        base |= {"unread": list(azure_words.UNREAD), "warnings": list(azure_words.WARNING)}
        azure["subscriptions"] = [base] * 100
        started = time.monotonic()
        reports = build(made)
        assert time.monotonic() - started < 30  # a few seconds; the worker has 240 s
        assert len(pdf_objects(reports.pdf)) < 200 and len(reports.pdf) < 2_000_000
        # Even the longest cell is whole.
        assert rows_of(reports, "Item")[0]["Azure resources"] == "; ".join([name] * 20)


# -- Names from the file ----------------------------------------------------------------------

HOSTILE = [
    '=HYPERLINK("http://x")',
    "+1",
    "-1",
    "@SUM(A1)",
    "\t=1",
    "\r=1",
    " =1",
    "\uff1d1",
    ") Tj ET /JS (x",
    "\\",
    "%PDF-1.4 endstream endobj",
    "\u05e9\u05dc\u05d5\u05dd \u0645\u0631\u062d\u0628\u0627",
    "\u092e\u0941\u0902\u092c\u0908",
    "a\u202eb",
    "\U0001f468\u200d\U0001f469\u200d\U0001f467 family",
    "x" * 400,
    "\u65e5" * 400,
]


class TestHostileNames:
    @pytest.mark.parametrize("name", HOSTILE)
    def test_a_name_breaks_neither_file(self, name: str) -> None:
        """In every field that comes from the file, whatever the reader lets through."""
        made = document()
        azure, result = made["azure"], made["azure"]["move"]
        azure["label"] = azure["subscriptions"][0]["name"] = name
        azure["cost"][0]["by_service"][0]["name"] = name
        result["not_analysed"][0]["category"] = name
        result["items"] = [
            item(id=name, region=name, resources=[name, name], resources_count=2, target=name)
        ]
        plain, reports = build(document()), build(made)
        text_of(reports)  # refuses anything but text and shading in a page
        assert len(pdf_objects(reports.pdf)) < len(pdf_objects(plain.pdf)) + 8
        cells = [cell for row in csv_cells(reports.csv) for cell in row]
        assert not [cell for cell in cells if cell[:1] in FORMULA_TRIGGERS]
        shown = name.replace("\u202e", "?").replace("\t=", "\t'=").replace("\r=", "\r'=")
        assert sum(cell in (shown, f"'{shown}") for cell in cells) >= 5

    def test_letters_that_the_pdf_cannot_draw_are_explained(self) -> None:
        made = document(body(label="\u092e\u0941"))
        text = text_of(build(made))
        assert "Azure estate ??" in text and azure_report.UNREADABLE_LETTERS in text


def test_the_files_do_not_depend_on_the_moment() -> None:
    made = document()
    before = copy.deepcopy(made)
    assert build(made) == build(made)
    assert made == before
    later = build_azure_reports(made, generated_at=datetime(2027, 1, 1, tzinfo=UTC))
    assert "2027-01-01 00:00 UTC" in pdf_text(later.pdf)


def test_the_progress_check_can_stop_the_work() -> None:
    def stop() -> None:
        raise TimeoutError

    with pytest.raises(TimeoutError):
        build_azure_reports(document(), generated_at=GENERATED_AT, on_progress=stop)
