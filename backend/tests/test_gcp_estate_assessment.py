"""Google Cloud to AWS assessments, from the upload link to the result
(docs/gcp-assessment-api.md)."""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api_helpers import (
    CSV_TYPE,
    REPORTS_BUCKET,
    XLSX_TYPE,
    FakeContext,
    api_event,
    put_object,
    queued_messages,
    response_body,
    run_worker,
    seed_assessment,
)
from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core import aws_inventory, azure_inventory, gcp_inventory, gcp_words
from migrateiq.core.gcp_move import NOT_PRICED, OtherCost
from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.handlers import (
    assessment_list,
    assessment_start,
    assessment_worker,
    upload_url,
)
from migrateiq.services import gcp_estate, pricing_source, processing, results
from migrateiq.services.gcp_estate import gcp_document
from migrateiq.services.models import kind_of
from report_helpers import csv_cells, pdf_text
from test_aws_account_assessment import (
    JSON_TYPE,
    MOVE,
    OK,
    SERVER_BODY,
    get,
    is_visible,
    item_of,
    report,
    start,
    store_document,
    stored_document,
    update,
)
from test_aws_inventory import valid as valid_aws
from test_azure_move import FIXTURE, SIZES
from test_azure_move import valid as valid_azure
from test_gcp_inventory import accept, commitment, encode, node_group, without_cost
from test_gcp_move import (
    BALANCED,
    CORE,
    EMPTY,
    FEE_3,
    FLEXIBLE,
    PRICES,
    STANDARD,
    account,
    covered,
    fee,
    ident,
    inventory_file,
    paid,
    store,
    vm,
    volume,
)

MUMBAI = "ap-south-1"
REGION = {"target_region": MUMBAI}
OTHER = {"target_region": "us-east-1"}
MIB = 1024 * 1024
DOC = Path(__file__).parents[2] / "docs" / "gcp-assessment-api.md"


def fresh(prices: Any) -> Any:
    """The made-up prices as if they were made now, so that the tests do not grow old."""
    found = copy.copy(prices)
    found._generated_at = datetime.now(UTC)
    return found


@pytest.fixture(autouse=True)
def _prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processing, "get_service_prices", lambda _region: fresh(PRICES))
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: fresh(SIZES))


def bill(*extra: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """605.01 of real cost, 100 of one-time credits and 90 of tax."""
    rows = [
        paid("servers", "web", CORE, "550", credits={"SUSTAINED_USAGE_DISCOUNT": "-50"}),
        paid("disks", "data", BALANCED, "30"),
        paid("buckets", "images", STANDARD, "20", "Cloud Storage"),
        paid(None, None, "Support", "50.005", "Support", credits={"PROMOTION": "-100"}),
        fee("5"),
        paid(None, None, None, "90", kind="tax", project=None),
        *extra,
    ]
    found = account(*rows)
    return found | {"counted": [{"project": "p1", "service": "Cloud Run", "count": 3}]} | changes


def estate(bills: list[dict[str, Any]] | None = None, **changes: Any) -> dict[str, Any]:
    """A server with its disk, a bucket in two regions, and a commitment, all in dollars."""
    project = {"key": "p1", "name": "Main", "billing_account": "b1", "unread": ["usage"]}
    own = {
        "label": "SECRET-LABEL",
        "projects": [project],
        "servers": [vm()],
        "disks": [volume(attached_to=[ident("servers", "web")])],
        "buckets": [store(location_type="dual-region")],
        "commitments": [commitment(id="p1/asia-south1/three", name="three", months=36)],
    }
    return inventory_file([bill()] if bills is None else bills, **(own | changes))


def uploaded(
    env: Any, content: bytes | None = None, *, tenant: str = "tenant-a", **put: Any
) -> SimpleNamespace:
    assessment = seed_assessment(env, tenant, content_type=JSON_TYPE, extra={"source": "gcp"})
    data = encode(estate()) if content is None else content
    put_object(env, assessment.key, data, **{"content_type": JSON_TYPE, **put})
    return assessment


def queued(env: Any, content: bytes | None = None, **kwargs: Any) -> SimpleNamespace:
    assessment = uploaded(env, content, **kwargs)
    tenant = kwargs.get("tenant", "tenant-a")
    assert response_body(start(assessment.assessment_id, REGION, tenant))["status"] == "QUEUED"
    env.calls.clear()
    return assessment


def completed(env: Any, content: bytes | None = None, **kwargs: Any) -> SimpleNamespace:
    assessment = queued(env, content, **kwargs)
    assert run_worker(kwargs.get("tenant", "tenant-a"), assessment.assessment_id) == OK
    return assessment


def shown(assessment: SimpleNamespace) -> dict[str, Any]:
    response = get(assessment.assessment_id)
    assert response["statusCode"] == 200, response
    found = response_body(response)["gcp"]
    assert isinstance(found, dict)
    return found


def built(file: dict[str, Any]) -> dict[str, Any]:
    """The `gcp` part of the stored document."""
    logger = SimpleNamespace(error=lambda *a, **k: pytest.fail(f"{a} {k}"))
    found = gcp_document(
        "a", accept(file), MUMBAI, lambda _: fresh(PRICES), lambda _: fresh(SIZES), logger
    )["gcp"]
    assert isinstance(found, dict)
    return found


def reports_of(env: Any, assessment: SimpleNamespace) -> tuple[str, str]:
    """The text of the stored PDF, and the cells of the CSV, one in a line."""
    item = item_of(env, assessment)
    pdf, csv = (
        env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item[f"report_{name}_key"])["Body"].read()
        for name in ("pdf", "csv")
    )
    return " ".join(pdf_text(pdf)), "\n".join(cell for row in csv_cells(csv) for cell in row)


