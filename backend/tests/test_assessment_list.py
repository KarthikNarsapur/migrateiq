"""GET /assessments: the history of the last 7 days.

Cross-tenant negative tests first: a tenant sees its own assessments only, whatever the request
says. Then the window, the TTL, the order, paging, both caps, malformed items, and what may
appear in the response and in the logs.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from botocore.exceptions import ClientError

from api_helpers import (
    ORIGIN,
    REQUEST_ID,
    FakeContext,
    api_event,
    response_body,
    seed_assessment,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE, TenantRepository
from migrateiq.handlers import assessment_list
from migrateiq.services import history

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
ROW_FIELDS = {
    "assessment_id",
    "file_name",
    "created_at",
    "status",
    "servers_total",
    "kind",
    "connected",
}


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "utc_now", lambda: NOW)


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch, log_capture: Any) -> Any:
    monkeypatch.setattr(assessment_list, "logger", log_capture.logger)
    return log_capture


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def call(tenant: str | None = "tenant-a", context: Any = None, **kwargs: Any) -> dict[str, Any]:
    event = api_event(tenant=tenant, **kwargs)
    event["httpMethod"] = "GET"
    event["resource"] = "/assessments"
    return assessment_list.handler(event, context or FakeContext(10_000))


def listed(tenant: str = "tenant-a", **kwargs: Any) -> dict[str, Any]:
    response = call(tenant, **kwargs)
    assert response["statusCode"] == 200
    return response_body(response)


def ids(body: dict[str, Any]) -> list[str]:
    return [row["assessment_id"] for row in body["assessments"]]


def seed(
    env: Any,
    tenant: str = "tenant-a",
    *,
    age: timedelta = timedelta(hours=1),
    status: str = "QUEUED",
    assessment_id: str | None = None,
    **extra: Any,
) -> str:
    values = {"created_at": stamp(NOW - age), **extra}
    return seed_assessment(
        env, tenant, status=status, assessment_id=assessment_id, extra=values
    ).assessment_id


def seed_many(env: Any, count: int, tenant: str = "tenant-a") -> list[str]:
    """`count` assessments, one second apart. Returns the ids, newest first."""
    made = []
    with env.table.batch_writer() as batch:
        for index in range(count):
            assessment_id = str(uuid.uuid4())
            made.append(assessment_id)
            batch.put_item(
                Item={
                    PK_ATTRIBUTE: f"TENANT#{tenant}",
                    SK_ATTRIBUTE: f"ASSESSMENT#{assessment_id}",
                    "status": "QUEUED",
                    "file_name": "servers.csv",
                    "created_at": stamp(NOW - timedelta(seconds=index)),
                }
            )
    return made


# ---------------------------------------------------------------------------
# Tenant isolation


class TestCrossTenant:
    def test_each_tenant_sees_only_its_own_assessments(self, api_env: Any) -> None:
        of_a = {seed(api_env, "tenant-a") for _ in range(3)}
        of_b = {seed(api_env, "tenant-b") for _ in range(2)}
        assert set(ids(listed("tenant-a"))) == of_a
        assert set(ids(listed("tenant-b"))) == of_b

    def test_a_tenant_without_assessments_gets_an_empty_list(self, api_env: Any) -> None:
        seed(api_env, "tenant-a")
        assert listed("tenant-b") == {"window_days": 7, "truncated": False, "assessments": []}

    def test_a_tenant_whose_name_is_a_prefix_sees_nothing_of_the_longer_one(
        self, api_env: Any
    ) -> None:
        seed(api_env, "tenant-ab")
        assert ids(listed("tenant-a")) == []

    def test_the_same_id_in_two_tenants_shows_each_its_own_row(self, api_env: Any) -> None:
        shared = str(uuid.uuid4())
        seed(api_env, "tenant-a", assessment_id=shared, file_name="a.csv")
        seed(api_env, "tenant-b", assessment_id=shared, file_name="b.csv")
        assert [r["file_name"] for r in listed("tenant-a")["assessments"]] == ["a.csv"]
        assert [r["file_name"] for r in listed("tenant-b")["assessments"]] == ["b.csv"]

    def test_identity_values_in_the_body_query_path_or_headers_are_ignored(
        self, api_env: Any
    ) -> None:
        seed(api_env, "tenant-a")
        own = seed(api_env, "tenant-b")
        attack = {"tenant_id": "tenant-a", "custom:tenant_id": "tenant-a", "sub": "tenant-a"}
        body = listed(
            "tenant-b",
            body=attack,
            query={**attack, "days": "3650", "limit": "1"},
            path=attack,
            headers={"X-Tenant-Id": "tenant-a", "Authorization": "tenant-a"},
        )
        assert ids(body) == [own]
        assert body["window_days"] == 7

    @pytest.mark.parametrize(
        "claims", [{}, {"sub": "tenant-a"}, {"custom:tenant_id": ""}, {"tenant_id": "tenant-a"}]
    )
    def test_a_missing_tenant_claim_is_rejected(self, api_env: Any, claims: dict[str, str]) -> None:
        made = seed(api_env, "tenant-a")
        response = call(claims=claims, query={"tenant_id": "tenant-a"})
        assert response["statusCode"] in (401, 403)
        assert made not in response["body"]

    def test_paging_stays_inside_the_callers_partition(self, api_env: Any) -> None:
        of_a = seed_many(api_env, 130, "tenant-a")
        seed_many(api_env, 130, "tenant-b")
        assert ids(listed("tenant-a")) == of_a

    def test_a_foreign_item_from_the_table_fails_the_whole_request_and_alarms(
        self, api_env: Any, logs: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class ForeignTable:
            def query(self, **_: Any) -> dict[str, Any]:
                return {
                    "Items": [
                        {
                            PK_ATTRIBUTE: "TENANT#tenant-b",
                            SK_ATTRIBUTE: f"ASSESSMENT#{uuid.uuid4()}",
                            "file_name": "foreign.csv",
                        }
                    ]
                }

        monkeypatch.setattr(assessment_list.aws, "dynamodb_table", lambda _: ForeignTable())
        response = call("tenant-a")
        assert response["statusCode"] == 500
        assert "foreign" not in response["body"]
        assert "tenant_isolation_violation" in [r["message"] for r in logs.records]


# ---------------------------------------------------------------------------
# Window, TTL and order


class TestWindow:
    def test_exactly_seven_days_is_in_and_one_second_more_is_out(self, api_env: Any) -> None:
        edge = seed(api_env, age=timedelta(days=7))
        seed(api_env, age=timedelta(days=7, seconds=1))
        assert ids(listed()) == [edge]

    def test_an_old_assessment_that_finished_recently_is_out(self, api_env: Any) -> None:
        seed(
            api_env,
            age=timedelta(days=8),
            status="COMPLETED",
            completed_at=stamp(NOW - timedelta(hours=1)),
        )
        assert ids(listed()) == []

    def test_items_past_their_ttl_are_left_out(self, api_env: Any) -> None:
        epoch = int(NOW.timestamp())
        seed(api_env, expires_at=epoch - 1)
        seed(api_env, expires_at=epoch)
        kept = seed(api_env, expires_at=epoch + 1)
        assert ids(listed()) == [kept]


class TestOrder:
    def test_newest_first(self, api_env: Any) -> None:
        oldest = seed(api_env, age=timedelta(days=5))
        newest = seed(api_env, age=timedelta(minutes=1))
        middle = seed(api_env, age=timedelta(days=2))
        assert ids(listed()) == [newest, middle, oldest]

    def test_equal_times_are_ordered_by_id(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made = [seed(api_env) for _ in range(6)]
        last_id = "ffffffff" + str(uuid.uuid4())[8:]
        newer = seed(api_env, age=timedelta(minutes=1), assessment_id=last_id)
        query = TenantRepository.query

        def reversed_page(self: Any, *args: Any, **kwargs: Any) -> Any:
            page = query(self, *args, **kwargs)
            page.items.reverse()  # the order must not depend on the order of the table
            return page

        monkeypatch.setattr(TenantRepository, "query", reversed_page)
        assert ids(listed()) == [newer, *sorted(made)]


# ---------------------------------------------------------------------------
# Paging and caps


class TestCaps:
    def test_more_than_one_page_is_read_in_full(self, api_env: Any, logs: Any) -> None:
        made = seed_many(api_env, 150)
        body = listed()
        assert ids(body) == made
        assert body["truncated"] is False
        assert "history_truncated" not in logs.text

    def test_the_row_cap_keeps_the_newest_and_says_so(self, api_env: Any, logs: Any) -> None:
        made = seed_many(api_env, history.MAX_ROWS + 1)
        body = listed()
        assert ids(body) == made[: history.MAX_ROWS]
        assert body["truncated"] is True
        record = next(r for r in logs.records if r["message"] == "history_truncated")
        assert (record["page_cap_hit"], record["row_cap_hit"]) == (False, True)

    def test_exactly_the_row_cap_is_not_truncated(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(history, "MAX_ROWS", 3)
        made = seed_many(api_env, 3)
        body = listed()
        assert (ids(body), body["truncated"]) == (made, False)

    def test_the_page_cap_stops_reading_and_says_so(
        self, api_env: Any, logs: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(history, "MAX_PAGES", 2)
        monkeypatch.setattr(history, "MAX_QUERY_LIMIT", 3)
        made = seed_many(api_env, 10)
        calls: list[Any] = []
        query = TenantRepository.query

        def counted(self: Any, *args: Any, **kwargs: Any) -> Any:
            calls.append(kwargs)
            return query(self, *args, **kwargs)

        monkeypatch.setattr(TenantRepository, "query", counted)
        body = listed()
        assert len(calls) == 2
        # The items read are the first six by sort key, not the six newest.
        assert set(ids(body)) == set(sorted(made)[:6])
        assert body["truncated"] is True
        record = next(r for r in logs.records if r["message"] == "history_truncated")
        assert (record["page_cap_hit"], record["row_cap_hit"]) == (True, False)

    def test_the_caps_bound_the_response_size(self) -> None:
        widest = {
            "assessment_id": str(uuid.uuid4()),
            "file_name": "\U0001f600" * 255,
            "created_at": stamp(NOW),
            "status": "COMPLETED",
            "servers_total": 5000,
        }
        assert len(json.dumps([widest] * history.MAX_ROWS)) < 1_000_000
        assert history.MAX_PAGES <= 10

    def test_an_exhausted_time_budget_is_a_503_not_a_partial_list(self, api_env: Any) -> None:
        seed(api_env)
        response = call(context=FakeContext(remaining_ms=1_000))
        assert response["statusCode"] == 503
        assert response["headers"]["Access-Control-Allow-Origin"] == ORIGIN


# ---------------------------------------------------------------------------
# Rows


class TestRows:
    @pytest.mark.parametrize(
        ("stored", "shown"),
        [
            ("UPLOAD_PENDING", "PENDING"),
            ("QUEUED", "QUEUED"),
            ("COMPLETED", "COMPLETED"),
            ("REJECTED", "REJECTED"),
            ("INVALID", "INVALID"),
            ("FAILED", "FAILED"),
            ("EXPIRED", "EXPIRED"),
        ],
    )
    def test_statuses_are_the_ones_clients_already_see(
        self, api_env: Any, stored: str, shown: str
    ) -> None:
        seed(api_env, status=stored)
        assert [r["status"] for r in listed()["assessments"]] == [shown]

    def test_only_the_allowed_fields_are_returned(self, api_env: Any) -> None:
        made = seed(
            api_env,
            status="COMPLETED",
            file_name="estate.csv",
            result_key="results/tenant-a/HIDDEN-KEY.json",
            report_pdf_key="results/tenant-a/HIDDEN-KEY.pdf",
            current_monthly_cost="98765.43",
            pricing_source="fixture",
            customer_presentable=False,
            error_codes=["HIDDEN-DETAIL"],
            failed_reason="HIDDEN-DETAIL",
            unexpected="HIDDEN-OTHER",
            summary={"servers_total": 12, "excluded_would_add_monthly": "98765.43"},
        )
        response = call()
        assert response_body(response) == {
            "window_days": 7,
            "truncated": False,
            "assessments": [
                {
                    "assessment_id": made,
                    "file_name": "estate.csv",
                    "created_at": stamp(NOW - timedelta(hours=1)),
                    "status": "COMPLETED",
                    "servers_total": 12,
                    "kind": "servers",
                    "connected": False,
                }
            ],
        }
        for hidden in ("HIDDEN", "98765", "incoming/", "results/", "tenant-a", "fixture"):
            assert hidden not in response["body"], hidden

    def test_invalid_rows_carry_no_error_codes(self, api_env: Any) -> None:
        seed(api_env, status="INVALID", error_codes=["3:cpu:not_a_number"])
        (row,) = listed()["assessments"]
        assert set(row) == ROW_FIELDS
        assert row["servers_total"] is None

    @pytest.mark.parametrize(
        ("summary", "expected"),
        [
            ({"servers_total": 5000}, 5000),
            ({"servers_total": 0}, 0),
            ({"servers_total": Decimal("7.0")}, 7),
            ({"servers_total": Decimal("7.5")}, None),
            ({"servers_total": -1}, None),
            ({"servers_total": "7"}, None),
            ({"servers_total": True}, None),
            ({}, None),
            ("7", None),
            (None, None),
        ],
    )
    def test_the_server_count_is_a_whole_number_or_null(
        self, api_env: Any, summary: Any, expected: int | None
    ) -> None:
        seed(api_env, status="COMPLETED", summary=summary)
        (row,) = listed()["assessments"]
        assert row["servers_total"] == expected
        assert type(row["servers_total"]) is type(expected)

    def test_the_server_count_is_null_until_completed(self, api_env: Any) -> None:
        seed(api_env, status="QUEUED", summary={"servers_total": 4})
        assert listed()["assessments"][0]["servers_total"] is None


class TestMalformedItems:
    @pytest.mark.parametrize(
        ("reason", "extra"),
        [
            ("created_at", {"created_at": None}),
            ("created_at", {"created_at": 1766400000}),
            ("created_at", {"created_at": "PRIVATE-yesterday"}),
            ("created_at", {"created_at": "2026-12-22T9:5:1Z"}),
            ("status", {"status": "PRIVATE-STATUS"}),
            ("status", {"status": None}),
            ("status", {"status": ["QUEUED"]}),
            ("file_name", {"file_name": None}),
            ("file_name", {"file_name": ""}),
            ("file_name", {"file_name": "PRIVATE" * 50}),
        ],
    )
    def test_one_bad_item_is_skipped_and_logged_without_content(
        self, api_env: Any, logs: Any, reason: str, extra: dict[str, Any]
    ) -> None:
        good = seed(api_env)
        seed_assessment(api_env, "tenant-a", extra={"created_at": stamp(NOW), **extra})
        assert ids(listed()) == [good]
        record = next(r for r in logs.records if r["message"] == "history_items_skipped")
        assert record["reasons"] == {reason: 1}
        assert "PRIVATE" not in logs.text

    def test_a_sort_key_that_is_not_an_assessment_id_is_skipped(
        self, api_env: Any, logs: Any
    ) -> None:
        good = seed(api_env)
        seed(api_env, assessment_id="PRIVATE-id")
        assert ids(listed()) == [good]
        assert "history_items_skipped" in logs.text
        assert "PRIVATE" not in logs.text

    def test_other_item_types_of_the_tenant_are_never_read(self, api_env: Any, logs: Any) -> None:
        repo = TenantRepository(api_env.table, TenantContext("tenant-a"))
        repo.put_item("PROFILE#1", {"file_name": "x", "created_at": stamp(NOW)})
        assert ids(listed()) == []
        assert "history_items_skipped" not in logs.text


# ---------------------------------------------------------------------------
# Logs, headers and errors


def test_file_names_are_never_logged(api_env: Any, logs: Any) -> None:
    seed(api_env, file_name="Acme-Bank-estate.csv")
    assert listed()["assessments"][0]["file_name"] == "Acme-Bank-estate.csv"
    assert "Acme" not in logs.text
    record = next(r for r in logs.records if r["message"] == "assessments_listed")
    assert (record["count"], record["truncated"]) == (1, False)
    assert record["correlation_id"] == REQUEST_ID


def test_the_response_has_the_cors_and_no_store_headers(api_env: Any) -> None:
    headers = call()["headers"]
    assert headers["Access-Control-Allow-Origin"] == ORIGIN
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Correlation-Id"] == REQUEST_ID


def test_a_dynamodb_fault_is_a_generic_500(
    api_env: Any, logs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "HIDDEN-ARN"}}, "Query"
        )

    monkeypatch.setattr(TenantRepository, "query", broken)
    response = call()
    assert response["statusCode"] == 500
    assert response_body(response)["error"] == {
        "code": "internal_error",
        "message": "Internal server error",
        "correlation_id": REQUEST_ID,
    }
    assert response["headers"]["Access-Control-Allow-Origin"] == ORIGIN


def test_only_dynamodb_queries_are_made(api_env: Any) -> None:
    """The role has dynamodb:Query only, so any other call would fail when deployed."""
    seed(api_env)
    seen: list[str] = []
    events = assessment_list.aws.dynamodb_table(api_env.settings).meta.client.meta.events
    events.register("before-call.dynamodb.*", lambda model, **_: seen.append(model.name))
    api_env.calls.clear()
    listed()
    assert seen == ["Query"]
    assert api_env.calls.operations == []
