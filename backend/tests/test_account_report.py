"""The PDF and the CSV of an AWS account assessment (core/account_report.py)."""

from __future__ import annotations

import copy
import inspect
import re
import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from aws_cost_helpers import (
    REGION,
    bill,
    bucket,
    commitment,
    cpu,
    database,
    disk,
    inventory,
    line,
    paid,
    price_file,
    server,
)
from migrateiq.core import account_report, account_words, aws_costs, aws_move, aws_optimise
from migrateiq.core.account_report import build_account_reports
from migrateiq.core.aws_inventory import (
    MORE_PARTS,
    PARTS,
    WARNING_PAYMENTS_EXCEED_LINES,
    AwsInventory,
    NatGateway,
)
from migrateiq.core.aws_inventory import RegionStatus as Region
from migrateiq.core.report import FORMULA_TRIGGERS, ReportRefusedError, Reports, source_note
from migrateiq.services import aws_advice
from migrateiq.services.aws_account import aws_account_document
from migrateiq.services.aws_advice import advice, no_advice
from migrateiq.services.validation import MoveRequest
from report_helpers import GENERATED_AT, csv_cells, pdf_objects, pdf_text

ID = "0b7e6a3c-5d0f-4c1b-9a43-2f1c7d9e8a10"
ROOT = Path(__file__).resolve().parents[2]
MOVE = MoveRequest("ap-southeast-1", True, 30, None)

# Where each code of the calculation gets its words.
WORDS: dict[type[StrEnum], tuple[str, ...]] = {
    aws_costs.Reason: ("UNMATCHED",),
    aws_costs.Limit: ("LIMIT",),
    aws_optimise.Kind: ("KIND", "KIND_REASON"),
    aws_optimise.Confidence: ("CONFIDENCE",),
    aws_optimise.SkipReason: ("SKIPPED",),
    aws_optimise.SuggestionNote: ("SUGGESTION_NOTE",),
    aws_optimise.NoPlan: ("NO_PLAN",),
    aws_move.NotIncluded: ("NOT_INCLUDED",),
    aws_move.Service: ("SERVICE",),
    aws_move.Reason: ("NOT_PRICED",),
    aws_move.Note: ("ITEM_NOTE",),
    aws_move.BlockerKind: ("BLOCKER",),
    aws_move.BlockerNote: ("BLOCKER_NOTE",),
    aws_move.EstimateNote: ("ESTIMATE_NOTE",),
    aws_move.EstimateGap: ("ESTIMATE_GAP",),
    aws_move.NoEstimate: ("ESTIMATE_UNAVAILABLE",),
    aws_move.TiedTo: ("TIED_TO",),
}
# Two or three values, each with its own test below.
IN_CODE = {aws_costs.Basis, aws_move.TransferStatus}


class Log:
    def error(self, event: str, **fields: Any) -> None:
        raise AssertionError((event, fields))


def document(estate: AwsInventory, move: MoveRequest | None = MOVE) -> dict[str, Any]:
    """What the worker stores."""
    found = aws_account_document(ID, estate)
    found["advice_pricing_source"] = "aws-price-list"
    found["aws"] |= advice(estate, move, price_file, Log())
    return found


def estate(**changes: Any) -> AwsInventory:
    """Something for every part of the files."""
    parts: dict[str, Any] = {
        "servers": (
            server(1, name="web-1", cpu=cpu(20, 10, 30)),
            server(2, "x9.large", lifecycle="spot"),
            server(3, state="stopped"),
        ),
        "disks": (disk(1), disk(2, state="available", attached_to=())),
        "databases": (database(),),
        "buckets": (bucket(), bucket("lost", region=None)),
        "commitments": (commitment("reserved_database", region=REGION, description="db.m4.large"),),
        "cost": bill(
            line("APS3-BoxUsage:m5.xlarge", "1440", "720"),
            line("APS3-EBS:VolumeUsage.gp2", "20", "200", "EC2 - Other"),
            line("Requests", "7.005", "1", "Amazon Route 53", region="global"),
            payments=(paid("BoxUsage:m5.xlarge", "1440", "720"),),
        ),
    }
    return inventory(**(parts | changes))


def estate_with_estimate() -> AwsInventory:
    """The bill fits the list prices, so the move as a whole has an estimate."""
    return estate(
        servers=(server(1, name="web-1", cpu=cpu(20, 10, 30)), server(3, state="stopped")),
        cost=bill(
            line("APS3-BoxUsage:m5.xlarge", "145.44", "720"),
            line("APS3-EBS:VolumeUsage.gp2", "20", "200", "EC2 - Other"),
            payments=(paid("BoxUsage:m5.xlarge", "145.44", "720"),),
        ),
    )