class TestUploadLink:
    def upload(self, **changes: Any) -> dict[str, Any]:
        body = {
            "file_name": "migrateiq-gcp-inventory.json",
            "size": 20 * MIB,
            "content_type": JSON_TYPE,
            "source": "gcp",
        }
        return upload_url.handler(api_event(body=body | changes), FakeContext())

    def test_exactly_20_mib_is_accepted_and_the_source_is_stored(self, api_env: Any) -> None:
        assert gcp_inventory.MAX_BYTES == 20 * MIB
        assert self.upload()["statusCode"] == 200
        # Beside it is the slot of the daily limit.
        items = api_env.table.scan()["Items"]
        (item,) = [one for one in items if one["sk"].startswith("ASSESSMENT#")]
        assert item["source"] == "gcp" and kind_of(item) == "gcp_estate"

    @pytest.mark.parametrize(
        "changes",
        [
            {"size": 20 * MIB + 1},
            {"size": 0},
            {"size": 10, "file_name": "a.csv", "content_type": CSV_TYPE},
            {"size": 10, "file_name": "a.xlsx", "content_type": XLSX_TYPE},
            {"source": "GCP"},
            {"source": "gcp "},
            {"source": "google"},
            {"source": "gcp_estate"},
            {"source": ["gcp"]},
            {"source": {"gcp": 1}},
            {"source": None},
            {"kind": "gcp_estate"},
            {"tenant_id": "tenant-b"},
        ],
    )
    def test_anything_else_is_a_400(self, api_env: Any, changes: dict[str, Any]) -> None:
        response = self.upload(**changes)
        assert response["statusCode"] == 400
        assert response_body(response)["error"]["code"] == "validation_error"
        assert api_env.table.scan()["Count"] == 0


@pytest.mark.parametrize(
    ("item", "kind"),
    [
        ({"content_type": JSON_TYPE, "source": "gcp"}, "gcp_estate"),
        ({"content_type": CSV_TYPE, "source": "gcp"}, "servers"),
        ({"content_type": JSON_TYPE, "source": "GCP"}, "aws_account"),
    ],
)
def test_the_kind_comes_from_the_stored_item(item: dict[str, Any], kind: str) -> None:
    assert kind_of(item) == kind


