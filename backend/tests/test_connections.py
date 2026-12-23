"""POST, GET and DELETE /connections. Cross-tenant negative tests first."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from api_helpers import ORIGIN, FakeContext, api_event, response_body
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.handlers import connections
from migrateiq.services.connections import MAX_CONNECTIONS

ACCOUNT = "111122223333"
OWN_ACCOUNT = "444455556666"
FIELDS = {
    "connection_id",
    "external_id",
    "label",
    "account_last4",
    "status",
    "created_at",
    "tested_at",
    "problem",
}


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch, log_capture: Any) -> Any:
    monkeypatch.setattr(connections, "logger", log_capture.logger)
    return log_capture


def call(
    method: str,
    body: Any = None,
    *,
    tenant: str | None = "tenant-a",
    connection_id: str | None = None,
    action: str = "",
    arn: str = f"arn:aws:lambda:ap-south-1:{OWN_ACCOUNT}:function:migrateiq-test",
    **kwargs: Any,
) -> dict[str, Any]:
    path = None if connection_id is None else {"connection_id": connection_id}
    event = api_event(body=body, tenant=tenant, path=path, **kwargs)
    event["httpMethod"] = method
    event["resource"] = "/connections" + ("/{connection_id}" if connection_id else "") + action
    context = FakeContext(10_000)
    context.invoked_function_arn = arn  # type: ignore[attr-defined]
    return connections.handler(event, context)


def create(account: str = ACCOUNT, label: str = "Dev", tenant: str = "tenant-a") -> dict[str, Any]:
    response = call("POST", {"account_id": account, "label": label}, tenant=tenant)
    assert response["statusCode"] == 201, response["body"]
    return response_body(response)


def listed(tenant: str = "tenant-a", **kwargs: Any) -> list[dict[str, Any]]:
    response = call("GET", tenant=tenant, **kwargs)
    assert response["statusCode"] == 200
    return response_body(response)["connections"]


class TestIsolation:
    def test_a_tenant_never_sees_or_deletes_another_tenants_connection(self, api_env: Any) -> None:
        theirs = create(tenant="tenant-b")
        assert listed() == []
        foreign = call("DELETE", connection_id=theirs["connection_id"])
        missing = call("DELETE", connection_id=str(uuid.uuid4()))
        assert foreign["statusCode"] == missing["statusCode"] == 404
        bodies = [response_body(r) for r in (foreign, missing)]
        assert bodies[0].keys() == bodies[1].keys()
        assert foreign["body"] == missing["body"]
        assert listed("tenant-b") == [theirs]

    def test_the_same_account_of_two_tenants_gets_two_external_ids(self, api_env: Any) -> None:
        assert create()["external_id"] != create(tenant="tenant-b")["external_id"]

    def test_a_tenant_in_the_request_changes_nothing(self, api_env: Any) -> None:
        create(tenant="tenant-b")
        assert listed(query={"tenant_id": "tenant-b"}, headers={"x-tenant-id": "tenant-b"}) == []
        body = {"account_id": ACCOUNT, "label": "Dev", "tenant_id": "tenant-b"}
        assert call("POST", body)["statusCode"] == 400

    @pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
    def test_no_tenant_claim_no_answer(self, api_env: Any, method: str) -> None:
        body = {"account_id": ACCOUNT, "label": "Dev"}
        response = call(method, body, tenant=None, connection_id=str(uuid.uuid4()))
        assert response["statusCode"] in (401, 403)
        assert api_env.table.scan()["Items"] == []


class TestCreate:
    def test_the_answer_and_the_stored_record(self, api_env: Any) -> None:
        made = create(label="  Dev account ")
        assert set(made) == FIELDS
        assert made["label"] == "Dev account"
        assert made["account_last4"] == "3333"
        assert made["status"] == "UNTESTED"
        assert made["tested_at"] is None
        assert uuid.UUID(made["external_id"]).version == 4
        assert made["external_id"] != made["connection_id"]
        (item,) = api_env.table.scan()["Items"]
        assert item["pk"] == "TENANT#tenant-a"
        assert item["sk"] == f"CONNECTION#{made['connection_id']}"
        assert item["account_id"] == ACCOUNT

    @pytest.mark.parametrize("extra", ["external_id", "role_name", "role_arn", "status"])
    def test_the_customer_cannot_choose_our_values(self, api_env: Any, extra: str) -> None:
        body = {"account_id": ACCOUNT, "label": "Dev", extra: str(uuid.uuid4())}
        assert call("POST", body)["statusCode"] == 400
        assert listed() == []

    @pytest.mark.parametrize(
        "account",
        ["", "11112222333", "1111222233334", "11112222333a", " 111122223333", "111122223333\n"]
        + ["١١١١٢٢٢٢٣٣٣٣", 111122223333, None, ["111122223333"]],
    )
    def test_a_wrong_account_id_is_refused(self, api_env: Any, account: object) -> None:
        assert call("POST", {"account_id": account, "label": "Dev"})["statusCode"] == 400

    @pytest.mark.parametrize(
        "label",
        ["", "   ", "x" * 65, "a\nb", "a\u202eb", "a\u2028b", "=1+1", " =1+1", "+1", "-1", "@a"]
        + [7, None],
    )
    def test_a_wrong_label_is_refused(self, api_env: Any, label: object) -> None:
        assert call("POST", {"account_id": ACCOUNT, "label": label})["statusCode"] == 400

    def test_our_own_account_is_refused(self, api_env: Any) -> None:
        response = call("POST", {"account_id": OWN_ACCOUNT, "label": "Dev"})
        assert response["statusCode"] == 400
        assert listed() == []

    @pytest.mark.parametrize("arn", ["", "arn:aws:lambda:ap-south-1::function:x"])
    def test_nothing_is_stored_when_our_own_account_is_unknown(
        self, api_env: Any, arn: str
    ) -> None:
        body = {"account_id": ACCOUNT, "label": "Dev"}
        assert call("POST", body, arn=arn)["statusCode"] == 500
        assert listed() == []

    def test_the_same_account_twice_is_a_conflict(self, api_env: Any) -> None:
        create()
        again = call("POST", {"account_id": ACCOUNT, "label": "Other"})
        assert again["statusCode"] == 409
        assert len(listed()) == 1

    def test_the_limit(self, api_env: Any) -> None:
        for number in range(MAX_CONNECTIONS):
            create(f"{number:012d}")
        assert call("POST", {"account_id": ACCOUNT, "label": "Dev"})["statusCode"] == 409
        assert len(listed()) == MAX_CONNECTIONS
        assert call("DELETE", connection_id=listed()[0]["connection_id"])["statusCode"] == 200
        create()


class TestListAndDelete:
    def test_newest_first_and_no_full_account_id(self, api_env: Any) -> None:
        repo = TenantRepository(api_env.table, TenantContext("tenant-a"))
        for day in (1, 3, 2):
            item = {
                "status": "CONNECTED",
                "account_id": ACCOUNT,
                "external_id": str(uuid.uuid4()),
                "label": f"Day {day}",
                "created_at": f"2026-12-0{day}T00:00:00Z",
                "tested_at": "2026-12-04T00:00:00Z",
            }
            repo.put_item(f"CONNECTION#{uuid.uuid4()}", item)
        repo.put_item(f"ASSESSMENT#{uuid.uuid4()}", {"status": "COMPLETED"})
        response = call("GET")
        rows = response_body(response)["connections"]
        assert [row["label"] for row in rows] == ["Day 3", "Day 2", "Day 1"]
        assert all(set(row) == FIELDS for row in rows)
        assert rows[0]["tested_at"] == "2026-12-04T00:00:00Z"
        assert ACCOUNT not in response["body"]
        assert response["headers"]["Access-Control-Allow-Origin"] == ORIGIN
        assert response["headers"]["Cache-Control"] == "no-store"

    def test_delete_removes_the_record_and_only_that(self, api_env: Any) -> None:
        first, second = create(), create("222233334444")
        response = call("DELETE", connection_id=first["connection_id"])
        assert response_body(response) == {
            "connection_id": first["connection_id"],
            "deleted": True,
        }
        assert listed() == [second]
        assert call("DELETE", connection_id=first["connection_id"])["statusCode"] == 404

    @pytest.mark.parametrize("value", [None, "", "x", "../a", "ASSESSMENT#1", "A" * 36])
    def test_delete_needs_an_exact_id(self, api_env: Any, value: str | None) -> None:
        assert call("DELETE", connection_id=value)["statusCode"] == 400

    @pytest.mark.parametrize("method", ["PUT", "get", "", None])
    def test_other_methods_are_refused(self, api_env: Any, method: Any) -> None:
        assert call(method)["statusCode"] == 400


def test_logs_hold_no_account_id_external_id_or_label(api_env: Any, logs: Any) -> None:
    made = create(label="Secret project")
    listed()
    call("POST", {"account_id": ACCOUNT, "label": "Secret project"})
    call("DELETE", connection_id=made["connection_id"])
    text = logs.text
    assert "connection_created" in text
    for private in (ACCOUNT, "3333", made["external_id"], "Secret project"):
        assert private not in text
