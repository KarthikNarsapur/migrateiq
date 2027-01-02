"""Azure to AWS assessments, from the upload link to the result (docs/azure-assessment-api.md)."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from api_helpers import (
    CSV_TYPE,
    REPORTS_BUCKET,
    XLSX_TYPE,
    FakeContext,
    after_call,
    api_event,
    put_object,
    queued_messages,
    response_body,
    run_worker,
    seed_assessment,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import aws_inventory, azure_inventory
from migrateiq.core.azure_move import NOT_PRICED
from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.handlers import (
    assessment_list,
    assessment_start,
    assessment_worker,
    upload_url,
)
from migrateiq.services import azure_estate, pricing_source, processing, validation
from migrateiq.services.azure_estate import azure_document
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
from test_azure_inventory import accept, encode, without_cost
from test_azure_move import (
    EMPTY,
    FIXTURE,
    PRICES,
    SIZES,
    STORAGE,
    VM,
    account,
    costs,
    db,
    flexible,
    paid,
    subscription,
    vm,
    volume,
)
from test_azure_move import valid as valid_azure

MUMBAI = "ap-south-1"
REGION = {"target_region": MUMBAI}
OTHER = {"target_region": "us-east-1"}
MIB = 1024 * 1024


def fresh(prices: Any) -> Any:
    """The made-up prices as if they were made now, so that the tests do not grow old."""
    found = copy.copy(prices)
    found._generated_at = datetime.now(UTC)
    return found


@pytest.fixture(autouse=True)
def _prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processing, "get_service_prices", lambda _region: fresh(PRICES))
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: fresh(SIZES))


def estate(*extra: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A server with its disk and an account with copies in a second region, all in dollars."""
    rows = [
        paid("servers", "web", VM, "500"),
        paid("disks", "data", STORAGE, "30"),
        paid("storage_accounts", "images", STORAGE, "20"),
        paid(None, None, "Bandwidth", "50.005"),
        *extra,
    ]
    lines = [
        {"service": name, "region_name": "IN Central", "amount": amount, "usd": amount}
        for name, amount in ((VM, "500"), (STORAGE, "50"), ("Bandwidth", "50.005"))
    ]
    main = subscription("s1", costs(rows) | {"lines": lines}, ("databases",)) | {"name": "Main"}
    return (
        valid_azure()
        | EMPTY
        | {
            "label": "SECRET-LABEL",
            "servers": [vm()],
            "disks": [volume(attached_to=["s1/rg/web"])],
            "storage_accounts": [account(sku="Standard_GRS")],
            "subscriptions": [main],
        }
        | changes
    )


def uploaded(
    env: Any, content: bytes | None = None, *, tenant: str = "tenant-a", **put: Any
) -> SimpleNamespace:
    assessment = seed_assessment(env, tenant, content_type=JSON_TYPE, extra={"source": "azure"})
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
    found = response_body(response)["azure"]
    assert isinstance(found, dict)
    return found


def built(file: dict[str, Any], logger: Any = None) -> dict[str, Any]:
    """The `azure` part of the stored document."""
    found = azure_document(
        "a",
        accept(file),
        MUMBAI,
        lambda _: fresh(PRICES),
        lambda _: fresh(SIZES),
        lambda _: None,
        logger,
    )["azure"]
    assert isinstance(found, dict)
    return found