class TestStart:
    @pytest.mark.parametrize(
        "body",
        [
            SERVER_BODY,
            {"move": MOVE},
            {},  # no Region is stored
            {"target_region": "ap-southeast-99"},
            {"target_region": "asia-south1"},  # one of Google
            {"target_region": "../us-east-1"},
            {"target_region": "AP-SOUTH-1"},
            {"target_region": ""},
            {"target_region": None},
            {"target_region": [MUMBAI]},
            REGION | {"source": "gcp"},
            REGION | {"tenant": "tenant-b"},
        ],
    )
    def test_any_other_body_is_a_400_and_changes_nothing(
        self, api_env: Any, body: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env)
        before = item_of(api_env, assessment)
        api_env.calls.clear()
        response = start(assessment.assessment_id, body)
        assert response["statusCode"] == 400
        assert response_body(response)["error"]["code"] == "validation_error"
        assert api_env.calls.operations == [] and queued_messages(api_env) == []
        assert item_of(api_env, assessment) == before

    def test_the_region_is_kept_and_can_change_until_the_scan_is_done(self, api_env: Any) -> None:
        assessment = uploaded(api_env, tag=None)
        for body in (REGION, OTHER, {}):
            assert response_body(start(assessment.assessment_id, body)) == {"status": "PENDING"}
        put_object(api_env, assessment.key, encode(estate()), content_type=JSON_TYPE)
        assert response_body(start(assessment.assessment_id, {}))["status"] == "QUEUED"
        assert response_body(start(assessment.assessment_id, REGION))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == OTHER

    @pytest.mark.parametrize("body", [{}, REGION])
    def test_another_tenants_file_looks_unknown(self, api_env: Any, body: dict[str, Any]) -> None:
        theirs = uploaded(api_env, tenant="tenant-b")
        api_env.calls.clear()
        foreign, unknown = start(theirs.assessment_id, body), start(str(uuid.uuid4()), body)
        assert foreign["statusCode"] == unknown["statusCode"] == 404
        assert api_env.calls.operations == [] and queued_messages(api_env) == []


def assert_same_fields(one: Any, other: Any, place: str = "") -> None:
    """The same fields and types. Of two lists the first entries count, if both have one."""
    if isinstance(one, dict) and isinstance(other, dict):
        assert one.keys() == other.keys(), place
        for name in one:
            assert_same_fields(one[name], other[name], f"{place}.{name}")
    elif isinstance(one, list) and isinstance(other, list):
        for pair in list(zip(one, other, strict=False))[:1]:
            assert_same_fields(*pair, f"{place}[0]")
    else:
        number = (int, float)
        both = type(one) in number and type(other) in number
        assert both or type(one) is type(other), place


