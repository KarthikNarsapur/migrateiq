"""AWS account assessments, from the upload link to the result (docs/aws-assessment-api.md)."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    CSV_TYPE,
    REPORTS_BUCKET,
    UPLOAD_BUCKET,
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
from aws_cost_helpers import price_file
from core_helpers import csv_row, to_csv
from migrateiq.common import deadline
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.common.tenancy import VIOLATION_EVENT, TenantRepository
from migrateiq.core import aws_inventory
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.report import source_note
from migrateiq.handlers import (
    assessment_get,
    assessment_list,
    assessment_start,
    assessment_worker,
    report_url,
    upload_url,
)
from migrateiq.services import processing
from migrateiq.services.aws_account import aws_account_document
from pricing_stub import make_presentable
from report_helpers import csv_cells, pdf_text
from test_aws_inventory import encode, line, server, valid, without_cost

JSON_TYPE = "application/json"
OK = {"batchItemFailures": []}
SERVER_BODY = {"current_monthly_cost": "1000.00", "region": "ap-south-1"}
MOVE = {"target_region": "ap-southeast-1", "account": "same", "both_sides_days": 30}
OTHER_MOVE = {"target_region": "us-east-1", "account": "other", "both_sides_days": 0}


@pytest.fixture(autouse=True)
def _prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The price list of server assessments is not available: this kind must never ask for it. Its
    own prices are made up."""

    def refuse(_region: str) -> Any:
        raise AssertionError("an AWS account assessment asked for prices")

    monkeypatch.setattr(assessment_start, "get_pricing_provider", refuse)
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", refuse)
    monkeypatch.setattr(processing, "get_service_prices", price_file)


def item_of(env: Any, assessment: SimpleNamespace, tenant: str = "tenant-a") -> dict[str, Any]:
    item = TenantRepository(env.table, TenantContext(tenant)).get_item(assessment.sk)
    assert item is not None
    return item


def update(env: Any, assessment: SimpleNamespace, **attributes: Any) -> None:
    """Change an item behind the repository's back, as only a bug or tampering could."""
    for name, value in attributes.items():
        env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": assessment.sk},
            UpdateExpression="SET #n = :v",
            ExpressionAttributeNames={"#n": name},
            ExpressionAttributeValues={":v": value},
        )


def start(assessment_id: str, body: Any, tenant: str = "tenant-a") -> dict[str, Any]:
    event = api_event(tenant=tenant, path={"assessment_id": assessment_id}, body=body)
    return assessment_start.handler(event, FakeContext())


def get(assessment_id: str, tenant: str = "tenant-a") -> dict[str, Any]:
    return assessment_get.handler(
        api_event(tenant=tenant, path={"assessment_id": assessment_id}), FakeContext()
    )


def report(
    assessment_id: str, tenant: str = "tenant-a", report_format: str = "pdf"
) -> dict[str, Any]:
    path = {"assessment_id": assessment_id, "report_format": report_format}
    return report_url.handler(api_event(tenant=tenant, path=path), FakeContext())


def uploaded(
    env: Any, content: bytes | None = None, *, tenant: str = "tenant-a", **put: Any
) -> SimpleNamespace:
    assessment = seed_assessment(env, tenant, content_type=JSON_TYPE)
    put = {"content_type": JSON_TYPE, **put}
    data = encode(valid()) if content is None else content
    assessment.version = put_object(env, assessment.key, data, **put)
    return assessment


def queued(env: Any, content: bytes | None = None, **kwargs: Any) -> SimpleNamespace:
    assessment = uploaded(env, content, **kwargs)
    tenant = kwargs.get("tenant", "tenant-a")
    assert response_body(start(assessment.assessment_id, {}, tenant))["status"] == "QUEUED"
    env.calls.clear()
    return assessment


def completed(env: Any, content: bytes | None = None, **kwargs: Any) -> SimpleNamespace:
    assessment = queued(env, content, **kwargs)
    assert run_worker(kwargs.get("tenant", "tenant-a"), assessment.assessment_id) == OK
    return assessment