class TestUploadLink:
    def upload(self, **changes: Any) -> dict[str, Any]:
        body = {
            "file_name": "migrateiq-azure-inventory.json",
            "size": 20 * MIB,
            "content_type": JSON_TYPE,
            "source": "azure",
        }
        body = {name: value for name, value in (body | changes).items() if value != "LEFT OUT"}
        return upload_url.handler(api_event(body=body), FakeContext())

    @staticmethod
    def stored(env: Any) -> dict[str, Any]:
        items = env.table.scan()["Items"]
        (item,) = [item for item in items if item["sk"].startswith("ASSESSMENT#")]
        return item

    def test_exactly_20_mib_is_accepted_and_the_source_is_stored(self, api_env: Any) -> None:
        assert azure_inventory.MAX_BYTES == 20 * MIB
        assert self.upload()["statusCode"] == 200
        item = self.stored(api_env)
        assert item["source"] == "azure" and kind_of(item) == "azure_estate"

    def test_an_upload_without_a_source_stores_none(self, api_env: Any) -> None:
        assert self.upload(source="LEFT OUT", size=10 * MIB)["statusCode"] == 200
        item = self.stored(api_env)
        assert "source" not in item and kind_of(item) == "aws_account"

    @pytest.mark.parametrize(
        "changes",
        [
            {"size": 20 * MIB + 1},
            {"size": 20 * MIB, "source": "LEFT OUT"},  # an AWS file
            {"size": 10 * MIB + 1, "source": "LEFT OUT"},
            {"size": 10, "file_name": "a.csv", "content_type": CSV_TYPE},
            {"size": 10, "file_name": "a.xlsx", "content_type": XLSX_TYPE},
            {"source": "aws"},
            {"source": "Azure"},
            {"source": "azure "},
            {"source": ""},
            {"source": None},
            {"source": True},
            {"source": ["azure"]},
            {"source": {"azure": 1}},
            {"kind": "azure_estate"},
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
        ({"content_type": CSV_TYPE}, "servers"),
        ({"content_type": XLSX_TYPE}, "servers"),
        ({"content_type": JSON_TYPE}, "aws_account"),
        ({"content_type": JSON_TYPE, "connection_id": "x"}, "aws_account"),
        ({"content_type": JSON_TYPE, "source": "azure"}, "azure_estate"),
        ({"content_type": CSV_TYPE, "source": "azure"}, "servers"),
        ({"content_type": JSON_TYPE, "source": "other"}, "aws_account"),
        ({}, "servers"),
    ],
)
def test_the_kind_comes_from_the_stored_item(item: dict[str, Any], kind: str) -> None:
    assert kind_of(item) == kind