class TestResult:
    def test_the_whole_way_gives_exactly_the_contract_body(self, api_env: Any) -> None:
        assessment = completed(api_env)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 200

        def item(kind: str, name: str, cost: str, **changes: Any) -> dict[str, Any]:
            return {
                "kind": kind,
                "id": ident(kind, name),
                "region": "asia-south1",
                "resources": [ident(kind, name)],
                "resources_count": 1,
                "target": None,
                "count": 1,
                "multi_az": False,
                "currency": "USD",
                "today": cost,
                "today_usd": cost,
                "aws_savings_plan": None,
                "reasons": [],
                "notes": [],
                "confidence": "normal",
            } | changes

        assert response_body(response) == {
            "status": "COMPLETED",
            "assessment_id": assessment.assessment_id,
            "kind": "gcp_estate",
            "reports": True,
            "gcp": {
                "label": "SECRET-LABEL",
                "collected_at": "2026-12-22T10:00:00Z",
                "target_region": MUMBAI,
                "complete": False,
                "month": "2026-11",
                "projects": [
                    {"key": "p1", "name": "Main", "billing_account": "b1", "unread": ["usage"]}
                ],
                "billing_accounts": [
                    {
                        "key": "b1",
                        "cost_status": "available",
                        "warnings": [],
                        "other_projects": False,
                    }
                ],
                "counts": {
                    "servers": 1,
                    "disks": 1,
                    "sql_instances": 0,
                    "alloydb_clusters": 0,
                    "alloydb_instances": 0,
                    "spanner_instances": 0,
                    "buckets": 1,
                    "commitments": 1,
                    "node_groups": 0,
                },
                "cost": [
                    {
                        "currency": "USD",
                        "total": "605.01",
                        "by_service": [
                            {"name": "Compute Engine", "amount": "535.00"},
                            {"name": "Support", "amount": "50.01"},
                            {"name": "Cloud Storage", "amount": "20.00"},
                        ],
                        "not_in_total": [
                            {"code": "one_time_credits", "amount": "-100.00"},
                            {"code": "tax", "amount": "90.00"},
                        ],
                    }
                ],
                "move": {
                    "prices_as_of": datetime.now(UTC).date().isoformat(),
                    "gcp_prices_as_of": None,
                    "totals": [
                        {
                            "currency": "USD",
                            "total": "605.01",
                            "compared": "530.00",
                            "not_compared": "20.00",
                            "not_analysed": "55.01",
                            "compared_share": "0.96",  # 530 of 550 is 0.9636
                        }
                    ],
                    "comparison": {
                        "items": 2,
                        "today_usd": "530.00",
                        "low_confidence_usd": "0.00",
                        "aws_on_demand": "158.72",
                        "aws_savings_plan": "114.92",
                        "saving_on_demand": "371.28",
                        "saving_savings_plan": "415.08",
                        "no_saving": None,
                    },
                    "commitments": [
                        {
                            "id": "p1/asia-south1/three",
                            "region": "asia-south1",
                            "state": "active",
                            "category": "machine",
                            "type": "GENERAL_PURPOSE_N2",
                            "months": 36,
                            "vcpus": 4,
                            "memory_gib": 16,
                            "gpus": 0,
                            "local_ssd_gib": 0,
                            "licences": 0,
                            "auto_renew": False,
                            "ends_at": commitment()["ends_at"],
                        }
                    ],
                    "spend_based_commitments": False,
                    "aws_on_demand": "161.72",
                    "aws_savings_plan": "117.92",
                    "without_aws_price": 0,
                    "made_smaller": 0,
                    "items": [
                        item(
                            "servers",
                            "web",
                            "500.00",
                            target="m7i.xlarge",
                            aws_on_demand="146.00",
                            aws_savings_plan="102.20",
                        ),
                        item(
                            "disks",
                            "data",
                            "30.00",
                            target="gp3",
                            aws_on_demand="12.72",  # with 600 IOPS above the free 3,000
                            notes=["speed_from_size"],
                        ),
                        item(
                            "buckets",
                            "images",
                            "20.00",
                            aws_on_demand="3.00",
                            reasons=["price_far_below_cost", "second_region"],
                        ),
                    ],
                    "items_count": 3,
                    "not_compared": [
                        {"kind": "buckets", "reason": "price_far_below_cost", "items": 1},
                        {"kind": "buckets", "reason": "second_region", "items": 1},
                    ],
                    "not_analysed": [{"currency": "USD", "category": "Support", "amount": "50.01"}],
                    "other_costs": [
                        {"currency": "USD", "code": "commitment_fees_unused", "amount": "5.00"}
                    ],
                    "counted": [{"service": "Cloud Run", "count": 3}],
                    "data": {
                        "disks_gb": "100.00",
                        "databases_gb": "0.00",
                        "buckets_gb": "100.00",
                        "total_gb": "200.00",
                        "unknown_sizes": 0,
                    },
                    "not_priced": [str(one) for one in NOT_PRICED],
                },
                "move_unavailable": None,
            },
        }

    def test_the_example_in_the_contract_has_the_fields_of_an_answer(self, api_env: Any) -> None:
        found = re.search(r"```json\n(.*?)```", DOC.read_text(), re.DOTALL)
        assert found is not None
        answer = response_body(get(completed(api_env).assessment_id))
        assert_same_fields(json.loads(found[1]), answer)

    def test_the_stored_document_and_item_name_both_sources(self, api_env: Any) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        assert {name: value for name, value in document.items() if name != "gcp"} == {
            "assessment_id": assessment.assessment_id,
            "kind": "gcp_estate",
            "customer_presentable": True,
            "pricing_source": "gcp-billing-export",
            "advice_pricing_source": "aws-price-list",
        }
        item = item_of(api_env, assessment)
        assert item["pricing_source"] == "gcp-billing-export"
        assert item["advice_pricing_source"] == "aws-price-list"

    def test_another_tenant_gets_a_404_for_the_result_and_the_reports(self, api_env: Any) -> None:
        theirs = completed(api_env, tenant="tenant-b")
        body = response_body(get(theirs.assessment_id, "tenant-b"))
        assert body["reports"] is True
        assert report(theirs.assessment_id, "tenant-b")["statusCode"] == 200
        api_env.calls.clear()
        assert get(theirs.assessment_id)["statusCode"] == 404
        for name in ("pdf", "csv"):
            assert report(theirs.assessment_id, report_format=name)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_both_reports_are_built_from_the_document_of_the_service(self, api_env: Any) -> None:
        assessment = completed(api_env)
        for name in ("pdf", "csv"):
            assert report(assessment.assessment_id, report_format=name)["statusCode"] == 200
        text, cells = reports_of(api_env, assessment)
        rows = cells.split("\n")
        for amount in ("605.01", "371.28", "146.00"):  # the bill, the saving, the server on AWS
            assert amount in text and amount in rows
        assert ident("servers", "web") in rows and "Amazon EC2, m7i.xlarge" in rows

    def test_warnings_of_the_bill_go_from_the_file_to_the_answer_and_both_reports(
        self, api_env: Any
    ) -> None:
        """The bill begins on the third day of the month, and has a credit of a new type."""
        new = paid(None, None, "Other support", "5", "Support", credits={"SECRET_NEW_TYPE": "-1"})
        notes = ["late_costs_missing", "small_costs_merged"]
        found = bill(new, first_usage="2026-11-03T08:00:00Z", notes=notes)
        assessment = completed(api_env, encode(estate([found])))
        (payer,) = shown(assessment)["billing_accounts"]
        assert payer["warnings"] == ["month_incomplete", "unknown_credit", *notes]
        pdf, csv = reports_of(api_env, assessment)
        for warning in payer["warnings"]:
            assert gcp_words.WARNING[warning] in pdf and gcp_words.WARNING[warning] in csv

    def test_a_report_that_fails_costs_only_the_download(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*_: Any, **__: Any) -> Any:
            raise ValueError("SECRET-NAME")

        monkeypatch.setattr(processing, "build_gcp_reports", broken)
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = completed(api_env)
        assert report(assessment.assessment_id)["statusCode"] == 404
        body = response_body(get(assessment.assessment_id))
        assert body["reports"] is False and body["gcp"]["move"]
        assert "report_build_failed" in log_capture.text and "SECRET" not in log_capture.text

    def test_the_history_names_the_kind(self, api_env: Any) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, created_at=item_of(api_env, assessment)["completed_at"])
        body = response_body(assessment_list.handler(api_event(), FakeContext(10_000)))
        (row,) = body["assessments"]
        assert (row["kind"], row["servers_total"], row["connected"]) == ("gcp_estate", 1, False)

    def test_the_answer_has_500_items_and_the_store_has_all(self, api_env: Any) -> None:
        disks = [volume(f"d{n:03}") for n in range(501)]
        file = estate([account()], servers=[], buckets=[], disks=disks)
        assessment = completed(api_env, encode(file))
        stored = stored_document(api_env, assessment)["gcp"]["move"]
        assert len(stored["items"]) == stored["items_count"] == 501
        move = shown(assessment)["move"]
        assert move["items"] == stored["items"][:500] and move["items_count"] == 501