def build(made: dict[str, Any]) -> Reports:
    reports = build_account_reports(made, generated_at=GENERATED_AT)
    pdf_objects(reports.pdf)  # a strict reader: raises if the file is broken
    return reports


def text_of(reports: Reports) -> str:
    return " ".join(pdf_text(reports.pdf))


def rows_of(reports: Reports, section: str | None = None) -> list[dict[str, str]]:
    header, *rows = csv_cells(reports.csv)
    assert header == list(account_report.CSV_COLUMNS)
    found = [dict(zip(header, row, strict=True)) for row in rows]
    return [row for row in found if section in (None, row["Section"])]


BLOCKER = {
    "kind": "database_class",
    "region": REGION,
    "name": "db.r5.large",
    "detail": "postgres, multi",
    "resources": [f"db-{n}" for n in range(20)],
    "resources_count": 30,
    "alternative": "db.r6g.large",
    "notes": ["engine_version_not_checked"],
}


class TestWords:
    def test_every_code_has_a_sentence_and_no_sentence_is_left_over(self) -> None:
        """A new enum needs its words too."""
        enums = {
            one
            for module in (aws_costs, aws_optimise, aws_move)
            for _, one in inspect.getmembers(module, inspect.isclass)
            if issubclass(one, StrEnum) and one.__module__ == module.__name__
        }
        assert enums == WORDS.keys() | IN_CODE
        for codes, names in WORDS.items():
            for name in names:
                assert set(getattr(account_words, name)) == set(codes), name

    def test_the_other_codes_have_a_sentence(self) -> None:
        assert account_words.PART_TEXT.keys() == PARTS | MORE_PARTS
        assert account_words.BILL_WARNING.keys() == {WARNING_PAYMENTS_EXCEED_LINES}
        assert account_words.NO_COST.keys() == {"not_enabled", "denied", "no_data", "error"}
        assert account_words.LEFT_OUT.keys() == {"not_in_file", "no_prices"}
        both = {
            aws_advice.PRICES_UNAVAILABLE,
            aws_advice.CALCULATION_FAILED,
            aws_advice.RESULT_TOO_LARGE,
        }
        only_savings = {aws_advice.NO_RESOURCES, aws_advice.OLDER_RESULT}
        only_move = {aws_advice.NOTHING_TO_MOVE, aws_advice.STORED_MOVE_NOT_VALID}
        assert account_words.SAVINGS_UNAVAILABLE.keys() == both | only_savings
        assert account_words.MOVE_UNAVAILABLE.keys() == both | only_move

    def test_the_page_says_the_same(self) -> None:
        source = "".join(
            (ROOT / "frontend" / "src" / "components" / name).read_text()
            for name in ("awsWords.ts", "AwsResultsView.tsx")
        )
        literal = r'"[^"\n]*"|`[^`]*`'
        parts: dict[str, str] = {}

        def text(value: str) -> str:
            return re.sub(r"\$\{(\w+)\}", lambda m: parts[m[1]], value[1:-1])

        for name, value in re.findall(rf"^(?:export )?const (\w+) = ({literal});", source, re.M):
            parts[name] = text(value)
        tables = {
            name: {
                key.strip('"'): text(value)
                for key, value in re.findall(rf'("[^"\n]+"|\w+):\s*({literal})', body)
            }
            for name, body in re.findall(
                r"^(?:export )?const (\w+): (?:Words|Record<[^\n]*>) = \{(.*?)\n?\};",
                source,
                re.M | re.S,
            )
        }
        ours = {
            name: value
            for name, value in vars(account_words).items()
            if isinstance(value, dict) and name.isupper() and name != "RESOURCE"
        }
        assert len(ours) > 20
        assert {name: tables.get(name) for name in ours} == ours
        for name in ("CHECK_ENGINE", "OTHER_SYSTEM", "OTHER_PLAN"):
            assert parts[name] == getattr(account_words, name)