class TestStart:
    @pytest.mark.parametrize(
        ("content_type", "source", "body"),
        [
            (JSON_TYPE, "azure", SERVER_BODY),
            (JSON_TYPE, "azure", {"move": MOVE}),
            (JSON_TYPE, "azure", {}),  # no Region is stored
            (JSON_TYPE, None, REGION),
            (CSV_TYPE, None, REGION),
            (XLSX_TYPE, None, REGION),
        ],
    )
    def test_each_kind_refuses_the_bodies_of_the_others(
        self, api_env: Any, content_type: str, source: str | None, body: dict[str, Any]
    ) -> None:
        extra = {"source": source} if source else {}
        assessment = seed_assessment(api_env, "tenant-a", content_type=content_type, extra=extra)
        put_object(api_env, assessment.key, b"x", content_type=content_type)
        before = item_of(api_env, assessment)
        api_env.calls.clear()
        response = start(assessment.assessment_id, body)
        assert response["statusCode"] == 400
        assert response_body(response)["error"]["code"] == "validation_error"
        assert api_env.calls.operations == [] and queued_messages(api_env) == []
        assert item_of(api_env, assessment) == before

    @pytest.mark.parametrize("body", [REGION, SERVER_BODY])
    def test_a_connected_account_is_never_an_azure_estate(
        self, api_env: Any, body: dict[str, Any]
    ) -> None:
        reading = seed_assessment(
            api_env,
            "tenant-a",
            status="READING",
            content_type=JSON_TYPE,
            extra={"connection_id": str(uuid.uuid4())},
        )
        assert start(reading.assessment_id, body)["statusCode"] == 400
        assert "move" not in item_of(api_env, reading)

    @pytest.mark.parametrize(
        "body",
        [
            {"target_region": "ap-southeast-99"},
            {"target_region": "centralindia"},
            {"target_region": "../us-east-1"},
            {"target_region": "AP-SOUTH-1"},
            {"target_region": " ap-south-1"},
            {"target_region": ""},
            {"target_region": None},
            {"target_region": [MUMBAI]},
            {"target_region": {MUMBAI: 1}},
            REGION | {"move": MOVE},
            REGION | {"region": MUMBAI},
            REGION | {"source": "azure"},
            REGION | {"tenant": "tenant-b"},
        ],
    )
    def test_a_region_that_is_not_exactly_right_is_a_400(
        self, api_env: Any, body: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env)
        api_env.calls.clear()
        assert start(assessment.assessment_id, body)["statusCode"] == 400
        assert api_env.calls.operations == [] and queued_messages(api_env) == []
        assert "move" not in item_of(api_env, assessment)

    @pytest.mark.parametrize(
        ("bodies", "stored"),
        [([REGION, {}], REGION), ([REGION, OTHER, {}], OTHER), ([OTHER, REGION, REGION], REGION)],
    )
    def test_the_region_is_kept_and_can_change_until_the_scan_is_done(
        self, api_env: Any, bodies: list[dict[str, Any]], stored: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env, tag=None)
        for body in bodies:
            assert response_body(start(assessment.assessment_id, body)) == {"status": "PENDING"}
        put_object(api_env, assessment.key, encode(estate()), content_type=JSON_TYPE)
        assert response_body(start(assessment.assessment_id, {}))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == stored

    def test_a_queued_or_finished_assessment_keeps_its_region(self, api_env: Any) -> None:
        assessment = queued(api_env)
        assert response_body(start(assessment.assessment_id, OTHER))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == REGION
        assert len(queued_messages(api_env)) == 1
        run_worker("tenant-a", assessment.assessment_id)
        before = item_of(api_env, assessment)
        for body in (OTHER, {}):
            assert response_body(start(assessment.assessment_id, body))["status"] == "COMPLETED"
        assert item_of(api_env, assessment) == before

    @pytest.mark.parametrize("moment", ["get_item", "get_object_tagging"])
    def test_two_starts_at_once_queue_it_once_with_one_region(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, moment: str
    ) -> None:
        """The second call runs as a whole after the first has read the item or the scan tag."""
        assessment = uploaded(api_env)
        real = TenantRepository.get_item
        answers: list[Any] = []

        def second_call() -> None:
            if not answers:
                answers.append(None)
                answers[0] = start(assessment.assessment_id, OTHER)

        if moment == "get_item":

            def read(self: TenantRepository, sk: str) -> Any:
                item = real(self, sk)
                second_call()
                return item

            monkeypatch.setattr(TenantRepository, "get_item", read)
        else:
            after_call(api_env.s3, "GetObjectTagging", lambda _: second_call())
        answer = start(assessment.assessment_id, REGION)
        assert response_body(answer)["status"] == response_body(answers[0])["status"] == "QUEUED"
        assert len(queued_messages(api_env)) == 1
        assert item_of(api_env, assessment)["move"] == OTHER

    @pytest.mark.parametrize("body", [{}, REGION, SERVER_BODY])
    def test_another_tenants_file_looks_unknown_whatever_the_body(
        self, api_env: Any, body: dict[str, Any]
    ) -> None:
        theirs = uploaded(api_env, tenant="tenant-b", tag=None)
        start(theirs.assessment_id, REGION, "tenant-b")
        api_env.calls.clear()
        foreign, unknown = start(theirs.assessment_id, body), start(str(uuid.uuid4()), body)
        assert foreign["statusCode"] == unknown["statusCode"] == 404
        assert api_env.calls.operations == []
        theirs_now = TenantRepository(api_env.table, TenantContext("tenant-b")).get_item(theirs.sk)
        assert theirs_now is not None and theirs_now["move"] == REGION