class TestRule13:
    """Refuse unless everything says that it is the real source."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"pricing_source": "azure-cost-management"},
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "fixture"},
            {"pricing_source": None},
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"customer_presentable": 1},
            {"advice_pricing_source": "fixture"},
            {"source": "azure"},
            {"source": "aws"},
            {"content_type": CSV_TYPE},
        ],
    )
    def test_an_item_that_does_not_match_gives_nothing_and_s3_is_not_asked(
        self, api_env: Any, changes: dict[str, Any]
    ) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, **changes)
        api_env.calls.clear()
        assert get(assessment.assessment_id)["statusCode"] == 503
        assert report(assessment.assessment_id)["statusCode"] == 503
        assert api_env.calls.operations == []

    @pytest.mark.parametrize(
        ("changes", "status"),
        [
            ({"kind": "azure_estate"}, 503),
            ({"kind": None}, 503),
            ({"pricing_source": "azure-cost-management"}, 503),
            ({"pricing_source": "fixture"}, 503),
            ({"customer_presentable": False}, 503),
            ({"customer_presentable": 1}, 503),
            ({"advice_pricing_source": "fixture"}, 503),
            ({"advice_pricing_source": None}, 503),
            ({"gcp_pricing_source": "gcp-list-prices"}, 503),
            ({"gcp": None}, 500),
            ({"gcp": {}}, 500),
            ({"gcp": {"move": {}}}, 500),
        ],
    )
    def test_a_document_that_does_not_match_gives_nothing(
        self, api_env: Any, changes: dict[str, Any], status: int
    ) -> None:
        assessment = completed(api_env)
        store_document(api_env, assessment, stored_document(api_env, assessment) | changes)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == status
        assert "605.01" not in response["body"] and "gcp" not in response["body"]

    @pytest.mark.parametrize(
        "change",
        ["no month", "no price date", "null price date", "an estimate", "a sourced estimate"],
    )
    def test_a_result_without_the_month_or_the_date_is_refused(
        self, api_env: Any, change: str
    ) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        move = document["gcp"]["move"]
        if change == "no month":
            document["gcp"]["month"] = None
        elif change == "no price date":
            del move["prices_as_of"]
        elif change == "null price date":
            move["prices_as_of"] = None
        else:
            move["gcp_prices_as_of"] = "2026-12-28"
            if change == "a sourced estimate":
                document["gcp_pricing_source"] = "gcp-list-prices"
        store_document(api_env, assessment, document)
        assert get(assessment.assessment_id)["statusCode"] == 503

    def only_the_bill(self, env: Any, assessment: SimpleNamespace) -> None:
        found = shown(assessment)
        assert (found["move"], found["move_unavailable"]) == (None, "prices_unavailable")
        assert found["cost"][0]["total"] == "605.01"
        assert report(assessment.assessment_id)["statusCode"] == 200  # of the bill alone
        assert "advice_pricing_source" not in stored_document(env, assessment)

    @pytest.mark.parametrize("prices", ["test prices", "too old", "services", "sizes"])
    def test_without_real_and_fresh_prices_there_is_only_the_bill(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, prices: str
    ) -> None:
        def refuse(_region: str) -> Any:
            raise ServiceUnavailableError("pricing_provider_not_available")

        old = copy.copy(PRICES)
        old._generated_at = datetime(2026, 1, 1, tzinfo=UTC)
        service, sizes = {
            "test prices": (None, lambda _: JsonPricingProvider.from_path(FIXTURE)),
            "too old": (lambda _: old, None),
            "services": (refuse, None),
            "sizes": (None, refuse),
        }[prices]
        if service:
            monkeypatch.setattr(processing, "get_service_prices", service)
        if sizes:
            monkeypatch.setattr(assessment_worker, "get_pricing_provider", sizes)
        self.only_the_bill(api_env, completed(api_env))


class TestWorker:
    @pytest.mark.parametrize(
        ("content", "code"),
        [
            (encode(valid_aws()), "file:not_an_inventory"),
            (encode(valid_azure()), "file:not_an_inventory"),
            (b"SECRET-CONTENT", "file:malformed_json"),
            (encode(estate() | {"SECRET-CONTENT": 1}), "file:unknown_field"),
        ],
    )
    def test_a_file_of_another_kind_or_a_bad_one_is_invalid(
        self,
        api_env: Any,
        log_capture: Any,
        monkeypatch: pytest.MonkeyPatch,
        content: bytes,
        code: str,
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = completed(api_env, content)
        expected = {"status": "INVALID", "errors": [code]}
        assert response_body(get(assessment.assessment_id)) == expected
        assert "SECRET" not in log_capture.text and "Shop" not in log_capture.text
        assert not is_visible(api_env, assessment.key)

    @pytest.mark.parametrize("source", ["azure", None])
    def test_a_google_file_sent_as_another_kind_is_invalid(
        self, api_env: Any, source: str | None
    ) -> None:
        extra = {"source": source} if source else {}
        assessment = seed_assessment(api_env, "tenant-a", content_type=JSON_TYPE, extra=extra)
        put_object(api_env, assessment.key, encode(estate()), content_type=JSON_TYPE)
        start(assessment.assessment_id, REGION if source else {})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        body = response_body(get(assessment.assessment_id))
        assert body["status"] == "INVALID" and len(body["errors"]) == 1
        assert not is_visible(api_env, assessment.key)

    def test_the_size_limit_is_that_of_the_stored_source(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        file = encode(estate())
        for other in (aws_inventory, azure_inventory):
            monkeypatch.setattr(other, "MAX_BYTES", 1)  # not the one that counts here
        monkeypatch.setattr(gcp_inventory, "MAX_BYTES", len(file))
        assert item_of(api_env, completed(api_env, file))["status"] == "COMPLETED"
        assert item_of(api_env, completed(api_env, file + b" "))["status"] == "REJECTED"

    def test_a_scan_that_is_not_clean_is_rejected_before_the_file_is_read(
        self, api_env: Any
    ) -> None:
        assessment = uploaded(api_env, tag="THREATS_FOUND")
        api_env.calls.clear()
        assert response_body(start(assessment.assessment_id, REGION))["status"] == "REJECTED"
        assert "GetObject" not in api_env.calls.operations and queued_messages(api_env) == []

    def test_the_file_is_deleted_after_reading(self, api_env: Any) -> None:
        assessment = queued(api_env)
        assert is_visible(api_env, assessment.key)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert not is_visible(api_env, assessment.key)

    def test_a_stored_region_that_is_no_longer_offered_leaves_the_bill(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued(api_env)
        for module in (processing, pricing_source):
            monkeypatch.setattr(module, "service_price_regions", lambda: frozenset({"us-east-1"}))
        monkeypatch.setattr(processing, "get_service_prices", pricing_source.get_service_prices)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        found = shown(assessment)
        assert (found["move"], found["move_unavailable"]) == (None, "prices_unavailable")
        assert "gcp_stored_region_refused" in log_capture.text

    def test_a_message_for_another_tenant_touches_nothing(self, api_env: Any) -> None:
        mine = queued(api_env)
        assert run_worker("tenant-b", mine.assessment_id) == OK
        assert api_env.calls.operations == []
        assert item_of(api_env, mine)["status"] == "QUEUED"

    @pytest.mark.parametrize("broken", [False, True])
    def test_nothing_of_the_file_is_logged(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch, broken: bool
    ) -> None:
        def fail(*_: Any) -> Any:
            raise KeyError(ident("servers", "web"))

        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        if broken:
            monkeypatch.setattr(gcp_estate, "plan_gcp_move", fail)
        assessment = completed(api_env)
        for secret in ("SECRET", "p1/", "web", "images", "Main", "605.0", "asia-south1"):
            assert secret not in log_capture.text
        found = shown(assessment)
        assert found["cost"][0]["total"] == "605.01"
        failures = [r for r in log_capture.records if r["message"] == "gcp_move_failed"]
        assert [one["error_type"] for one in failures] == (["KeyError"] if broken else [])
        assert found["move_unavailable"] == ("calculation_failed" if broken else None)

    def test_only_the_items_are_shortened_until_it_fits(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        disks = [volume("data"), *(volume(f"d{n:03}") for n in range(40))]
        file = encode(estate(disks=disks))
        whole = stored_document(api_env, completed(api_env, file))
        items = whole["gcp"]["move"].pop("items")
        limit = len(processing._encode(whole)) + 5_000
        monkeypatch.setattr(processing, "MAX_RESULT_BYTES", limit)
        cut = stored_document(api_env, completed(api_env, file))
        assert len(processing._encode(cut)) <= limit
        left = cut["gcp"]["move"].pop("items")
        assert 0 < len(left) < len(items) and left == items[: len(left)]
        assert cut | {"assessment_id": 0} == whole | {"assessment_id": 0}


class TestDocument:
    def test_a_file_without_items_has_only_the_bill(self) -> None:
        found = built(estate([account()], **EMPTY))
        assert (found["move"], found["move_unavailable"]) == (None, "no_resources")
        assert found["cost"][0]["total"] == "1.00"

    def test_a_node_group_alone_is_an_item(self) -> None:
        nodes = [node_group(id="p1/asia-south1-a/licensed")]
        found = built(estate([account()], **(EMPTY | {"node_groups": nodes})))
        assert [one["kind"] for one in found["move"]["items"]] == ["node_groups"]

    @pytest.mark.parametrize("status", ["no_export", "no_data", "denied", "not_asked", "error"])
    def test_an_unknown_cost_is_null_and_never_zero(self, status: str) -> None:
        found = built(estate([without_cost(status, "b1")]))
        assert found["cost"] == [] and found["month"] is None
        (payer,) = found["billing_accounts"]
        assert (payer["cost_status"], payer["other_projects"]) == (status, None)
        move = found["move"]
        assert move["totals"] == [] and move["comparison"]["no_saving"] == "no_bill"
        assert move["comparison"]["saving_on_demand"] is None
        assert all(
            one["today"] is one["today_usd"] is one["currency"] is None for one in move["items"]
        )
        # The answer accepts it: without totals it cannot look like a bill.
        document = {"gcp": found, "advice_pricing_source": "aws-price-list"}
        assert results._gcp_estate(document)["move"]["items"] == move["items"]

    def test_the_parts_beside_the_total_are_shown_in_order_and_never_in_it(self) -> None:
        kinds = ("rounding", "other", "adjustment", "earlier_month", "tax")
        extra = [paid(None, None, None, str(n + 1), kind=one) for n, one in enumerate(kinds)]
        found = built(estate([bill(*extra)]))
        (cost,), (total,) = found["cost"], found["move"]["totals"]
        assert cost["total"] == total["total"] == "605.01"
        assert [(one["code"], one["amount"]) for one in cost["not_in_total"]] == [
            ("one_time_credits", "-100.00"),
            ("tax", "95.00"),
            ("earlier_month", "4.00"),
            ("adjustment", "3.00"),
            ("rounding", "1.00"),
            ("other", "2.00"),
        ]
        shown_codes = {one["code"] for one in cost["not_in_total"]}
        other = {one["code"] for one in found["move"]["other_costs"]}
        assert not shown_codes & other and shown_codes | other <= set(OtherCost)

    def test_a_bill_of_nothing_but_tax_has_a_total_of_zero(self) -> None:
        found = built(estate([account(paid(None, None, None, "9", kind="tax", project=None))]))
        assert found["cost"] == [
            {
                "currency": "USD",
                "total": "0.00",
                "by_service": [],
                "not_in_total": [{"code": "tax", "amount": "9.00"}],
            }
        ]
        assert found["move"]["totals"][0]["not_analysed"] == "0.00"

    def test_every_commitment_is_there_and_the_first_to_end_is_first(self) -> None:
        ends = {"late": "2029-01-01T08:00:00Z", "none": None, "soon": "2027-02-01T08:00:00Z"}
        commitments = [
            commitment(id=f"p1/asia-south1/{name}", name=name, ends_at=end)
            for name, end in ends.items()
        ]
        rows = [covered("web"), fee("45", FEE_3), fee("10", FLEXIBLE)]
        move = built(estate([account(*rows)], commitments=commitments))["move"]
        assert [one["ends_at"] for one in move["commitments"]] == [ends["soon"], ends["late"], None]
        assert move["spend_based_commitments"] is True
        assert move["other_costs"] == [
            {"currency": "USD", "code": "commitment_fees_not_assigned", "amount": "10.00"}
        ]

    def test_a_commitment_has_every_value_of_the_file(self) -> None:
        values = {
            "state": "not_yet_active",
            "category": "licence",
            "type": "SECRET_TYPE",
            "months": 12,
            "vcpus": 7,
            "memory_gib": 28.5,
            "gpus": 2,
            "local_ssd_gib": 375,
            "licences": 3,
            "auto_renew": True,
        }
        found = built(estate(commitments=[commitment(**values)]))["move"]["commitments"]
        expected = commitment(**values)
        del expected["name"], expected["starts_at"]
        assert found == [expected]

    def test_other_costs_of_less_than_a_cent_are_left_out(self) -> None:
        rows = [fee("0.004", FLEXIBLE), paid(None, None, None, "7")]
        move = built(estate([account(paid("servers", "web", CORE, "50"), *rows)]))["move"]
        assert move["other_costs"] == [
            {"currency": "USD", "code": "no_price_item", "amount": "7.00"}
        ]

    def test_long_lists_are_added_up_in_other(self) -> None:
        counted = [{"project": "p1", "service": f"s{n:02}", "count": 60 - n} for n in range(53)]
        found = built(estate([bill(counted=counted)]))["move"]["counted"]
        assert len(found) == 51 and found[0] == {"service": "s00", "count": 60}
        assert found[-1] == {"service": "Other", "count": 10 + 9 + 8}

    def test_costs_without_a_service_have_a_name(self) -> None:
        found = built(estate([bill(paid(None, None, None, "7"))]))
        assert {"name": "Unassigned", "amount": "7.00"} in found["cost"][0]["by_service"]
        assert "no_price_item" in [one["code"] for one in found["move"]["other_costs"]]

    @pytest.mark.parametrize("older", [0, 1])
    def test_the_date_is_that_of_the_older_prices(self, older: int) -> None:
        found = [fresh(PRICES), fresh(SIZES)]
        found[older]._generated_at -= timedelta(days=2)
        made = gcp_document(
            "a", accept(estate()), MUMBAI, lambda _: found[0], lambda _: found[1], None
        )
        day = found[older].generated_at.date().isoformat()
        assert made["gcp"]["move"]["prices_as_of"] == day

    def test_at_most_5000_items_are_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert gcp_estate.MAX_ITEMS == 5_000
        monkeypatch.setattr(gcp_estate, "MAX_ITEMS", 2)
        move = built(estate())["move"]
        assert [one["today"] for one in move["items"]] == ["500.00", "30.00"]
        assert move["items_count"] == 3
