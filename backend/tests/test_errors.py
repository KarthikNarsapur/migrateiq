from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from conftest import make_event
from migrateiq.common.errors import (
    AppError,
    ConflictError,
    ForbiddenError,
    InternalError,
    ItemExistsError,
    NotFoundError,
    ResultExpiredError,
    TenantIsolationError,
    UnauthorizedError,
    ValidationError,
    error_response,
    get_correlation_id,
)


def _body(response: dict[str, Any]) -> dict[str, Any]:
    return json.loads(response["body"])


class TestStatusMapping:
    @pytest.mark.parametrize(
        ("error", "status", "code"),
        [
            (ValidationError("x"), 400, "validation_error"),
            (UnauthorizedError("x"), 401, "unauthorized"),
            (ForbiddenError("x"), 403, "forbidden"),
            (NotFoundError("x"), 404, "not_found"),
            (ConflictError("x"), 409, "conflict"),
            (ResultExpiredError("x"), 410, "result_expired"),
            (ItemExistsError("x"), 409, "conflict"),
            (InternalError("x"), 500, "internal_error"),
            (TenantIsolationError("x"), 500, "internal_error"),
        ],
    )
    def test_mapping(self, error: AppError, status: int, code: str) -> None:
        response = error_response(error, make_event())
        assert response["statusCode"] == status
        assert _body(response)["error"]["code"] == code

    def test_response_shape_and_headers(self) -> None:
        response = error_response(ForbiddenError("missing_claims"), make_event())
        body = _body(response)
        assert set(body) == {"error"}
        assert set(body["error"]) == {"code", "message", "correlation_id"}
        headers = response["headers"]
        assert headers["Content-Type"] == "application/json"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Strict-Transport-Security"] == "max-age=63072000; includeSubDomains"
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Correlation-Id"] == body["error"]["correlation_id"]


class TestNothingInternalIsExposed:
    @pytest.mark.parametrize(
        "exc",
        [
            ValueError("secret-token-abc"),
            KeyError("secret-token-abc"),
            RuntimeError("secret-token-abc"),
            ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "secret-token-abc"}}, "PutItem"
            ),
        ],
    )
    def test_unknown_exceptions_become_a_generic_500(self, exc: Exception) -> None:
        response = error_response(exc, make_event())
        assert response["statusCode"] == 500
        text = json.dumps(response)
        assert "secret-token-abc" not in text
        assert type(exc).__name__ not in text
        assert "Traceback" not in text
        assert _body(response)["error"]["code"] == "internal_error"

    def test_internal_reason_is_not_in_the_response(self) -> None:
        response = error_response(ForbiddenError("missing_tenant_claim"), make_event())
        assert "missing_tenant_claim" not in json.dumps(response)

    def test_validation_error_does_not_echo_input(self) -> None:
        response = error_response(ValidationError("bad_field"), make_event(body="evil-input"))
        assert "evil-input" not in json.dumps(response)
        assert "bad_field" not in json.dumps(response)

    def test_chained_cause_is_not_exposed(self) -> None:
        try:
            try:
                raise ValueError("secret-token-abc")
            except ValueError as inner:
                raise InternalError("wrapped") from inner
        except InternalError as outer:
            assert "secret-token-abc" not in json.dumps(error_response(outer, make_event()))


class TestCorrelationId:
    def test_api_gateway_request_id_is_preferred(self) -> None:
        event = make_event(request_id="c6af9ac6-7b61-11e6-9a41-93e8deadbeef")
        context = SimpleNamespace(aws_request_id=str(uuid.uuid4()))
        assert get_correlation_id(event, context) == "c6af9ac6-7b61-11e6-9a41-93e8deadbeef"

    def test_falls_back_to_the_lambda_request_id(self) -> None:
        lambda_id = str(uuid.uuid4())
        event = make_event(request_id=None)
        assert get_correlation_id(event, SimpleNamespace(aws_request_id=lambda_id)) == lambda_id

    def test_falls_back_to_a_generated_uuid(self) -> None:
        generated = get_correlation_id(make_event(request_id=None), None)
        assert str(uuid.UUID(generated)) == generated

    def test_client_supplied_header_is_ignored(self) -> None:
        event = make_event(
            request_id=None,
            headers={"X-Correlation-Id": "attacker-chosen-id", "x-correlation-id": "attacker"},
        )
        assert "attacker" not in get_correlation_id(event, None)

    @pytest.mark.parametrize(
        "bad_id",
        ["short", "x" * 200, "id\nINJECTED log line", "id with spaces", "id;DROP", "", "а" * 12],
    )
    def test_malformed_request_ids_are_replaced(self, bad_id: str) -> None:
        correlation_id = get_correlation_id(make_event(request_id=bad_id), None)
        assert correlation_id != bad_id
        assert str(uuid.UUID(correlation_id)) == correlation_id

    def test_header_and_body_carry_the_same_id(self) -> None:
        response = error_response(NotFoundError("x"), make_event(request_id="req-12345678"))
        assert response["headers"]["X-Correlation-Id"] == "req-12345678"
        assert _body(response)["error"]["correlation_id"] == "req-12345678"