class TestResult:
    def test_the_whole_way_gives_exactly_the_contract_body(self, api_env: Any) -> None:
        assessment = completed(api_env)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 200
        today = datetime.now(UTC).date().isoformat()

        def item(kind: str, name: str, cost: str, **changes: Any) -> dict[str, Any]:
            return {
                "kind": kind,
                "id": f"s1/rg/{name}",
                "region": "centralindia",
                "resources": [f"s1/rg/{name}"],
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
            "kind": "azure_estate",
            "reports": True,
            "azure": {
                "label": "SECRET-LABEL",
                "collected_at": "2026-12-22T10:00:00Z",
                "target_region": MUMBAI,
                "complete": False,
                "month": "2026-11",
                "subscriptions": [
                    {
                        "key": "s1",
                        "name": "Main",
                        "unread": ["databases"],
                        "warnings": ["cost_lists_differ"],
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
                        "currency": "USD",
                        "total": "600.01",
                        "by_service": [
                            {"name": VM, "amount": "500.00"},
                            {"name": "Bandwidth", "amount": "50.01"},
                            {"name": STORAGE, "amount": "50.00"},
                        ],
                    }
                ],
                "move": {
                    "prices_as_of": today,
                    "azure_prices_as_of": None,
                    "totals": [
                        {
                            "currency": "USD",
                            "total": "600.01",
                            "compared": "530.00",
                            "not_compared": "20.00",
                            "not_analysed": "50.01",
                            "compared_share": "0.96",  # 530 of 550 is 0.9636
                        }
                    ],
                    "comparison": {
                        "items": 2,
                        "today_usd": "530.00",
                        "low_confidence_usd": "0.00",
                        "aws_on_demand": "154.00",
                        "aws_savings_plan": "110.20",
                        "saving_on_demand": "376.00",
                        "saving_savings_plan": "419.80",
                        "no_saving": None,
                    },
                    "aws_on_demand": "157.00",
                    "aws_savings_plan": "113.20",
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
                        item("disks", "data", "30.00", target="gp3", aws_on_demand="8.00"),
                        item(
                            "storage_accounts",
                            "images",
                            "20.00",
                            region="westeurope",
                            aws_on_demand="3.00",
                            reasons=["price_far_below_cost", "second_region"],
                            notes=["today_has_requests"],
                            confidence="low",
                        ),
                    ],
                    "items_count": 3,
                    "not_compared": [
                        {"kind": "storage_accounts", "reason": "price_far_below_cost", "items": 1},
                        {"kind": "storage_accounts", "reason": "second_region", "items": 1},
                    ],
                    "not_analysed": [
                        {"currency": "USD", "category": "Bandwidth", "amount": "50.01"}
                    ],
                    "data": {
                        "disks_gb": "100.00",
                        "databases_gb": "0.00",
                        "blobs_gb": "100.00",
                        "total_gb": "200.00",
                        "unknown_sizes": 0,
                    },
                    "not_priced": [str(one) for one in NOT_PRICED],
                },
                "move_unavailable": None,
            },
        }

    def test_the_stored_document_and_item_name_both_sources(self, api_env: Any) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        assert {name: value for name, value in document.items() if name != "azure"} == {
            "assessment_id": assessment.assessment_id,
            "kind": "azure_estate",
            "customer_presentable": True,
            "pricing_source": "azure-cost-management",
            "advice_pricing_source": "aws-price-list",
        }
        item = item_of(api_env, assessment)
        assert item["pricing_source"] == "azure-cost-management"
        assert item["advice_pricing_source"] == "aws-price-list"

    def test_another_tenant_gets_a_404_for_the_result_and_the_reports(self, api_env: Any) -> None:
        theirs = completed(api_env, tenant="tenant-b")
        assert get(theirs.assessment_id, "tenant-b")["statusCode"] == 200
        api_env.calls.clear()
        assert get(theirs.assessment_id)["statusCode"] == 404
        for name in ("pdf", "csv"):
            assert report(theirs.assessment_id, report_format=name)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_another_tenant_gets_a_404_for_a_report_that_exists(self, api_env: Any) -> None:
        mine = completed(api_env)
        assert response_body(get(mine.assessment_id))["reports"] is True
        api_env.calls.clear()
        for name in ("pdf", "csv"):
            assert report(mine.assessment_id, "tenant-b", name)["statusCode"] == 404
        assert api_env.calls.operations == []
        assert report(mine.assessment_id)["statusCode"] == 200

    def test_both_reports_are_built_from_the_document_of_the_service(self, api_env: Any) -> None:
        assessment = completed(api_env)
        found = {}
        for name in ("pdf", "csv"):
            response = report(assessment.assessment_id, report_format=name)
            assert response["statusCode"] == 200
            key = item_of(api_env, assessment)[f"report_{name}_key"]
            assert key in response_body(response)["url"]
            found[name] = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read()
        text, rows = (
            " ".join(pdf_text(found["pdf"])),
            [cell for row in csv_cells(found["csv"]) for cell in row],
        )
        for amount in ("600.01", "376.00", "146.00"):  # the bill, the saving, the server on AWS
            assert amount in text and amount in rows
        assert "s1/rg/web" in text and "s1/rg/web" in rows and "Amazon EC2, m7i.xlarge" in rows

    @pytest.mark.parametrize("report_format", ["pdf", "csv"])
    def test_a_report_that_fails_costs_only_the_download(
        self,
        api_env: Any,
        log_capture: Any,
        monkeypatch: pytest.MonkeyPatch,
        report_format: str,
    ) -> None:
        def broken(*_: Any, **__: Any) -> Any:
            raise ValueError("SECRET-NAME")

        monkeypatch.setattr(processing, "build_azure_reports", broken)
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        for assessment in (uploaded(api_env), completed(api_env)):
            response = report(assessment.assessment_id, report_format=report_format)
            assert response["statusCode"] == 404
            assert response_body(response)["error"]["code"] == "not_found"
        body = response_body(get(assessment.assessment_id))
        assert body["reports"] is False and body["azure"]["move"]
        (event,) = [r for r in log_capture.records if r["message"] == "report_build_failed"]
        assert event["reason"] == "ValueError" and "SECRET" not in log_capture.text
        assert not is_visible(api_env, assessment.key)

    def test_the_history_names_the_kind(self, api_env: Any) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, created_at=item_of(api_env, assessment)["completed_at"])
        body = response_body(assessment_list.handler(api_event(), FakeContext(10_000)))
        (row,) = body["assessments"]
        assert (row["kind"], row["servers_total"], row["connected"]) == ("azure_estate", 1, False)

    def test_the_answer_has_500_items_and_the_store_has_all(self, api_env: Any) -> None:
        disks = [volume(f"d{n:03}") for n in range(501)]
        file = encode(estate(servers=[], disks=disks, subscriptions=_cost_of(disks)))
        assessment = completed(api_env, file)
        stored = stored_document(api_env, assessment)["azure"]["move"]
        assert len(stored["items"]) == stored["items_count"] == 502
        move = shown(assessment)["move"]
        assert move["items"] == stored["items"][:500] and move["items_count"] == 502
        assert {**move, "items": 0} == {**stored, "items": 0}


