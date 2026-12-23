"""Savings and the move in the result of an AWS account assessment (docs/aws-assessment-api.md)."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aws_cost_helpers import (
    RDS,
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
    server_bill,
)
from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core import aws_costs, aws_move, aws_optimise
from migrateiq.core.aws_inventory import WARNING_PAYMENTS_EXCEED_LINES, AwsInventory, RegionStatus
from migrateiq.core.price_snapshot import seal
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.service_prices import parse_service_prices
from migrateiq.services import aws_advice, pricing_source
from migrateiq.services.aws_advice import advice
from migrateiq.services.validation import MoveRequest

DOC = Path(__file__).resolve().parents[2] / "docs" / "aws-assessment-api.md"
TARGET = "ap-southeast-1"
BIG = {"cpu": cpu(20, 10, 30)}  # a server that is too large


ENUMS = [
    one
    for module in (aws_costs, aws_optimise, aws_move)
    for _, one in inspect.getmembers(module, inspect.isclass)
    if issubclass(one, StrEnum) and one.__module__ == module.__name__
]


def enum_name(one: type[StrEnum]) -> str:
    return f"{one.__module__.rpartition('.')[2]}.{one.__name__}"


class Log:
    def __init__(self) -> None:
        self.errors: list[tuple[str, dict[str, Any]]] = []

    def error(self, event: str, **fields: Any) -> None:
        self.errors.append((event, fields))


def move(**changes: Any) -> MoveRequest:
    return replace(MoveRequest(TARGET, True, 30, None), **changes)


def run(
    estate: AwsInventory,
    asked: MoveRequest | None = None,
    load: Callable[[str], Any] = price_file,
) -> dict[str, Any]:
    log = Log()
    # Through JSON, as it is stored: every code must be plain text.
    result: dict[str, Any] = json.loads(json.dumps(advice(estate, asked, load, log)))
    assert log.errors == []
    return result


def estate(**changes: Any) -> AwsInventory:
    """Something for every part of the contract."""
    parts: dict[str, Any] = {
        "servers": (
            server(1, name="web-1", **BIG),
            server(2, "x9.large", lifecycle="spot"),
            server(3, state="stopped"),
        ),
        "disks": (disk(1), disk(2, state="available", attached_to=())),
        "databases": (database(),),
        "buckets": (bucket(), bucket("lost", region=None)),
        "commitments": (commitment("reserved_database", region=REGION, description="db.m4.large"),),
        "cost": bill(
            line("APS3-BoxUsage:m5.xlarge", "144", "720"),
            line("APS3-EBS:VolumeUsage.gp2", "20", "200", "EC2 - Other"),
            line("Requests", "7.005", "1", "Amazon Route 53", region="global"),
            payments=(paid("BoxUsage:m5.xlarge", "144", "720"),),
        ),
    }
    return inventory(**(parts | changes))


def shape(value: Any) -> Any:
    """The keys, all the way down. Lists by their first row."""
    if isinstance(value, dict):
        return {key: shape(inner) for key, inner in value.items()}
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return [shape(value[0])]
    return None


def documented(field: str) -> dict[str, Any]:
    """The example in the document that has this field."""
    blocks = map(json.loads, re.findall(r"```json\n(.*?)```", DOC.read_text(), re.S))
    found: dict[str, Any] = next(block for block in blocks if field in block)
    return found


class TestContract:
    def test_the_examples_in_the_document_have_exactly_the_fields_of_the_result(self) -> None:
        savings, moving = documented("suggestions"), documented("blockers")
        result = run(estate(), move(source_regions=(REGION, "eu-west-1")))
        assert result["savings"]["options"]  # rows like those of `suggestions`
        assert shape(savings) == shape(result["savings"] | {"options": []})
        assert shape(savings["suggestions"]) == shape(result["savings"]["options"])
        found = result["move"]
        # The made-up prices of both Regions are the same, so nothing is missing at the target.
        assert found["blockers"] == []
        assert shape({**moving, "blockers": []}) == shape(found)
        assert set(moving) == set(found)

    @pytest.mark.parametrize("codes", ENUMS, ids=enum_name)
    def test_the_document_lists_exactly_the_codes_of_the_calculation(
        self, codes: type[StrEnum]
    ) -> None:
        """Also of an enum that is new: each needs its own heading under "Codes"."""
        heading = rf"^### .*\(`{re.escape(enum_name(codes))}`\)$"
        (part,) = re.findall(rf"{heading}\n(.*?)(?=^##)", DOC.read_text(), re.S | re.M)
        assert re.findall(r"^\| `([^`]+)` \|", part, re.M) == list(codes)

    def test_the_document_lists_the_codes_for_a_missing_part(self) -> None:
        names = ("PRICES_UNAVAILABLE", "NO_RESOURCES", "NOTHING_TO_MOVE", "CALCULATION_FAILED")
        names += ("RESULT_TOO_LARGE", "OLDER_RESULT", "STORED_MOVE_NOT_VALID")
        text = DOC.read_text()
        assert all(f"`{getattr(aws_advice, name)}`" in text for name in names)
        assert f"`{WARNING_PAYMENTS_EXCEED_LINES}`" in text


class TestSavings:
    def test_the_amounts_come_from_the_bill_and_add_up(self) -> None:
        savings = run(estate())["savings"]
        assert savings["basis"] == "bill"
        assert savings["prices_as_of"] == datetime.now(UTC).date().isoformat()
        assert savings["today"] == "171.01"  # 171.005, rounded as in `cost.total`
        rows = savings["suggestions"]
        total = sum(Decimal(row["saving"]) for row in rows)
        assert Decimal(savings["saving"]) == total > 0
        assert Decimal(savings["after"]) == Decimal("171.01") - total
        assert [Decimal(r["saving"]) for r in rows] == sorted(
            (Decimal(r["saving"]) for r in rows), reverse=True
        )
        assert savings["suggestions_count"] == len(rows)
        assert savings["options_count"] == len(savings["options"]) > 0
        assert rows[0]["resource"] == {
            "kind": "server",
            "region": REGION,
            "id": f"i-{1:017x}",
            "name": "web-1",
        }
        assert rows[0]["notes"] == ["memory_not_reduced"]
        assert (rows[0]["cpu_p95"], rows[0]["cpu_maximum"]) == (20, 30)
        assert {"resource_kind": "server", "reason": "spot", "count": 1} in savings["skipped"]
        unmatched = savings["unmatched"]
        assert unmatched["count"] == len(unmatched["rows"])
        assert {"reason": "other_service", "amount": "7.01"} in unmatched["by_reason"]

    def test_without_a_bill_the_figures_are_marked_as_list_prices(self) -> None:
        savings = run(inventory(servers=(server(**BIG),)))["savings"]
        assert savings["basis"] == "list"
        assert "estimated_from_list_prices" in savings["limits"]
        assert savings["unmatched"] is None
        assert savings["today"] == "146.00"

    def test_an_unknown_total_is_null_and_not_zero(self) -> None:
        savings = run(inventory(servers=(server(kind="x9.large"),)))["savings"]
        assert (savings["today"], savings["after"], savings["saving"]) == (None, None, None)
        assert savings["skipped"] == [
            {"resource_kind": "server", "reason": "not_priced_or_not_in_the_bill", "count": 1}
        ]

    def test_a_long_list_is_cut_and_the_total_covers_all_of_it(self) -> None:
        disks = tuple(disk(n, size=100 + n, state="available", attached_to=()) for n in range(502))
        savings = run(inventory(disks=disks))["savings"]
        assert (len(savings["suggestions"]), savings["suggestions_count"]) == (500, 502)
        shown = sum(Decimal(row["saving"]) for row in savings["suggestions"])
        assert Decimal(savings["saving"]) > shown
        assert savings["suggestions"][0]["resource"]["id"] == f"vol-{501:017x}"

    def test_a_long_list_of_unmatched_cost_is_cut_too(self) -> None:
        lines = [line("x", str(n), "1", f"service {n}") for n in range(1, 61)]
        savings = run(estate(cost=bill(*lines)))["savings"]
        unmatched = savings["unmatched"]
        assert (len(unmatched["rows"]), unmatched["count"]) == (50, 60)
        assert unmatched["rows"][0]["amount"] == "60.00"
        assert unmatched["total"] == savings["today"] == "1830.00"

    def test_the_payment_at_the_start_and_the_replaced_commitment_are_named(self) -> None:
        one = database(kind="db.r5.large")
        costs = bill(line("APS3-InstanceUsage:db.r5.large", "180", "720", RDS))
        savings = run(inventory(costs, databases=(one,)))["savings"]
        (three,) = [r for r in savings["options"] if r["kind"] == "reserved_database"]
        assert three["upfront"] == "1800.00"
        assert three["notes"] == ["instead_of_1_year"]
        assert three["resource"]["name"] is None

    @pytest.mark.parametrize(
        ("changes", "note"),
        [
            ({"cpu": cpu(20, 10, 90)}, "too_small_for_the_highest_peak"),
            ({"kind": "m7a.xlarge", "cpu": cpu(20, 10, 30)}, "half_core_vcpus"),
        ],
    )
    def test_warnings_are_codes(self, changes: dict[str, Any], note: str) -> None:
        estate = inventory(servers=(server(**changes),))
        savings = run(estate, load=lambda region: price_file(region, m8i="0.15"))["savings"]
        rows = savings["suggestions"] + savings["options"]
        assert note in {code for row in rows for code in row["notes"]}

    def test_a_class_of_databases_without_a_reservation_is_named(self) -> None:
        costs = bill(line("InstanceUsage:db.m5.xlarge", "288", "720", RDS))
        savings = run(inventory(costs, databases=(database(cpu=cpu()),)))["savings"]
        skipped = {(one["resource_kind"], one["reason"]) for one in savings["skipped"]}
        assert ("database_class", "no_reservation_is_sold") in skipped

    def test_a_plan_with_room_makes_changes_options(self) -> None:
        kind = "m5.xlarge"
        costs = server_bill(kind, paid(f"BoxUsage:{kind}", "144", "720"))
        plan = commitment(hourly_commitment=Decimal(5))
        savings = run(inventory(costs, servers=(server(**BIG),), commitments=(plan,)))["savings"]
        assert savings["suggestions"] == [] and savings["saving"] == "0.00"
        assert savings["no_plan"] == "an_existing_plan_is_not_used_up"
        assert "existing_plan_may_already_pay" in savings["options"][0]["notes"]


class TestMove:
    def test_it_is_null_without_a_code_when_nobody_asked(self) -> None:
        result = run(estate())
        assert (result["move"], result["move_unavailable"]) == (None, None)

    def test_the_parts_of_the_bill_add_up(self) -> None:
        found = run(estate(), move())["move"]
        real = sum(Decimal(s["real_today"]) for s in found["services"])
        rest = Decimal(found["bill"]["not_analysed"]) + Decimal(found["bill"]["staying"])
        assert abs(real + rest - Decimal(found["bill"]["total"])) <= Decimal("0.05")
        assert found["source_regions"] == [REGION] and found["account"] == "same"
        assert found["buckets_without_region"] == 1
        assert found["not_included"] == list(aws_move.NOT_PRICED_NEEDS)
        estimated = [s for s in found["services"] if s["estimated_target"]]
        assert found["estimate"]["today"] == str(sum(Decimal(s["real_today"]) for s in estimated))
        assert found["estimate"]["not_estimated"] == len(found["services"]) - len(estimated)

    def test_a_service_without_a_common_price_has_null_and_not_zero(self) -> None:
        found = run(inventory(servers=(server(kind="x9.large"),)), move())["move"]
        (row,) = found["services"]
        assert (row["list_today"], row["list_target"], row["real_today"]) == (None, None, None)
        assert (found["list_today"], found["estimate"], found["bill"]) == (None, None, None)
        assert found["both_sides"]["cost"] is None and found["both_sides"]["not_priced"] == 1

    def test_without_sources_the_target_itself_moves_only_to_another_account(self) -> None:
        both = inventory(
            servers=(server(1), server(2, region=TARGET)),
            regions=(RegionStatus(REGION, ()), RegionStatus(TARGET, ())),
        )
        assert run(both, move())["move"]["source_regions"] == [REGION]
        other = run(both, move(same_account=False))["move"]
        assert other["source_regions"] == [REGION, TARGET]
        assert "transfer_between_zones" in other["not_included"]
        assert run(both, move(target_region=REGION))["move"]["source_regions"] == [TARGET]

    def test_a_region_that_is_not_in_the_file_is_named_and_the_rest_is_compared(self) -> None:
        found = run(estate(), move(source_regions=("us-east-1", REGION)))["move"]
        assert found["source_regions"] == [REGION]
        assert found["regions_left_out"] == [{"region": "us-east-1", "reason": "not_in_file"}]

    @pytest.mark.parametrize(
        ("resources", "asked"),
        [
            ({}, move()),
            ({"servers": (server(),)}, move(source_regions=("us-east-1",))),
            ({"servers": (server(region=TARGET),)}, move()),
            ({"buckets": (bucket(region=None),)}, move()),
        ],
    )
    def test_nothing_to_move_has_its_own_code(self, resources: Any, asked: MoveRequest) -> None:
        result = run(inventory(**resources), asked)
        assert (result["move"], result["move_unavailable"]) == (None, "nothing_to_move")

    def test_blockers_have_the_most_resources_first_and_few_of_them(self) -> None:
        """With the real files: these types are sold in Mumbai or Virginia and not in Chile."""
        now = datetime.now(UTC)

        def load(region: str) -> Any:
            document = json.loads(
                (pricing_source.SERVICE_PRICES_DIR / f"{region}.json").read_text()
            )
            document["generated_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")  # they expire
            return parse_service_prices(seal(document), now=now)

        servers = (server(0, "t2.medium"), *(server(n, "m4.xlarge") for n in range(1, 31)))
        found = run(inventory(servers=servers), move(target_region="sa-west-1"), load)["move"]
        assert found["blockers_count"] == len(found["blockers"]) == 2
        first = found["blockers"][0]
        assert (first["name"], len(first["resources"]), first["resources_count"]) == (
            "m4.xlarge",
            20,
            30,
        )
        assert first["alternative"]
        assert set(first) == set(documented("blockers")["blockers"][0])

    def test_a_small_hourly_commitment_keeps_its_digits(self) -> None:
        plan = commitment(hourly_commitment=Decimal("0.0000000001"))
        found = run(estate(commitments=(plan,)), move(same_account=False))["move"]
        assert found["commitments"][0]["hourly_commitment"] == "0.0000000001"
        assert found["commitments"][0]["tied_to"] == ["account"]


class TestPrices:
    def test_only_the_regions_in_use_and_the_target_are_loaded_once(self) -> None:
        loaded: list[str] = []

        def load(region: str) -> Any:
            loaded.append(region)
            return price_file(region)

        run(estate(), move(), load)
        assert sorted(loaded) == [REGION, TARGET]

    def test_refused_prices_leave_a_code(self) -> None:
        def refuse(_region: str) -> Any:
            raise ServiceUnavailableError("pricing_provider_not_available")

        result = run(estate(), move(), refuse)
        assert result == {
            "savings": None,
            "savings_unavailable": "prices_unavailable",
            "move": None,
            "move_unavailable": "prices_unavailable",
        }

    def test_a_refused_target_does_not_take_the_savings_away(self) -> None:
        def load(region: str) -> Any:
            if region == TARGET:
                raise ServiceUnavailableError("pricing_provider_not_available")
            return price_file(region)

        result = run(estate(), move(), load)
        assert result["savings"] and result["savings_unavailable"] is None
        assert result["move_unavailable"] == "prices_unavailable"

    @pytest.mark.parametrize("flag", [False, None, 1])
    def test_a_result_that_is_not_presentable_is_never_returned(
        self, monkeypatch: pytest.MonkeyPatch, flag: Any
    ) -> None:
        """CLAUDE.md rule 13."""
        for name in ("find_savings", "plan_move"):
            real = getattr(aws_advice, name)
            monkeypatch.setattr(
                aws_advice, name, lambda *a, r=real: replace(r(*a), customer_presentable=flag)
            )
        result = run(estate(), move())
        assert (result["savings"], result["move"]) == (None, None)
        assert result["savings_unavailable"] == result["move_unavailable"] == "prices_unavailable"

    def test_a_region_without_a_price_file_is_named(self) -> None:
        gov = "us-gov-west-1"
        both = inventory(
            servers=(server(1, **BIG), server(2, region=gov)),
            regions=(RegionStatus(REGION, ()), RegionStatus(gov, ())),
        )
        result = run(both, move())
        assert result["savings"]["regions_not_priced"] == [gov]
        assert result["move"]["regions_left_out"] == [{"region": gov, "reason": "no_prices"}]
        only = replace(both, servers=both.servers[1:])
        result = run(only, move())
        assert result["savings_unavailable"] == result["move_unavailable"] == "prices_unavailable"

    def test_an_account_with_nothing_in_it(self) -> None:
        assert run(inventory())["savings_unavailable"] == "no_resources"

    def test_an_error_is_logged_without_its_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_: Any) -> Any:
            raise ValueError("SECRET-NAME")

        monkeypatch.setattr(aws_advice, "compute_costs", fail)
        monkeypatch.setattr(aws_advice, "plan_move", fail)
        log = Log()
        result = advice(estate(), move(), price_file, log)
        assert result["savings_unavailable"] == result["move_unavailable"] == "calculation_failed"
        assert log.errors == [
            ("aws_advice_failed", {"part": "savings", "error_type": "ValueError"}),
            ("aws_advice_failed", {"part": "move", "error_type": "ValueError"}),
        ]


class TestPriceFiles:
    @pytest.fixture
    def files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        """One file, with a date that a test can change."""
        monkeypatch.setattr(pricing_source, "SERVICE_PRICES_DIR", tmp_path)
        source = Path(aws_optimise.__file__).with_name("service_prices") / "sa-west-1.json"
        document = json.loads(source.read_text())

        def write(name: str, days: int = 0) -> None:
            stamp = datetime.fromtimestamp(datetime.now(UTC).timestamp() - days * 86_400, UTC)
            document["generated_at"] = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
            (tmp_path / f"{name}.json").write_text(json.dumps(seal(document)))

        return SimpleNamespace(write=write)

    def test_there_is_one_for_every_region(self) -> None:
        assert pricing_source.service_price_regions() == REGION_NAMES.keys()

    def test_a_fresh_one_is_read(self, files: SimpleNamespace) -> None:
        files.write("sa-west-1")
        assert pricing_source.get_service_prices("sa-west-1").region == "sa-west-1"

    @pytest.mark.parametrize(("name", "days"), [("sa-west-1", 36), ("us-east-1", 0)])
    def test_an_old_one_or_one_of_another_region_is_refused_and_logged(
        self,
        files: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        log_capture: Any,
        name: str,
        days: int,
    ) -> None:
        monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
        files.write(name, days)
        with pytest.raises(ServiceUnavailableError):
            pricing_source.get_service_prices(name)
        # The existing alarm matches this event.
        assert [r["message"] for r in log_capture.records] == ["price_snapshot_refused"]

    @pytest.mark.parametrize("region", ["../price_snapshots/us-east-1", "us-gov-west-1", ""])
    def test_no_path_is_built_from_an_unknown_region(self, region: str) -> None:
        with pytest.raises(ServiceUnavailableError):
            pricing_source.get_service_prices(region)