class TestRefusal:
    """CLAUDE.md rule 13."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"customer_presentable": False},
            {"customer_presentable": 1},
            {"customer_presentable": None},
            {"pricing_source": "fixture"},
            {"pricing_source": "aws-price-list"},
            {"pricing_source": None},
            {"advice_pricing_source": "fixture"},
            {"advice_pricing_source": None},
        ],
    )
    def test_a_result_that_is_not_presentable_is_refused(self, changes: dict[str, Any]) -> None:
        with pytest.raises(ReportRefusedError):
            build(document(estate()) | changes)

    def test_a_move_alone_also_needs_real_prices(self) -> None:
        made = document(estate()) | {"advice_pricing_source": "fixture"}
        made["aws"] |= {"savings": None, "savings_unavailable": "calculation_failed"}
        with pytest.raises(ReportRefusedError):
            build(made)

    def test_the_bill_alone_needs_no_price_list(self) -> None:
        made = document(estate()) | {"advice_pricing_source": None}
        made["aws"] |= no_advice("prices_unavailable", None)
        assert "USD 1,467.01" in text_of(build(made))


class TestContent:
    def test_the_newer_services_are_counted_only_when_the_file_has_them(self) -> None:
        old = build(document(estate()))
        assert "NAT gateways" not in [row["Item"] for row in rows_of(old, "What is in the account")]
        gateway = NatGateway("nat-00000001", REGION, True, False, "available", GENERATED_AT, None)
        new = build(document(estate(version=3, nat_gateways=(gateway,))))
        counts = {row["Item"]: row["Count"] for row in rows_of(new, "What is in the account")}
        assert (counts["NAT gateways"], counts["Snapshots"]) == ("1", "0")
        assert "Elastic IP addresses 0" in text_of(new)

    def test_the_pdf_has_every_part_in_order(self) -> None:
        text = text_of(build(document(estate())))
        titles = [
            "Summary",
            "What to know about these figures",
            "Suggestions, a month",
            "Other options, not in the total",
            "What we could not decide or did not analyse",
            "The move by service, a month",
            "What cannot move as it is",
            "Data to move and one-time cost",
            "Commitments that may not move",
            "Also needed for the move, and not in any figure",
            "Cost by service, November 2026",
            "What is in the account",
        ]
        places = [text.index(title) for title in titles]
        assert places == sorted(places)
        assert "Total cost, November 2026, before negotiated discounts USD 1,467.01" in text
        assert "web-1" in text and "Amazon Route 53" in text

    def test_the_files_show_the_amounts_of_the_result(self) -> None:
        made = document(estate_with_estimate())
        savings, move = made["aws"]["savings"], made["aws"]["move"]
        reports = build(made)
        for section, field in (
            ("Suggestion", "suggestions"),
            ("Option, not in the total", "options"),
        ):
            rows = rows_of(reports, section)
            assert savings[field]
            for name in ("today", "after", "saving"):
                column = f"{name.capitalize()} (USD a month)"
                assert [r[column] for r in rows] == [one[name] for one in savings[field]]
        summary = {row["Item"]: row for row in rows_of(reports, "Summary")}
        assert summary["All suggestions"]["Saving (USD a month)"] == savings["saving"]
        assert summary["Move, estimate"]["After (USD a month)"] == move["estimate"]["target"]
        assert f"USD {Decimal(savings['saving']):,}" in text_of(reports)

    def test_every_warning_is_in_both_files(self) -> None:
        made = document(estate_with_estimate())
        made["aws"]["unread"] = [{"region": "eu-north-1", "parts": ["databases", "cpu"]}]
        made["aws"]["move"]["bill_warnings"] = [WARNING_PAYMENTS_EXCEED_LINES]
        made["aws"]["move"]["regions_left_out"] = [{"region": "eu-west-1", "reason": "not_in_file"}]
        made["aws"]["savings"]["limits"] = list(aws_costs.Limit)
        made["aws"]["savings"]["regions_not_priced"] = ["us-gov-west-1"]
        made["aws"]["move"]["estimate"]["notes"] = list(aws_move.EstimateNote)
        reports = build(made)
        text = text_of(reports)
        notes = " ".join(row["Notes"] for row in rows_of(reports, "What to know"))
        for sentence in (
            *account_words.LIMIT.values(),
            *account_words.ESTIMATE_NOTE.values(),
            *account_words.BILL_WARNING.values(),
            "Not read in eu-north-1: databases, CPU use.",
            "Europe (Ireland), eu-west-1: the file has nothing about this Region.",
            "no AWS prices for us-gov-west-1",
        ):
            assert sentence in text and sentence in notes

    @pytest.mark.parametrize(
        ("small", "sentence"),
        [(1, "1 more row rounds to USD 0.00."), (40, "40 more rows round to USD 0.00.")],
    )
    def test_the_pdf_counts_rows_of_zero_and_the_csv_lists_them(
        self, small: int, sentence: str
    ) -> None:
        made = document(estate())
        unmatched = made["aws"]["savings"]["unmatched"]
        base = unmatched["rows"][0] | {"service": "Large", "amount": "9.00"}
        tiny = [base | {"service": f"Tiny{n}.", "amount": "0.00"} for n in range(small)]
        unmatched |= {"rows": [base, *tiny], "count": 1 + small}
        reports = build(made)
        text = text_of(reports)
        assert sentence in text and "Large" in text and "Tiny0." not in text
        assert "Showing the largest" not in text
        assert len(rows_of(reports, "Cost not analysed, by service")) == 1 + small
        unmatched |= {"rows": tiny, "count": small}
        assert sentence in text_of(build(made))

    def test_the_pdf_says_so_when_the_result_has_not_every_row(self) -> None:
        made = document(estate())
        unmatched = made["aws"]["savings"]["unmatched"]
        base = unmatched["rows"][0]
        rows = [base | {"amount": "9.00" if n < 40 else "0.00"} for n in range(50)]
        unmatched |= {"rows": rows, "count": 80}
        text = " ".join(text_of(build(made)).split())
        assert "40 more rows are not shown." in text and "the first 50 rows." in text
        assert "10 more rows" not in text

    def test_the_pdf_keeps_the_last_service_of_a_long_bill(self) -> None:
        made = document(estate())
        one = made["aws"]["cost"]["by_service"][0]
        names = [*(f"Service{n}." for n in range(50)), "Everything else"]
        made["aws"]["cost"]["by_service"] = [one | {"name": n, "amount": "9.00"} for n in names]
        assert "Everything else" in text_of(build(made))

    @pytest.mark.parametrize("reason", list(aws_move.NoEstimate))
    def test_a_move_without_an_estimate_says_why(self, reason: aws_move.NoEstimate) -> None:
        made = document(estate())
        assert made["aws"]["move"]["estimate"] is None
        made["aws"]["move"]["estimate_unavailable"] = reason
        reports = build(made)
        notes = " ".join(row["Notes"] for row in rows_of(reports, "What to know"))
        sentence = account_words.ESTIMATE_UNAVAILABLE[reason]
        assert sentence in text_of(reports) and sentence in notes
        (row,) = [r for r in rows_of(reports, "Summary") if r["Item"] == "Move, estimate"]
        assert row["Today (USD a month)"] == row["After (USD a month)"] == "Not known"

    def test_every_note_of_a_suggestion_is_in_both_files(self) -> None:
        made = document(estate())
        (one, *_) = made["aws"]["savings"]["suggestions"]
        one["notes"] = list(aws_optimise.SuggestionNote)
        one["upfront"] = "1800.00"
        reports = build(made)
        text = text_of(reports)
        first = rows_of(reports, "Suggestion")[0]
        for sentence in (
            *account_words.SUGGESTION_NOTE.values(),
            account_words.KIND_REASON[one["kind"]],
        ):
            assert sentence in text and sentence in first["Notes"]
        assert "USD 1,800.00 is due at the start." in text
        assert first["Paid once (USD)"] == "1800.00"

    def test_every_other_code_can_be_shown(self) -> None:
        """All of them at once, so that no sentence is left out for one that exists."""
        made = document(estate())
        savings, move = made["aws"]["savings"], made["aws"]["move"]
        for field in ("suggestions", "options"):
            base = savings[field][0]
            savings[field] = [base | {"kind": kind} for kind in aws_optimise.Kind]
        savings["skipped"] = [
            {"resource_kind": kind, "reason": reason, "count": 2}
            for reason in aws_optimise.SkipReason
            for kind in account_words.RESOURCE
        ]
        rows = savings["unmatched"]["rows"]
        savings["unmatched"]["rows"] = [rows[0] | {"reason": r} for r in aws_costs.Reason]
        base = move["services"][0]
        move["services"] = [
            base | {"service": service, "estimated_target": None, "estimate_gap": gap}
            for service in aws_move.Service
            for gap in aws_move.EstimateGap
        ]
        move["blockers"] = [BLOCKER | {"kind": kind} for kind in aws_move.BlockerKind]
        move["not_priced"] = [
            {"service": service, "reason": reason, "count": 1}
            for reason in aws_move.Reason
            for service in aws_move.Service
        ]
        move["item_notes"] = [
            {"service": service, "note": note, "count": 1}
            for note in aws_move.Note
            for service in aws_move.Service
        ]
        move["not_included"] = list(aws_move.NotIncluded)
        move["commitments"][0]["tied_to"] = list(aws_move.TiedTo)
        reports = build(made)
        text = text_of(reports)
        notes = " ".join(row["Notes"] for row in rows_of(reports))
        for table in ("SKIPPED", "UNMATCHED", "ESTIMATE_GAP", "NOT_PRICED", "ITEM_NOTE"):
            for sentence in getattr(account_words, table).values():
                assert sentence in notes, sentence
        for table in ("NOT_INCLUDED", "TIED_TO", "BLOCKER_NOTE", "ESTIMATE_GAP", "KIND_REASON"):
            for sentence in getattr(account_words, table).values():
                assert sentence in text and sentence in notes, sentence

    @pytest.mark.parametrize("code", aws_optimise.NoPlan)
    def test_why_there_is_no_plan(self, code: str) -> None:
        made = document(estate())
        made["aws"]["savings"]["no_plan"] = code
        reports = build(made)
        assert account_words.NO_PLAN[code] in text_of(reports)
        assert rows_of(reports, "No Savings Plan in the total")

    def test_the_snapshots_of_a_region_have_a_name(self) -> None:
        made = document(estate())
        (base, *_) = made["aws"]["savings"]["options"]
        resource = {"kind": "snapshots_of_a_region", "region": REGION, "id": None, "name": None}
        made["aws"]["savings"]["options"] = [base | {"resource": resource}]
        reports = build(made)
        assert "1 Region with snapshots" in text_of(reports)
        assert "None" not in text_of(reports)

    def test_a_blocker_names_its_resources_and_how_many_more(self) -> None:
        made = document(estate())
        made["aws"]["move"] |= {"blockers": [BLOCKER], "blockers_count": 1}
        reports = build(made)
        text = text_of(reports)
        assert "Database class, postgres, Multi-AZ" in text
        assert "Used by db-0, db-1, db-2, db-3, db-4 and 25 more." in text
        (row,) = rows_of(reports, "Cannot move as it is")
        assert row["ID"].split("; ") == BLOCKER["resources"]
        assert row["Count"] == "30" and "10 more use it" in row["Notes"]
        assert "Closest alternative: db.r6g.large." in row["Notes"]

    def test_a_long_description_of_a_plan_is_whole(self) -> None:
        made = document(estate())
        proposed = "Compute Savings Plan, 1 year, no upfront, 1234.5678 USD per hour"
        made["aws"]["savings"]["suggestions"][0] |= {"current": "on demand", "proposed": proposed}
        assert f"on demand to {proposed}" in text_of(build(made))

    def test_codes_never_reach_a_reader(self) -> None:
        reports = build(document(estate()))
        code = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b")
        assert code.findall(text_of(reports)) == []
        assert [c for row in rows_of(reports) for v in row.values() for c in code.findall(v)] == []


class TestSource:
    @pytest.mark.parametrize("connected", [False, True])
    def test_both_files_say_in_the_summary_where_the_figures_come_from(
        self, connected: bool
    ) -> None:
        reports = build_account_reports(
            document(estate()), generated_at=GENERATED_AT, connected=connected
        )
        text, note = text_of(reports), source_note("AWS", connected=connected)
        assert text.index("You could save, a month") < text.index(note)
        assert text.index(note) < text.index("What to know about these figures")
        assert rows_of(reports, "Summary")[0]["Notes"] == note
        assert source_note("AWS", connected=not connected) not in text
        assert ("uploaded" in note, "did not check" in note) == (not connected,) * 2


class TestMissing:
    def test_without_a_bill_nothing_reads_as_zero(self) -> None:
        reports = build(document(inventory(servers=(server(kind="x9.large"),))))
        text = text_of(reports)
        assert "Your cost is not available." in text and account_report.BY_LIST in text
        assert "Total cost Not known" in text and "You could save, a month Not priced" in text
        assert "0.00" not in text.split("Data to move")[0]  # there is no data to move
        summary = {row["Item"]: row for row in rows_of(reports, "Summary")}
        assert "Total cost" not in summary
        assert summary["All suggestions"]["Saving (USD a month)"] == "Not priced"
        assert summary["Move, estimate"]["After (USD a month)"] == "Not known"
        (row,) = rows_of(reports, "Move by service, AWS list prices")
        assert row["Today (USD a month)"] == row["After (USD a month)"] == "Not priced"

    @pytest.mark.parametrize("code", account_words.SAVINGS_UNAVAILABLE)
    def test_without_savings_and_a_move(self, code: str) -> None:
        made = document(estate(), None)
        made["aws"] |= no_advice(code, None)
        reports = build(made)
        text = text_of(reports)
        assert "You could save, a month Not known" in text
        assert account_words.SAVINGS_UNAVAILABLE[code] in text
        assert "move" not in text.replace("may not move", "")
        assert not [r for r in rows_of(reports) if "Move" in r["Item"]]

    @pytest.mark.parametrize("code", account_words.MOVE_UNAVAILABLE)
    def test_a_move_that_could_not_be_compared_says_why(self, code: str) -> None:
        made = document(estate(), None)
        made["aws"]["move_unavailable"] = code
        reports = build(made)
        assert account_words.MOVE_UNAVAILABLE[code] in text_of(reports)
        assert any(r["Item"] == "Move, estimate" for r in rows_of(reports, "Summary"))

    def test_an_empty_account(self) -> None:
        text = text_of(build(document(inventory(), None)))
        assert account_words.SAVINGS_UNAVAILABLE["no_resources"] in text

    def test_totals_that_the_bill_does_not_have(self) -> None:
        made = document(estate())
        made["aws"]["cost"] |= {"total": None, "net_total": None, "credits": None}
        reports = build(made)
        assert "Total cost, November 2026, before negotiated discounts Not known" in text_of(
            reports
        )
        summary = {row["Item"]: row["Today (USD a month)"] for row in rows_of(reports, "Summary")}
        assert summary["Total cost"] == summary["Total after your discounts"] == "Not known"

    def test_a_transfer_in_one_region_is_no_charge_and_not_zero(self) -> None:
        reports = build(
            document(estate(), MoveRequest(REGION, False, 0, None)),
        )
        assert "No charge" in text_of(reports)
        costs = [r["Paid once (USD)"] for r in rows_of(reports, "One-time cost")]
        assert costs[0] == "No charge"


class TestUnknownData:
    """What was not read, or has no size, is never 0."""

    def rows(self, made: dict[str, Any]) -> dict[str, dict[str, str]]:
        reports = build(made)
        found = [r for r in rows_of(reports) if r["Section"].startswith("Data to move")]
        found += rows_of(reports, "One-time cost")
        return {row["Item"]: row for row in found if row["Item"]}

    def unread(self, estate: AwsInventory, *parts: str) -> dict[str, Any]:
        return document(replace(estate, regions=(Region(REGION, parts),)))

    def priced(self, made: dict[str, Any], cost: str = "8.60") -> dict[str, Any]:
        """The made-up price file has no price for a transfer."""
        made["aws"]["move"]["data"][0] |= {"transfer_cost": cost, "transfer_status": "priced"}
        made["aws"]["move"]["transfer_total"] = cost
        return made

    def test_nothing_was_read(self) -> None:
        made = self.unread(inventory(servers=(server(),)), "disks", "databases", "buckets")
        rows = self.rows(made)
        sizes = [rows[name]["Size (GB)"] for name in ("Disks", "Databases", "Buckets")]
        total = rows["Disks, databases, buckets and file systems"]
        assert {*sizes, total["Size (GB)"], total["Paid once (USD)"]} == {"Not known"}
        assert "disks, databases, buckets" in total["Notes"]
        transfer = rows["Data transfer between Regions"]
        assert transfer["Paid once (USD)"] == "Not known"
        assert "could not be read" in transfer["Notes"]
        text = text_of(build(made)).split("Data to move and one-time cost")[1]
        assert "0.00" not in text.split("Commitments that may not move")[0]

    def test_a_part_was_not_read(self) -> None:
        cost = "8.60"
        made = self.priced(self.unread(inventory(disks=(disk(),)), "databases"), cost)
        rows = self.rows(made)
        assert rows["Disks"]["Size (GB)"] == "100.00"
        assert rows["Databases"]["Size (GB)"] == "Not known"
        assert rows["Buckets"]["Size (GB)"] == "0.00"  # there are none
        total = rows["Disks, databases, buckets and file systems"]
        assert (total["Size (GB)"], total["Paid once (USD)"]) == ("100.00", cost)
        assert "databases" in total["Notes"]
        transfer = rows["Data transfer between Regions"]
        assert transfer["Paid once (USD)"] == cost
        assert "could not be read" in transfer["Notes"]
        assert "could not be read" in rows["Both sides for 30 days"]["Notes"]
        assert total["Notes"] in text_of(build(made))

    @pytest.mark.parametrize("objects", [None, 5])
    def test_a_bucket_without_a_size(self, objects: int | None) -> None:
        lost = bucket(storage=(), objects=objects)
        rows = self.rows(document(inventory(buckets=(lost,))))
        total = rows["Disks, databases, buckets and file systems"]
        for row in (rows["Buckets"], total):
            assert row["Size (GB)"] == "Not known"
        assert rows["Disks"]["Size (GB)"] == "0.00"
        assert total["Paid once (USD)"] == "Not known"
        assert rows["Data transfer between Regions"]["Paid once (USD)"] == "Not known"
        both = self.rows(self.priced(document(inventory(buckets=(lost,), disks=(disk(),)))))
        assert both["Disks, databases, buckets and file systems"]["Size (GB)"] == "100.00"
        assert (
            "Without 1 item of unknown size."
            in both["Disks, databases, buckets and file systems"]["Notes"]
        )
        assert both["Data transfer between Regions"]["Paid once (USD)"] == "8.60"
        assert "size is not known" in both["Data transfer between Regions"]["Notes"]

    def test_a_bucket_without_a_region_is_named_with_the_total(self) -> None:
        made = document(inventory(servers=(server(),), buckets=(bucket(region=None),)))
        transfer = self.rows(made)["Data transfer between Regions"]
        assert transfer["Paid once (USD)"] == "Not known"

    def test_nothing_to_move_is_really_0(self) -> None:
        rows = self.rows(document(inventory(servers=(server(),))))
        assert rows["Disks, databases, buckets and file systems"]["Size (GB)"] == "0.00"
        assert rows["Data transfer between Regions"]["Paid once (USD)"] == "0.00"

    def test_one_region_that_was_read_does_not_hide_the_other(self) -> None:
        other = "us-east-1"
        made = document(
            replace(
                inventory(disks=(disk(),)),
                regions=(Region(REGION, ()), Region(other, ("disks",))),
            ),
            replace(MOVE, source_regions=(REGION, other)),
        )
        found = {
            row["Region"]: row["Size (GB)"] for row in rows_of(build(made), "Data to move, total")
        }
        assert found == {REGION: "100.00", other: "Not known"}

    def test_a_move_in_one_region_stays_free(self) -> None:
        made = document(
            replace(inventory(disks=(disk(),)), regions=(Region(REGION, ("buckets",)),)),
            MoveRequest(REGION, False, 0, None),
        )
        rows = self.rows(made)
        assert rows["Data transfer between Regions"]["Paid once (USD)"] == "No charge"
        assert rows["Disks, databases, buckets and file systems"]["Paid once (USD)"] == "No charge"
        assert rows["Buckets"]["Size (GB)"] == "Not known"


class TestBillOutsideTheComparison:
    WORDS = "of your bill is not in this comparison."

    def reports(self, not_analysed: str | None) -> tuple[str, str]:
        made = document(estate_with_estimate())
        made["aws"]["move"]["bill"] |= {"total": "5020.10", "not_analysed": not_analysed}
        reports = build(made)
        (row,) = [r for r in rows_of(reports, "Summary") if r["Item"] == "Move, estimate"]
        return text_of(reports), row["Notes"]

    def test_both_files_warn_with_the_amount(self) -> None:
        for text in self.reports("5020.00"):
            assert f"USD 5,020.00 {self.WORDS}" in text

    @pytest.mark.parametrize("amount", ["0.00", "-3.00", None])
    def test_nothing_above_zero_is_no_warning(self, amount: str | None) -> None:
        for text in self.reports(amount):
            assert self.WORDS not in text


class TestDiscountLabels:
    @pytest.mark.parametrize("known", [True, False])
    def test_every_total_says_if_it_is_after_the_discounts(self, known: bool) -> None:
        cost = estate().cost
        net = [
            replace(one, net_amortized=one.amortized / 2 if known else None) for one in cost.lines
        ]
        made = document(estate(cost=replace(cost, lines=tuple(net))))
        reports = build(made)
        text = text_of(reports)
        assert "Total cost, November 2026, before negotiated discounts USD 1,467.01" in text
        label = "Whole bill, after your discounts" if known else "Whole bill, before any discounts"
        amount = "733.50" if known else "1467.01"
        assert f"{label} USD {Decimal(amount):,}" in text
        rows = {row["Item"]: row for row in rows_of(reports, "The bill and the move")}
        assert rows[label]["Today (USD a month)"] == amount
        summary = {row["Item"]: row for row in rows_of(reports, "Summary")}
        assert "before negotiated discounts" in summary["Total cost"]["Notes"].lower()
        suggestions = summary["All suggestions"]
        assert suggestions["Today (USD a month)"] == amount
        assert ("after your discounts" in suggestions["Notes"]) is known
        assert ("after your discounts" in text) is known

    def test_list_prices_have_no_discounts(self) -> None:
        reports = build(document(inventory(servers=(server(),))))
        assert "after your discounts" not in text_of(reports) + str(rows_of(reports))


class TestLongLists:
    def test_the_pdf_says_what_it_leaves_out_and_the_csv_has_the_whole_result(self) -> None:
        disks = tuple(disk(n, size=100 + n, state="available", attached_to=()) for n in range(502))
        reports = build(document(inventory(disks=disks), None))
        text = text_of(reports)
        assert "Showing the largest 50 of 502. This PDF leaves out 452." in text
        assert "The CSV file has the first 500." in text
        assert len(re.findall(r"\bvol-", text)) == 50
        rows = rows_of(reports, "Suggestion")
        assert len(rows) == 501
        assert (rows[-1]["Item"], rows[-1]["Count"]) == ("More rows", "2")

    def test_the_largest_result_stays_small_and_fast(self) -> None:
        """Every list at its cap, with the longest texts."""
        made = document(estate())
        savings, move = made["aws"]["savings"], made["aws"]["move"]
        name = "\U0001f600" * 256
        for field in ("suggestions", "options"):
            row = copy.deepcopy(savings[field][0])
            row["resource"] |= {"name": name, "id": name}
            row["notes"] = list(aws_optimise.SuggestionNote)
            savings[field] = [row] * 500
            savings[f"{field}_count"] = 38_000
        blocker = BLOCKER | {"name": name, "resources": [name] * 20}
        move |= {"blockers": [blocker] * 500, "blockers_count": 5_000}
        move |= {"commitments": move["commitments"] * 500, "commitments_count": 2_000}
        made["aws"]["servers"] = [made["aws"]["servers"][0] | {"name": name}] * 500
        started = time.monotonic()
        reports = build(made)
        assert time.monotonic() - started < 20  # about 1 s; the worker has 240 s
        assert len(pdf_objects(reports.pdf)) < 200 and len(reports.pdf) < 2_000_000
        assert len(rows_of(reports)) > 2_000 and len(reports.csv) < 25_000_000
        # Even the longest cell is whole.
        first = rows_of(reports, "Cannot move as it is")[0]
        assert first["ID"] == "; ".join([name] * 20)


HOSTILE = [
    '=HYPERLINK("http://x")',
    "+1",
    "-1",
    "@SUM(A1)",
    "\uff1d1",
    ") Tj ET /JS (x",
    "\\",
    "<script>alert(1)</script>",
    "%PDF-1.4 endstream endobj",
    "\u05e9\u05dc\u05d5\u05dd \u0645\u0631\u062d\u0628\u0627",
    "a\u202eb",
    "\U0001f468\u200d\U0001f469\u200d\U0001f467 family",
    "x" * 256,
    "\u65e5" * 256,
]


class TestHostileNames:
    @pytest.mark.parametrize("name", HOSTILE)
    def test_a_name_breaks_neither_file(self, name: str) -> None:
        made = document(
            replace(
                estate(
                    servers=(server(1, name=name, cpu=cpu(20, 10, 30)),),
                    databases=(database(name),),
                    buckets=(bucket(name),),
                    commitments=(commitment("reserved_server", description=name, region=REGION),),
                    cost=bill(
                        line("APS3-BoxUsage:m5.xlarge", "1440", "720"),
                        line("x", "9", "1", name),
                        payments=(paid("BoxUsage:m5.xlarge", "1440", "720"),),
                    ),
                ),
                label=name,
                regions=(Region(REGION, ("memory",)),),
            )
        )
        made["aws"]["move"] |= {"blockers": [BLOCKER | {"name": name, "resources": [name]}]}
        plain = build(document(estate()))
        reports = build(made)
        text_of(reports)  # refuses anything but text and shading in a page
        assert len(pdf_objects(reports.pdf)) < len(pdf_objects(plain.pdf)) + 8
        cells = [cell for row in csv_cells(reports.csv) for cell in row]
        assert not [cell for cell in cells if cell[:1] in FORMULA_TRIGGERS]
        shown = name.replace("\u202e", "?")
        assert any(cell in (shown, f"'{shown}") for cell in cells)

    def test_a_negative_amount_is_escaped_too(self) -> None:
        made = document(estate())
        made["aws"]["cost"]["credits"] = "-14.20"
        reports = build(made)
        rows = {row["Item"]: row["Today (USD a month)"] for row in rows_of(reports, "Summary")}
        assert rows["Credits"] == "'-14.20"
        assert "USD -14.20" in text_of(reports)


def test_the_document_names_every_section_and_column() -> None:
    contract = (ROOT / "docs" / "aws-assessment-api.md").read_text()
    source = inspect.getsource(account_report)
    sections = set(re.findall(r'_Row\(\s*"([^"]+)"', source))
    sections |= set(re.findall(r'section = "([^"]+)"', source))
    sections |= {"Suggestion", "Option, not in the total"}
    sections.discard("Section")
    row = next(one for one in contract.splitlines() if one.startswith("| `Section` |"))
    assert set(re.findall(r"`([^`]+)`", row)) - {"Section"} == sections


def test_the_files_do_not_depend_on_the_moment() -> None:
    made = document(estate())
    assert build(made) == build(made)
    later = build_account_reports(made, generated_at=datetime(2027, 1, 1, tzinfo=UTC))
    assert "2027-01-01 00:00 UTC" in pdf_text(later.pdf)