def completed_servers(env: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A server list assessment, for the checks that the two kinds never mix."""
    provider = make_presentable(monkeypatch, "aws-price-list")
    monkeypatch.setattr(assessment_start, "get_pricing_provider", lambda _region: provider)
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: provider)
    assessment = seed_assessment(env, "tenant-a")
    put_object(env, assessment.key, to_csv([csv_row("srv-1")]))
    assert start(assessment.assessment_id, SERVER_BODY)["statusCode"] == 202
    assert run_worker("tenant-a", assessment.assessment_id) == OK
    return assessment


def stored_document(env: Any, assessment: SimpleNamespace) -> dict[str, Any]:
    key = item_of(env, assessment)["result_key"]
    document = json.loads(env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read())
    assert isinstance(document, dict)
    return document


def store_document(env: Any, assessment: SimpleNamespace, document: dict[str, Any]) -> None:
    key = item_of(env, assessment)["result_key"]
    env.s3.put_object(Bucket=REPORTS_BUCKET, Key=key, Body=json.dumps(document).encode())


def is_visible(env: Any, key: str) -> bool:
    return bool(env.s3.list_objects_v2(Bucket=UPLOAD_BUCKET, Prefix=key).get("Contents"))


class TestUploadLink:
    def upload(self, **changes: Any) -> dict[str, Any]:
        body = {"file_name": "migrateiq-aws-inventory.json", "size": 10 * 1024 * 1024}
        return upload_url.handler(
            api_event(body={**body, "content_type": JSON_TYPE, **changes}), FakeContext()
        )

    def test_a_json_file_up_to_10_mib_gets_a_form_for_that_type_only(self, api_env: Any) -> None:
        response = self.upload()
        assert response["statusCode"] == 200
        assert response_body(response)["upload"]["fields"]["Content-Type"] == JSON_TYPE

    @pytest.mark.parametrize(
        "changes",
        [
            {"size": 10 * 1024 * 1024 + 1},
            {"file_name": "inventory.csv"},
            {"file_name": ".json"},
            {"file_name": "inventory.json", "content_type": CSV_TYPE, "size": 10},
            {"file_name": "inventory.json", "content_type": XLSX_TYPE},
            {"content_type": "application/json; charset=utf-8"},
            {"kind": "aws_account"},
        ],
    )
    def test_anything_else_is_a_400(self, api_env: Any, changes: dict[str, Any]) -> None:
        assert self.upload(**changes)["statusCode"] == 400
        assert api_env.table.scan()["Count"] == 0


class TestStart:
    def test_an_empty_object_queues_it_without_a_price_list(self, api_env: Any) -> None:
        assessment = uploaded(api_env)
        response = start(assessment.assessment_id, {})
        assert response["statusCode"] == 202
        assert response_body(response)["status"] == "QUEUED"
        item = item_of(api_env, assessment)
        assert "current_monthly_cost" not in item and "pricing_region" not in item
        assert len(queued_messages(api_env)) == 1

    @pytest.mark.parametrize(
        ("content_type", "body"),
        [
            (JSON_TYPE, SERVER_BODY),
            (JSON_TYPE, {"kind": "aws_account"}),
            (JSON_TYPE, {"region": "ap-south-1"}),
            (JSON_TYPE, []),
            (JSON_TYPE, None),
            (CSV_TYPE, {}),
            (XLSX_TYPE, {}),
            (CSV_TYPE, {"kind": "aws_account"}),
            (CSV_TYPE, {"move": MOVE}),
            (XLSX_TYPE, {"move": MOVE}),
            (CSV_TYPE, SERVER_BODY | {"move": MOVE}),
            (JSON_TYPE, SERVER_BODY | {"move": MOVE}),
        ],
    )
    def test_the_wrong_body_for_the_stored_type_is_a_400_before_anything_happens(
        self, api_env: Any, content_type: str, body: Any
    ) -> None:
        assessment = seed_assessment(api_env, "tenant-a", content_type=content_type)
        put_object(api_env, assessment.key, b"x", content_type=content_type)
        api_env.calls.clear()
        response = start(assessment.assessment_id, body)
        assert response["statusCode"] == 400
        assert response_body(response)["error"]["code"] == "validation_error"
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []
        assert item_of(api_env, assessment)["status"] == "UPLOAD_PENDING"

    @pytest.mark.parametrize(
        "changes",
        [
            {"account": "same", "source_regions": None},
            {"account": "other", "source_regions": ["ap-southeast-1"]},
            {
                "both_sides_days": 0,
                "source_regions": sorted(REGION_NAMES.keys() - {"ap-southeast-1"}),
            },
            {"both_sides_days": 365},
        ],
    )
    def test_the_choices_of_a_move_are_stored_and_a_later_call_does_not_change_them(
        self, api_env: Any, changes: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env)
        move = {name: value for name, value in (MOVE | changes).items() if value is not None}
        assert response_body(start(assessment.assessment_id, {"move": move}))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == move
        for later in ({}, {"move": MOVE | {"target_region": "us-east-1"}}):
            assert start(assessment.assessment_id, later)["statusCode"] == 202
        assert item_of(api_env, assessment)["move"] == move

    @pytest.mark.parametrize(
        ("bodies", "stored"),
        [
            ([{"move": MOVE}, {}], MOVE),
            ([{}, {"move": MOVE}], MOVE),
            ([{"move": MOVE}, {"move": OTHER_MOVE}, {}], OTHER_MOVE),
            ([{"move": OTHER_MOVE}, {"move": MOVE}, {"move": MOVE}, {}], MOVE),
        ],
    )
    def test_choices_made_before_the_scan_is_done_are_kept(
        self, api_env: Any, bodies: list[dict[str, Any]], stored: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env, tag=None)
        for body in bodies:
            assert response_body(start(assessment.assessment_id, body)) == {"status": "PENDING"}
        put_object(api_env, assessment.key, encode(valid()), content_type=JSON_TYPE)
        assert response_body(start(assessment.assessment_id, {}))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == stored

    @pytest.mark.parametrize(("body", "stored"), [({}, MOVE), ({"move": OTHER_MOVE}, OTHER_MOVE)])
    def test_choices_are_kept_when_the_worker_sends_it_back(
        self, api_env: Any, body: dict[str, Any], stored: dict[str, Any]
    ) -> None:
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        update(api_env, assessment, status="UPLOAD_PENDING")
        assert response_body(start(assessment.assessment_id, body))["status"] == "QUEUED"
        assert item_of(api_env, assessment)["move"] == stored

    @pytest.mark.parametrize("scanned", [True, False])
    @pytest.mark.parametrize("moment", ["get_item", "get_object_tagging"])
    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ({}, {"move": MOVE}),
            ({"move": MOVE}, {}),
            ({"move": MOVE | {"source_regions": ["ap-south-1"]}}, {"move": OTHER_MOVE}),
        ],
    )
    def test_two_starts_at_once_never_mix_choices(
        self,
        api_env: Any,
        monkeypatch: pytest.MonkeyPatch,
        first: dict[str, Any],
        second: dict[str, Any],
        moment: str,
        scanned: bool,
    ) -> None:
        """The second call runs as a whole after the first has read the item or the scan tag."""
        assessment = uploaded(api_env, **({} if scanned else {"tag": None}))
        real = TenantRepository.get_item
        answers: list[Any] = []

        def second_call() -> None:
            if not answers:
                answers.append(None)
                answers[0] = start(assessment.assessment_id, second)

        if moment == "get_item":

            def read(self: TenantRepository, sk: str) -> Any:
                item = real(self, sk)
                second_call()
                return item

            monkeypatch.setattr(TenantRepository, "get_item", read)
        else:
            after_call(api_env.s3, "GetObjectTagging", lambda _: second_call())
        answer = start(assessment.assessment_id, first)
        assert answer["statusCode"] == answers[0]["statusCode"] == 202
        status = "QUEUED" if scanned else "PENDING"
        assert response_body(answer)["status"] == response_body(answers[0])["status"] == status
        assert len(queued_messages(api_env)) == int(scanned)
        # The second is ahead of a first that has only read. So its choices win, and when it has
        # none and queues the assessment, the first one is too late.
        too_late = scanned and moment == "get_item"
        expected = second.get("move") or (None if too_late else first.get("move"))
        assert item_of(api_env, assessment).get("move") == expected

    def test_a_delete_just_before_the_move_is_written_is_a_404(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = uploaded(api_env)
        real = TenantRepository.replace_attribute_if

        def deleted_first(self: TenantRepository, sk: str, **values: Any) -> bool:
            self.delete_item(sk)
            return real(self, sk, **values)

        monkeypatch.setattr(TenantRepository, "replace_attribute_if", deleted_first)
        assert start(assessment.assessment_id, {"move": MOVE})["statusCode"] == 404
        assert api_env.table.scan()["Count"] == 0
        assert queued_messages(api_env) == []

    def test_a_start_after_processing_changes_nothing(self, api_env: Any) -> None:
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        before = item_of(api_env, assessment)
        for later in ({}, {"move": OTHER_MOVE}):
            assert response_body(start(assessment.assessment_id, later))["status"] == "COMPLETED"
        assert item_of(api_env, assessment) == before

    def test_choices_stay_in_the_callers_tenant(self, api_env: Any) -> None:
        theirs = uploaded(api_env, tenant="tenant-b", tag=None)
        start(theirs.assessment_id, {"move": MOVE}, "tenant-b")
        assert start(theirs.assessment_id, {"move": OTHER_MOVE})["statusCode"] == 404
        assert item_of(api_env, theirs, "tenant-b")["move"] == MOVE
        assert api_env.table.scan()["Count"] == 1

    @pytest.mark.parametrize(
        "move",
        [
            None,
            [],
            "ap-southeast-1",
            {},
            {"target_region": "ap-southeast-1"},
            MOVE | {"tenant": "tenant-b"},
            MOVE | {"target_region": "ap-southeast-99"},
            MOVE | {"target_region": "../us-east-1"},
            MOVE | {"target_region": "AP-SOUTHEAST-1"},
            MOVE | {"target_region": ["ap-southeast-1"]},
            MOVE | {"target_region": None},
            MOVE | {"account": "Same"},
            MOVE | {"account": True},
            MOVE | {"account": ["same"]},
            MOVE | {"both_sides_days": -1},
            MOVE | {"both_sides_days": 366},
            MOVE | {"both_sides_days": 30.0},
            MOVE | {"both_sides_days": "30"},
            MOVE | {"both_sides_days": True},
            MOVE | {"source_regions": None},
            MOVE | {"source_regions": []},
            MOVE | {"source_regions": "ap-south-1"},
            MOVE | {"source_regions": {"ap-south-1": 1}},
            MOVE | {"source_regions": ["ap-south-1", "ap-south-1"]},
            MOVE | {"source_regions": ["ap-south-1", "nowhere-1"]},
            MOVE | {"source_regions": ["ap-south-1", ["us-east-1"]]},
            MOVE | {"source_regions": ["ap-south-1", 7]},
            MOVE | {"source_regions": ["ap-south-1"] * 36},
            MOVE | {"source_regions": ["ap-south-1", "ap-southeast-1"]},  # the target, same account
        ],
    )
    def test_a_move_that_is_not_exactly_right_is_a_400(self, api_env: Any, move: Any) -> None:
        assessment = uploaded(api_env)
        api_env.calls.clear()
        response = start(assessment.assessment_id, {"move": move})
        assert response["statusCode"] == 400
        assert response_body(response)["error"]["code"] == "validation_error"
        assert "ap-southeast" not in response["body"] and "nowhere" not in response["body"]
        assert api_env.calls.operations == [] and queued_messages(api_env) == []
        assert "move" not in item_of(api_env, assessment)

    @pytest.mark.parametrize("body", [{}, SERVER_BODY, {"move": MOVE}])
    def test_another_tenants_file_looks_unknown_whatever_the_body(
        self, api_env: Any, body: dict[str, str]
    ) -> None:
        theirs = uploaded(api_env, tenant="tenant-b")
        api_env.calls.clear()
        foreign, unknown = start(theirs.assessment_id, body), start(str(uuid.uuid4()), body)
        assert foreign["statusCode"] == unknown["statusCode"] == 404
        assert response_body(foreign)["error"]["code"] == "not_found"
        assert api_env.calls.operations == []
        assert queued_messages(api_env) == []

    def test_an_unclean_file_is_rejected(self, api_env: Any) -> None:
        assessment = uploaded(api_env, tag="THREATS_FOUND")
        assert response_body(start(assessment.assessment_id, {}))["status"] == "REJECTED"
        assert queued_messages(api_env) == []


class TestResult:
    def test_the_whole_way_gives_exactly_the_contract_body(self, api_env: Any) -> None:
        assessment = completed(api_env)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 200
        body = response_body(response)
        savings = body["aws"].pop("savings")
        assert savings["today"] == "36.00" and savings["basis"] == "bill"
        assert body == {
            "status": "COMPLETED",
            "assessment_id": assessment.assessment_id,
            "kind": "aws_account",
            "reports": True,
            "aws": {
                "label": "Shop production",
                "collected_at": "2026-12-22T10:00:00Z",
                "complete": False,
                "unread": [{"region": "us-east-1", "parts": ["memory", "databases"]}],
                "counts": {
                    "servers": 1,
                    "disks": 1,
                    "databases": 1,
                    "buckets": 1,
                    "commitments": 1,
                    "load_balancers": 1,
                    "nat_gateways": 1,
                    "addresses": 1,
                    "snapshots": 9,
                    "file_systems": 1,
                },
                "cost": {
                    "status": "available",
                    "month": "2026-11",
                    "currency": "USD",
                    "total": "39.40",
                    "net_total": "36.00",
                    "credits": "-14.20",
                    "by_service": [
                        {"name": "Compute", "amount": "30.10"},
                        {"name": "Storage", "amount": "9.30"},
                    ],
                    "by_region": [
                        {"name": "ap-south-1", "amount": "39.40"},
                        {"name": "global", "amount": "0.00"},
                    ],
                },
                "servers": [
                    {
                        "id": "i-0aaaaaaaaaaaaaaa1",
                        "name": "shop-web",
                        "region": "ap-south-1",
                        "type": "t2.medium",
                        "state": "running",
                        "platform": "Linux/UNIX",
                        "cpu_average": 4.5,
                        "cpu_p95": 20.0,
                    }
                ],
                "servers_shown": 1,
                "savings_unavailable": None,
                "move": None,
                "move_unavailable": None,
            },
        }

    def test_a_move_is_compared_with_the_stored_choices(self, api_env: Any) -> None:
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE | {"source_regions": ["ap-south-1"]}})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        account = response_body(get(assessment.assessment_id))["aws"]
        assert account["move_unavailable"] is None and account["savings"]
        assert account["move"]["target_region"] == "ap-southeast-1"
        assert account["move"]["source_regions"] == ["ap-south-1"]
        assert account["move"]["both_sides"]["days"] == 30

    def test_a_move_of_another_tenant_is_a_404(self, api_env: Any) -> None:
        theirs = uploaded(api_env, tenant="tenant-b")
        start(theirs.assessment_id, {"move": MOVE}, "tenant-b")
        assert run_worker("tenant-b", theirs.assessment_id) == OK
        assert response_body(get(theirs.assessment_id, "tenant-b"))["aws"]["move"]
        api_env.calls.clear()
        assert get(theirs.assessment_id)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_old_prices_leave_the_inventory_and_the_bill(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(_region: str) -> Any:
            raise ServiceUnavailableError("pricing_provider_not_available")

        monkeypatch.setattr(processing, "get_service_prices", refuse)
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        account = response_body(get(assessment.assessment_id))["aws"]
        assert account["cost"]["total"] == "39.40" and account["servers_shown"] == 1
        assert (account["savings"], account["move"]) == (None, None)
        assert account["savings_unavailable"] == account["move_unavailable"] == "prices_unavailable"

    def test_a_result_from_before_savings_is_still_shown(self, api_env: Any) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        del document["advice_pricing_source"]
        for name in ("savings", "savings_unavailable", "move", "move_unavailable"):
            del document["aws"][name]
        store_document(api_env, assessment, document)
        account = response_body(get(assessment.assessment_id))["aws"]
        assert account["cost"]["total"] == "39.40"
        assert (account["savings"], account["savings_unavailable"]) == (None, "older_result")
        assert (account["move"], account["move_unavailable"]) == (None, None)

    def test_a_move_from_before_the_code_for_no_estimate_is_still_shown(self, api_env: Any) -> None:
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        document = stored_document(api_env, assessment)
        del document["aws"]["move"]["estimate_unavailable"]
        store_document(api_env, assessment, document)
        move = response_body(get(assessment.assessment_id))["aws"]["move"]
        assert move == document["aws"]["move"] | {"estimate_unavailable": None}

    @pytest.mark.parametrize("source", ["fixture", "aws-cost-explorer", None])
    def test_savings_from_another_price_source_are_never_shown(
        self, api_env: Any, source: str | None
    ) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        store_document(api_env, assessment, document | {"advice_pricing_source": source})
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 503
        assert "39.40" not in response["body"]

    def test_an_unknown_cost_is_null_and_never_zero(self, api_env: Any) -> None:
        assessment = completed(api_env, encode(valid() | {"cost": without_cost("denied")}))
        assert response_body(get(assessment.assessment_id))["aws"]["cost"] == {
            "status": "denied",
            "month": None,
            "currency": None,
            "total": None,
            "net_total": None,
            "credits": None,
            "by_service": [],
            "by_region": [],
        }

    def test_long_lists_are_cut_and_sorted_and_the_totals_still_cover_everything(self) -> None:
        document = valid()
        document["cost"]["lines"] = [
            line(service=f"s{n:02}", amortized=f"{100 - n}.004", net_amortized=None)
            for n in range(53)
        ]
        document["cost"]["servers_by_payment"] = []
        document["servers"] = [
            server(id=f"i-{n:017x}", name=None if n == 0 else f"n{600 - n:03}", cpu=None)
            for n in range(501)
        ]
        inventory = aws_inventory.parse_aws_inventory(encode(document))
        assert isinstance(inventory, aws_inventory.AwsInventory)
        account = aws_account_document("a", inventory)["aws"]
        rows = account["cost"]["by_service"]
        assert len(rows) == 51 and rows[0] == {"name": "s00", "amount": "100.00"}
        # 50.004 + 49.004 + 48.004 = 147.012: added up first, then rounded once.
        assert rows[-1] == {"name": "Other", "amount": "147.01"}
        assert account["cost"]["total"] == "3922.21"
        assert account["cost"]["net_total"] is None
        assert account["counts"]["servers"] == 501
        assert len(account["servers"]) == account["servers_shown"] == 500
        names = [s["name"] for s in account["servers"]]
        assert None not in names and names == sorted(names)
        assert account["servers"][0]["cpu_average"] is None

    def test_an_amount_that_rounds_to_zero_has_no_minus_sign(self) -> None:
        document = valid()
        document["cost"]["adjustments"] = [{"type": "Credit", "amount": "-0.001"}]
        inventory = aws_inventory.parse_aws_inventory(encode(document))
        assert isinstance(inventory, aws_inventory.AwsInventory)
        assert aws_account_document("a", inventory)["aws"]["cost"]["credits"] == "0.00"

    def test_another_tenant_gets_a_404_for_the_result_and_the_report(self, api_env: Any) -> None:
        theirs = completed(api_env, tenant="tenant-b")
        api_env.calls.clear()
        assert get(theirs.assessment_id)["statusCode"] == 404
        assert report(theirs.assessment_id)["statusCode"] == 404
        assert api_env.calls.operations == []

    def test_the_history_names_the_kind(self, api_env: Any) -> None:
        old = seed_assessment(api_env, "tenant-a")
        assessment = completed(api_env)
        for made in (old, assessment):
            update(api_env, made, created_at=item_of(api_env, assessment)["completed_at"])
        rows = response_body(assessment_list.handler(api_event(), FakeContext(10_000)))
        found = {r["assessment_id"]: (r["kind"], r["servers_total"]) for r in rows["assessments"]}
        assert found == {
            old.assessment_id: ("servers", None),
            assessment.assessment_id: ("aws_account", 1),
        }


class TestReports:
    """docs/aws-assessment-api.md, "Reports"."""

    REPORT_KEYS = ("report_pdf_key", "report_csv_key")

    def without_reports(self, env: Any, assessment: SimpleNamespace) -> None:
        """Completed with its result, and nothing to download."""
        body = response_body(get(assessment.assessment_id))
        assert body["reports"] is False and body["aws"]["cost"]["total"] == "39.40"
        env.calls.clear()
        response = report(assessment.assessment_id, report_format="csv")
        assert response["statusCode"] == 404
        assert response_body(response)["error"]["code"] == "not_found"
        assert env.calls.operations == []

    def test_both_are_stored_like_those_of_a_server_list(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def stored(assessment: SimpleNamespace) -> list[dict[str, Any]]:
            item = item_of(api_env, assessment)
            stem = item["result_key"].removesuffix(".json")
            assert [item[k] for k in self.REPORT_KEYS] == [f"{stem}.pdf", f"{stem}.csv"]
            puts = {p["Key"]: p for p in api_env.calls.params("PutObject")}
            found = [puts[item[key]] | {"Key": "", "Body": b""} for key in self.REPORT_KEYS]
            own = assessment.assessment_id
            return [one | {k: str(v).replace(own, "ID") for k, v in one.items()} for one in found]

        account = stored(completed(api_env))
        assert account == stored(completed_servers(api_env, monkeypatch))

    @pytest.mark.parametrize("report_format", ["pdf", "csv"])
    def test_the_link_gives_the_file(self, api_env: Any, report_format: str) -> None:
        assessment = completed(api_env)
        response = report(assessment.assessment_id, report_format=report_format)
        assert response["statusCode"] == 200
        key = item_of(api_env, assessment)[f"report_{report_format}_key"]
        assert key in response_body(response)["url"]
        data = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read()
        if report_format == "pdf":
            assert "USD 39.40" in pdf_text(data)
        else:
            assert ["Summary", "Total cost"] in [row[:2] for row in csv_cells(data)]

    def test_before_completion_and_for_an_older_result_it_is_a_404(self, api_env: Any) -> None:
        response = report(uploaded(api_env).assessment_id)
        assert response["statusCode"] == 404
        older = completed(api_env)
        api_env.table.update_item(
            Key={"pk": "TENANT#tenant-a", "sk": older.sk},
            UpdateExpression="REMOVE report_pdf_key, report_csv_key",
        )
        self.without_reports(api_env, older)

    @pytest.mark.parametrize(
        "changes",
        [
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "fixture"},
            {"customer_presentable": False},
        ],
    )
    def test_an_item_that_is_not_presentable_gives_no_link(
        self, api_env: Any, changes: dict[str, Any]
    ) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, **changes)
        api_env.calls.clear()
        assert report(assessment.assessment_id)["statusCode"] == 503
        assert api_env.calls.operations == []

    def test_an_error_in_a_report_keeps_the_result_and_logs_only_its_type(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*_: Any, **__: Any) -> Any:
            raise ValueError("SECRET-NAME")

        monkeypatch.setattr(processing, "build_account_reports", broken)
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = completed(api_env)
        self.without_reports(api_env, assessment)
        (event,) = [r for r in log_capture.records if r["message"] == "report_build_failed"]
        assert event["reason"] == "ValueError"
        assert "SECRET-NAME" not in log_capture.text
        assert not is_visible(api_env, assessment.key)

    def test_a_spent_budget_costs_only_the_reports(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        real = processing.build_account_reports

        def slow(*args: Any, **kwargs: Any) -> Any:
            clock[0] += 1000.0
            return real(*args, **kwargs)

        monkeypatch.setattr(processing, "build_account_reports", slow)
        self.without_reports(api_env, completed(api_env))

    @pytest.mark.parametrize("connected", [False, True])
    def test_the_report_says_who_read_the_account(self, api_env: Any, connected: bool) -> None:
        assessment = queued(api_env)
        if connected:  # as services/starting.py stores it, never from a request
            update(api_env, assessment, connection_id=str(uuid.uuid4()))
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        key = item_of(api_env, assessment)["report_pdf_key"]
        pdf = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=key)["Body"].read()
        text = " ".join(pdf_text(pdf))
        assert source_note("AWS", connected=connected) in text
        assert source_note("AWS", connected=not connected) not in text

    @pytest.mark.parametrize("failing", [".pdf", ".csv"])
    def test_a_report_that_cannot_be_stored_costs_only_the_download(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, failing: str
    ) -> None:
        real = processing._store

        def store(s3: Any, settings: Any, key: str, *args: Any, **kwargs: Any) -> None:
            if key.endswith(failing):
                raise ClientError({"Error": {"Code": "SlowDown"}}, "PutObject")
            real(s3, settings, key, *args, **kwargs)

        monkeypatch.setattr(processing, "_store", store)
        assessment = completed(api_env)
        self.without_reports(api_env, assessment)
        # The one that is there is known to the item, so the delete button removes it.
        item = item_of(api_env, assessment)
        listed = api_env.s3.list_objects_v2(
            Bucket=REPORTS_BUCKET, Prefix=f"results/tenant-a/{assessment.assessment_id}/"
        )
        keys = {one["Key"] for one in listed["Contents"]}
        assert keys == {item[k] for k in ("result_key", *self.REPORT_KEYS) if k in item}


class TestTheTwoKindsNeverMix:
    """CLAUDE.md rule 13, for both kinds: refuse unless everything says it is the real source."""

    @pytest.mark.parametrize(
        "changes",
        [
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "fixture"},
            {"pricing_source": None},
            {"customer_presentable": False},
            {"customer_presentable": "true"},
            {"customer_presentable": None},
            {"content_type": CSV_TYPE},
        ],
    )
    def test_an_item_that_does_not_match_is_a_503_and_the_result_is_not_read(
        self, api_env: Any, changes: dict[str, Any]
    ) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, **changes)
        api_env.calls.clear()
        assert get(assessment.assessment_id)["statusCode"] == 503
        assert api_env.calls.operations == []

    @pytest.mark.parametrize(
        "changes",
        [
            {"kind": "servers"},
            {"kind": None},
            {"pricing_source": "aws-price-list"},
            {"pricing_source": "fixture"},
            {"customer_presentable": False},
            {"customer_presentable": 1},
        ],
    )
    def test_a_document_that_does_not_match_is_a_503(
        self, api_env: Any, changes: dict[str, Any]
    ) -> None:
        assessment = completed(api_env)
        document = stored_document(api_env, assessment)
        store_document(api_env, assessment, document | changes)
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 503
        assert "39.40" not in response["body"]

    @pytest.mark.parametrize("changes", [{}, {"pricing_source": "aws-cost-explorer"}])
    def test_a_server_list_result_cannot_pass_as_an_aws_account(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
    ) -> None:
        assessment = completed_servers(api_env, monkeypatch)
        assert get(assessment.assessment_id)["statusCode"] == 200
        update(api_env, assessment, content_type=JSON_TYPE, **changes)
        assert get(assessment.assessment_id)["statusCode"] == 503

    def test_a_server_list_with_the_bill_as_its_source_is_refused(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = completed_servers(api_env, monkeypatch)
        update(api_env, assessment, pricing_source="aws-cost-explorer")
        assert get(assessment.assessment_id)["statusCode"] == 503

    def test_an_aws_document_behind_a_server_list_item_is_never_shown(self, api_env: Any) -> None:
        assessment = completed(api_env)
        update(api_env, assessment, content_type=CSV_TYPE, pricing_source="aws-price-list")
        response = get(assessment.assessment_id)
        assert response["statusCode"] == 500
        assert "39.40" not in response["body"]


class TestWorker:
    @pytest.mark.parametrize(
        ("content", "code"),
        [
            (b"SECRET-CONTENT", "file:malformed_json"),
            (b"{}", "file:not_an_inventory"),
            (encode(valid() | {"SECRET-CONTENT": 1}), "file:unknown_field"),
            (encode(valid() | {"version": 4}), "file:unsupported_version"),
        ],
    )
    def test_a_bad_file_is_invalid_with_the_code_only(
        self,
        api_env: Any,
        log_capture: Any,
        monkeypatch: pytest.MonkeyPatch,
        content: bytes,
        code: str,
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = completed(api_env, content)
        assert response_body(get(assessment.assessment_id)) == {
            "status": "INVALID",
            "errors": [code],
        }
        assert "SECRET" not in log_capture.text
        assert not is_visible(api_env, assessment.key)

    def test_a_result_over_the_limit_is_invalid(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(processing, "MAX_RESULT_BYTES", 100)
        assessment = completed(api_env)
        body = response_body(get(assessment.assessment_id))
        assert body == {"status": "INVALID", "errors": ["file:result_too_large"]}
        assert "PutObject" not in api_env.calls.operations

    def test_savings_that_do_not_fit_are_left_out_and_the_rest_is_kept(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(processing, "MAX_RESULT_BYTES", 1_500)
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        account = response_body(get(assessment.assessment_id))["aws"]
        assert account["cost"]["total"] == "39.40"
        assert (account["savings"], account["move"]) == (None, None)
        assert account["savings_unavailable"] == account["move_unavailable"] == "result_too_large"

    @pytest.mark.parametrize(
        "move",
        ["x", MOVE | {"target_region": "../x"}, MOVE | {"both_sides_days": Decimal("1.5")}, {}],
    )
    @pytest.mark.parametrize("limit", [None, 1_500])
    def test_stored_choices_that_are_not_valid_only_cost_the_move(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, move: Any, limit: int | None
    ) -> None:
        if limit:
            monkeypatch.setattr(processing, "MAX_RESULT_BYTES", limit)
        assessment = queued(api_env)
        update(api_env, assessment, move=move)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        account = response_body(get(assessment.assessment_id))["aws"]
        assert (account["move"], account["move_unavailable"]) == (None, "stored_move_not_valid")
        assert account["savings_unavailable"] == ("result_too_large" if limit else None)
        assert not is_visible(api_env, assessment.key)

    def test_no_name_id_or_amount_is_logged(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = uploaded(api_env)
        start(assessment.assessment_id, {"move": MOVE})
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        for secret in ("shop", "Shop", "orders", "i-0a", "vol-", "39.4", "36.0"):
            assert secret not in log_capture.text

    def test_only_the_scanned_version_is_read(self, api_env: Any) -> None:
        assessment = completed(api_env)
        assert api_env.calls.operations == [
            "GetObjectTagging", "GetObject", *["PutObject"] * 3, "DeleteObject",
        ]  # fmt: skip
        (read,) = api_env.calls.params("GetObject")
        assert read["VersionId"] == assessment.version
        for put in api_env.calls.params("PutObject"):
            assert put["Key"].startswith(f"results/tenant-a/{assessment.assessment_id}/")
            assert put["ServerSideEncryption"] == "aws:kms"

    def test_a_newer_unscanned_version_goes_back_to_pending(self, api_env: Any) -> None:
        assessment = queued(api_env)
        put_object(api_env, assessment.key, b"{}", tag=None, content_type=JSON_TYPE)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "UPLOAD_PENDING"
        assert "GetObject" not in api_env.calls.operations

    @pytest.mark.parametrize("wrong", ["type", "size"])
    def test_the_stored_type_and_the_size_are_checked_before_reading(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch, wrong: str
    ) -> None:
        if wrong == "size":
            monkeypatch.setattr(aws_inventory, "MAX_BYTES", 10)
        assessment = queued(api_env, content_type=CSV_TYPE if wrong == "type" else JSON_TYPE)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "REJECTED"
        assert is_visible(api_env, assessment.key)  # left to the lifecycle: not read as a result

    def test_a_spent_time_budget_stores_and_deletes_nothing(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: clock[0])
        assessment = queued(api_env)
        real = processing.parse_aws_inventory

        def slow(data: bytes) -> Any:
            clock[0] += 1000.0
            return real(data)

        monkeypatch.setattr(processing, "parse_aws_inventory", slow)
        assert len(run_worker("tenant-a", assessment.assessment_id)["batchItemFailures"]) == 1
        assert item_of(api_env, assessment)["status"] == "QUEUED"
        assert api_env.calls.operations == ["GetObjectTagging", "GetObject"]

    def test_a_message_for_another_tenant_touches_nothing(self, api_env: Any) -> None:
        mine = queued(api_env)
        assert run_worker("tenant-b", mine.assessment_id) == OK
        assert api_env.calls.operations == []
        assert item_of(api_env, mine)["status"] == "QUEUED"

    def test_a_foreign_upload_key_is_neither_read_nor_deleted(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        victim = uploaded(api_env, tenant="tenant-b")
        mine = queued(api_env)
        update(api_env, mine, upload_key=victim.key)
        assert run_worker("tenant-a", mine.assessment_id) == OK
        assert item_of(api_env, mine)["status"] == "FAILED"
        update(api_env, mine, status="COMPLETED")  # the path of a repeated delivery
        assert run_worker("tenant-a", mine.assessment_id) == OK
        # The alarm filter matches this event, on both paths.
        violations = [r for r in log_capture.records if r["message"] == VIOLATION_EVENT]
        assert [v["operation"] for v in violations] == ["process_assessment", "delete_upload"]
        assert api_env.calls.operations == []
        assert is_visible(api_env, victim.key)


class TestUploadIsDeleted:
    def test_the_file_is_hidden_and_its_bytes_stay_as_an_old_version(self, api_env: Any) -> None:
        """What the docs say: a delete marker now, the bytes when the lifecycle runs."""
        assessment = completed(api_env)
        (deleted,) = api_env.calls.params("DeleteObject")
        assert deleted == {"Bucket": UPLOAD_BUCKET, "Key": assessment.key}
        assert not is_visible(api_env, assessment.key)
        versions = api_env.s3.list_object_versions(Bucket=UPLOAD_BUCKET, Prefix=assessment.key)
        assert len(versions["DeleteMarkers"]) == 1
        assert [v["IsLatest"] for v in versions["Versions"]] == [False]

    def test_a_server_list_is_not_deleted(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = completed_servers(api_env, monkeypatch)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert "DeleteObject" not in api_env.calls.operations
        assert is_visible(api_env, assessment.key)

    def test_a_failed_delete_changes_nothing_and_logs_no_key(
        self, api_env: Any, log_capture: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(assessment_worker, "logger", log_capture.logger)
        assessment = queued(api_env)

        def denied(**kwargs: Any) -> Any:
            error = {"Error": {"Code": "AccessDenied", "Message": kwargs["Key"]}}
            raise ClientError(error, "DeleteObject")

        monkeypatch.setattr(api_env.s3, "delete_object", denied)
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "COMPLETED"
        assert get(assessment.assessment_id)["statusCode"] == 200
        (record,) = [r for r in log_capture.records if r["message"] == "upload_delete_failed"]
        assert record["error_type"] == "ClientError"
        assert assessment.key not in log_capture.text and "Shop" not in log_capture.text

    def test_a_repeated_delivery_finishes_the_delete_and_nothing_else(self, api_env: Any) -> None:
        assessment = queued(api_env)
        update(api_env, assessment, status="COMPLETED")  # stopped right after the last write
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert api_env.calls.operations == ["DeleteObject"]
        assert not is_visible(api_env, assessment.key)

    def test_an_assessment_that_expired_meanwhile_is_not_overwritten(self, api_env: Any) -> None:
        assessment = queued(api_env)
        after_call(api_env.s3, "PutObject", lambda _: update(api_env, assessment, status="EXPIRED"))
        assert run_worker("tenant-a", assessment.assessment_id) == OK
        assert item_of(api_env, assessment)["status"] == "EXPIRED"
        assert "DeleteObject" not in api_env.calls.operations


def test_money_is_exact_for_the_largest_allowed_amounts() -> None:
    document = valid()
    document["cost"]["lines"] = [line(amortized="999999999999.9999999999")] * 20_000
    document["cost"]["servers_by_payment"] = []
    inventory = aws_inventory.parse_aws_inventory(encode(document))
    assert isinstance(inventory, aws_inventory.AwsInventory)
    total = aws_account_document("a", inventory)["aws"]["cost"]["total"]
    assert Decimal(total) == Decimal("20000000000000000.00")