def _cost_of(disks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [paid("disks", one["name"], STORAGE, str(n + 1)) for n, one in enumerate(disks)]
    return [subscription("s1", costs(rows))]


class TestRule13:
    """Refuse unless everything says that it is the real source."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "aws-cost-explorer"},
            {"pricing_source": "fixture"},
            {"pricing_source": None},
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"customer_presentable": 1},
            {"advice_pricing_source": "fixture"},
            {"advice_pricing_source": "azure-cost-management"},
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

    def test_an_item_without_the_second_source_gives_nothing(self, api_env: Any) -> None:
        assessment = completed(api_env)
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
            UpdateExpression="REMOVE advice_pricing_source",
        )
        assert get(assessment.assessment_id)["statusCode"] == 503

    @pytest.mark.parametrize(
        ("changes", "status"),
        [
            ({"kind": "aws_account"}, 503),
            ({"kind": None}, 503),
            ({"pricing_source": "aws-cost-explorer"}, 503),
            ({"pricing_source": "fixture"}, 503),
            ({"customer_presentable": False}, 503),
            ({"customer_presentable": 1}, 503),
            ({"advice_pricing_source": "fixture"}, 503),
            ({"advice_pricing_source": None}, 503),
            ({"azure": None}, 500),
            ({"azure": {}}, 500),
            ({"azure": {"move": {}}}, 500),
            ({"azure": {"move": []}}, 500),
        ],
    )
    def test_a_document_that_does_not_match_gives_nothing(
        self, api_env: Any, changes: dict[str, Any], status: int
    ) -> None:
        assessment = completed(api_env)
        store_document(api_env, assessment, stored_document(api_env, assessment) | changes)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == status
        assert "600.01" not in response["body"] and "azure" not in response["body"]

    def test_the_test_prices_are_never_shown(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fixture = JsonPricingProvider.from_path(FIXTURE)
        assert fixture.region == MUMBAI
        monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: fixture)
        assessment = completed(api_env)
        self.only_the_bill(api_env, assessment)

    def test_a_plan_that_is_not_presentable_is_never_stored(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = copy.copy(PRICES)
        old._generated_at = datetime(2026, 1, 1, tzinfo=UTC)
        monkeypatch.setattr(processing, "get_service_prices", lambda _region: old)
        self.only_the_bill(api_env, completed(api_env))

    def only_the_bill(self, env: Any, assessment: SimpleNamespace) -> None:
        found = shown(assessment)
        assert (found["move"], found["move_unavailable"]) == (None, "prices_unavailable")
        assert found["cost"][0]["total"] == "600.01"
        assert report(assessment.assessment_id)["statusCode"] == 200  # of the bill alone
        assert "advice_pricing_source" not in stored_document(env, assessment)
        assert item_of(env, assessment)["advice_pricing_source"] is None

    @pytest.mark.parametrize("missing", ["services", "sizes"])
    def test_prices_that_are_refused_leave_the_bill(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, missing: str
    ) -> None:
        def refuse(_region: str) -> Any:
            raise ServiceUnavailableError("pricing_provider_not_available")

        if missing == "services":
            monkeypatch.setattr(processing, "get_service_prices", refuse)
        else:
            monkeypatch.setattr(assessment_worker, "get_pricing_provider", refuse)
        self.only_the_bill(api_env, completed(api_env))


class TestWorker:
    @pytest.mark.parametrize(
        ("content", "code"),
        [
            (encode(valid_aws()), "file:not_an_inventory"),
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

    def test_an_azure_file_without_the_source_is_invalid(self, api_env: Any) -> None:
        assessment = seed_assessment(api_env, "tenant-a", content_type=JSON_TYPE)
        put_object(api_env, assessment.key, encode(estate()), content_type=JSON_TYPE)
        start(assessment.assessment_id, {})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        # An Azure file is nested deeper than the AWS reader allows, which it checks first.
        assert response_body(get(assessment.assessment_id)) == {
            "status": "INVALID",
            "errors": ["file:too_complex"],
        }
        assert not is_visible(api_env, assessment.key)

    def test_the_size_limit_is_that_of_the_stored_source(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        file = encode(estate())
        monkeypatch.setattr(aws_inventory, "MAX_BYTES", 1)  # not the one that counts here
        monkeypatch.setattr(azure_inventory, "MAX_BYTES", len(file))
        assert item_of(api_env, completed(api_env, file))["status"] == "COMPLETED"
        too_large = completed(api_env, file + b" ")
        assert item_of(api_env, too_large)["status"] == "REJECTED"
        assert api_env.calls.operations == ["GetObjectTagging", "GetObject"]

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
        assert found["target_region"] == MUMBAI and found["cost"][0]["total"] == "600.01"
        assert "azure_stored_region_refused" in log_capture.text

    def test_a_stored_region_no_longer_offered_is_a_400_when_sent_again(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = uploaded(api_env, tag=None)
        start(assessment.assessment_id, REGION)
        monkeypatch.setattr(validation, "service_price_regions", lambda: frozenset({"us-east-1"}))
        assert start(assessment.assessment_id, REGION)["statusCode"] == 400
        assert start(assessment.assessment_id, OTHER)["statusCode"] == 202
        assert item_of(api_env, assessment)["move"] == OTHER

    @pytest.mark.parametrize("stored", ["x", {}, {"target_region": 7}, None])
    def test_without_a_readable_region_it_fails_before_the_file_is_read(
        self, api_env: Any, stored: Any
    ) -> None:
        assessment = queued(api_env)
        update(api_env, assessment, move=stored)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "FAILED"
        assert api_env.calls.operations == []

    def test_a_duplicate_delivery_changes_nothing(self, api_env: Any) -> None:
        assessment = completed(api_env)
        before, document = item_of(api_env, assessment), stored_document(api_env, assessment)
        api_env.calls.clear()
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert api_env.calls.operations == ["DeleteObject"]
        assert item_of(api_env, assessment) == before
        assert stored_document(api_env, assessment) == document

    def test_two_attempts_at_once_store_one_result(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Normally the second would not begin (test_worker_attempts.py).
        monkeypatch.setattr(processing, "ATTEMPT_SECONDS", 0)
        assessment = queued(api_env)
        nested: list[Any] = []

        def other_delivery(_: Any) -> None:
            if not nested:
                nested.append(None)
                nested[0] = run_worker("tenant-a", assessment.assessment_id)
                nested.append(item_of(api_env, assessment))

        after_call(api_env.s3, "PutObject", other_delivery)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert nested[0] == OK and item_of(api_env, assessment) == nested[1]
        assert nested[1]["status"] == "COMPLETED"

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
            raise KeyError("s1/rg/web")

        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        monkeypatch.setattr(assessment_start, "logger", log_capture.logger)
        if broken:
            monkeypatch.setattr(azure_estate, "plan_azure_move", fail)
        assessment = completed(api_env)
        for secret in ("SECRET", "s1/", "web", "images", "Main", "600.0", "centralindia"):
            assert secret not in log_capture.text
        found = shown(assessment)
        assert found["cost"][0]["total"] == "600.01"
        failures = [r for r in log_capture.records if r["message"] == "azure_move_failed"]
        if broken:
            assert (found["move"], found["move_unavailable"]) == (None, "calculation_failed")
            assert [one["error_type"] for one in failures] == ["KeyError"]
        else:
            assert found["move"] and failures == []

    @pytest.mark.parametrize("room", [0, 1, 400, 401])
    def test_only_the_items_are_shortened_until_it_fits(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, room: int
    ) -> None:
        disks = [volume(f"d{n:03}") for n in range(40)]
        file = encode(estate(servers=[], disks=disks, subscriptions=_cost_of(disks)))
        whole = stored_document(api_env, completed(api_env, file))
        items = whole["azure"]["move"].pop("items")
        limit = len(processing._encode(whole)) + 5_000 + room
        monkeypatch.setattr(processing, "MAX_RESULT_BYTES", limit)
        cut = stored_document(api_env, completed(api_env, file))
        size = len(processing._encode(cut))
        left = cut["azure"]["move"].pop("items")
        assert 0 < len(left) < len(items) and left == items[: len(left)]
        # No item was dropped that had room.
        assert size <= limit < size + len(processing._encode(items[len(left)])) + 1
        assert cut | {"assessment_id": 0} == whole | {"assessment_id": 0}

    def test_a_result_that_does_not_fit_without_items_is_invalid(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(processing, "MAX_RESULT_BYTES", 500)
        body = response_body(get(completed(api_env).assessment_id))
        assert body == {"status": "INVALID", "errors": ["file:result_too_large"]}
        assert "PutObject" not in api_env.calls.operations


class TestDocument:
    def test_without_resources_there_is_only_the_bill(self) -> None:
        found = built(
            estate(
                **EMPTY,
                subscriptions=[subscription("s1", costs([paid(None, None, "Bandwidth", "5")]))],
            )
        )
        assert (found["move"], found["move_unavailable"]) == (None, "no_resources")
        assert found["cost"][0]["total"] == "0.00" and found["month"] == "2026-11"

    def test_an_unknown_cost_is_null_and_never_zero(self) -> None:
        found = built(estate(subscriptions=[subscription("s1", without_cost("denied"), ("cost",))]))
        assert found["cost"] == [] and found["month"] is None and found["complete"] is False
        assert found["subscriptions"][0]["cost_status"] == "denied"
        move = found["move"]
        assert move["totals"] == [] and move["comparison"]["no_saving"] == "nothing_compared"
        assert move["comparison"]["saving_on_demand"] is None
        assert all(
            one["today"] is one["today_usd"] is one["currency"] is None for one in move["items"]
        )

    def test_items_are_sorted_by_dollars_then_cost_and_those_without_come_last(self) -> None:
        rows = [
            paid("disks", "a", STORAGE, "5"),
            paid("disks", "b", STORAGE, "70", "7"),
            paid("disks", "d", STORAGE, "5"),
            paid("disks", "c", STORAGE, "-1"),
        ]
        euros = [paid("disks", name, STORAGE, cost) for name, cost in (("e", "8"), ("f", "9"))]
        euros = [one | {"id": one["id"].replace("s1/", "s2/"), "usd": None} for one in euros]
        disks = [volume(name) for name in "zdcba"]
        disks += [volume(name, id=f"s2/rg/{name}") for name in "ef"]
        subscriptions = [
            subscription("s1", costs(rows, "INR")),
            subscription("s2", costs(euros, "EUR")),
        ]
        move = built(
            estate(servers=[], storage_accounts=[], disks=disks, subscriptions=subscriptions)
        )["move"]
        assert "".join(one["id"][-1] for one in move["items"]) == "badcfez"

    def test_databases_can_share_an_id(self) -> None:
        databases = [flexible("sql"), *(db(f"d{n:02}") for n in range(25))]
        move = built(estate(databases=databases))["move"]
        found = [one for one in move["items"] if one["kind"] == "databases"]
        assert [one["id"] for one in found] == ["s1/rg/sql"] * 2
        assert sorted((len(one["resources"]), one["resources_count"]) for one in found) == [
            (1, 1),
            (20, 25),
        ]
        assert {one["confidence"] for one in found} == {"low", "normal"}

    def test_long_lists_are_added_up_in_other(self) -> None:
        rows = [paid(None, None, f"c{n:02}", f"{100 - n}.01") for n in range(53)]
        lines = [
            {"service": f"s{n:02}", "region_name": "x", "amount": f"{100 - n}.004", "usd": None}
            for n in range(53)
        ]
        cost = costs([one | {"usd": None} for one in rows], "INR") | {"lines": lines}
        found = built(estate(subscriptions=[subscription("s1", cost)]))
        services, others = found["cost"][0]["by_service"], found["move"]["not_analysed"]
        assert len(services) == len(others) == 51
        assert services[-1] == {"name": "Other", "amount": "147.01"}  # rounded once
        assert others[-1] == {"currency": "INR", "category": "Other", "amount": "147.03"}

    def test_a_refund_never_makes_the_share_higher(self) -> None:
        names = {"data": "60", "new": "40", "refund": "-40"}
        rows = [paid("disks", name, STORAGE, cost, "9") for name, cost in names.items()]
        disks = [volume(name, created_at=f"2026-{'10' if name == 'data' else '12'}-01T00:00:00Z")
                 for name in names]  # fmt: skip
        only = {"servers": [], "storage_accounts": [], "disks": disks}
        total = built(estate(**only, subscriptions=[subscription("s1", costs(rows, "INR"))]))
        assert total["move"]["totals"][0]["compared_share"] == "0.60"

    def test_at_most_5000_items_are_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert azure_estate.MAX_ITEMS == 5_000
        monkeypatch.setattr(azure_estate, "MAX_ITEMS", 2)
        move = built(estate())["move"]
        assert [one["today"] for one in move["items"]] == ["500.00", "30.00"]
        assert move["items_count"] == 3

    @pytest.mark.parametrize("older", [0, 1])
    def test_the_date_is_that_of_the_older_prices(self, older: int) -> None:
        found = [fresh(PRICES), fresh(SIZES)]
        found[older]._generated_at -= timedelta(days=2)
        move = azure_estate._move(
            accept(estate()), MUMBAI, lambda _: found[0], lambda _: found[1], lambda _: None
        )
        assert move["prices_as_of"] == found[older].generated_at.date().isoformat()

    @pytest.mark.parametrize(
        ("compared", "share"),
        [("89.99", "0.89"), ("90", "0.90"), ("99996", "0.99"), ("100", "1.00"), ("0", None)],
    )
    def test_the_share_is_never_rounded_up(self, compared: str, share: str | None) -> None:
        whole = 100_000 if Decimal(compared) > 100 else 100
        left = format(whole - Decimal(compared), "f")
        rows = [paid("disks", "data", STORAGE, compared, "9"), paid("disks", "new", STORAGE, left)]
        disks = [volume(), volume("new", created_at="2026-12-01T00:00:00Z")]
        file = estate(
            servers=[],
            storage_accounts=[],
            disks=disks if share else disks[:1],
            subscriptions=[subscription("s1", costs(rows if share else rows[:1], "INR"))],
        )
        assert built(file)["move"]["totals"][0]["compared_share"] == share
