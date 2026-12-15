from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from conftest import make_event
from migrateiq.common.auth import MAX_TENANT_ID_LENGTH, TenantContext, get_tenant_context
from migrateiq.common.errors import ForbiddenError, error_response

CLAIM = "custom:tenant_id"


def _event_with_tenant(value: Any) -> dict[str, Any]:
    return make_event({CLAIM: value})


class TestAcceptsValidClaims:
    @pytest.mark.parametrize(
        "tenant_id",
        ["a", "tenant-1", "0abc", "a" * MAX_TENANT_ID_LENGTH, str(uuid.uuid4())],
    )
    def test_valid_tenant_ids(self, tenant_id: str) -> None:
        assert get_tenant_context(_event_with_tenant(tenant_id)).tenant_id == tenant_id

    def test_context_is_immutable(self) -> None:
        context = get_tenant_context(_event_with_tenant("tenant-a"))
        with pytest.raises(AttributeError):
            context.tenant_id = "tenant-b"  # type: ignore[misc]

    def test_max_length_is_64(self) -> None:
        assert MAX_TENANT_ID_LENGTH == 64


class TestMissingStructure:
    @pytest.mark.parametrize(
        ("event", "reason"),
        [
            (None, "missing_request_context"),
            ("not-a-dict", "missing_request_context"),
            ({}, "missing_request_context"),
            ({"requestContext": None}, "missing_request_context"),
            ({"requestContext": {}}, "missing_authorizer"),
            ({"requestContext": {"authorizer": None}}, "missing_authorizer"),
            ({"requestContext": {"authorizer": {}}}, "missing_claims"),
            ({"requestContext": {"authorizer": {"claims": "x"}}}, "missing_claims"),
            ({"requestContext": {"authorizer": {"claims": {}}}}, "missing_tenant_claim"),
            (
                {"requestContext": {"authorizer": {"claims": {"sub": "u"}}}},
                "missing_tenant_claim",
            ),
        ],
    )
    def test_rejected_with_reason(self, event: Any, reason: str) -> None:
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(event)
        assert excinfo.value.reason == reason

    def test_all_failures_share_one_public_message(self) -> None:
        messages = set()
        for event in ({}, make_event({CLAIM: ""}), make_event({CLAIM: "a#b"})):
            with pytest.raises(ForbiddenError) as excinfo:
                get_tenant_context(event)
            messages.add(excinfo.value.public_message)
        assert len(messages) == 1


class TestRejectsBadValues:
    def test_empty(self) -> None:
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(_event_with_tenant(""))
        assert excinfo.value.reason == "empty"

    @pytest.mark.parametrize("value", [" ", "\t", " tenant", "tenant ", "ten ant", "\n"])
    def test_whitespace_is_not_stripped_or_accepted(self, value: str) -> None:
        with pytest.raises(ForbiddenError):
            get_tenant_context(_event_with_tenant(value))

    def test_too_long(self) -> None:
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(_event_with_tenant("a" * (MAX_TENANT_ID_LENGTH + 1)))
        assert excinfo.value.reason == "too_long"

    def test_very_long_value_is_rejected_quickly(self) -> None:
        started = time.perf_counter()
        with pytest.raises(ForbiddenError):
            get_tenant_context(_event_with_tenant("a" * 100_000))
        assert time.perf_counter() - started < 0.5

    @pytest.mark.parametrize("value", [None, 7, 7.5, True, ["tenant-a"], {"id": "tenant-a"}])
    def test_non_string_values(self, value: Any) -> None:
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(_event_with_tenant(value))
        assert excinfo.value.reason == "invalid_type"

    @pytest.mark.parametrize(
        "value",
        [
            "a#b",
            "TENANT#a",
            "a/b",
            "a*",
            "a\x00b",
            "abc\n",  # a trailing newline must not slip past an end anchor
            "-leading-hyphen",
            "Upper",
            "a_b",
            "a.b",
            "аbc",  # Cyrillic a
            "ａbc",  # fullwidth a
            "abcé",
        ],
    )
    def test_malformed(self, value: str) -> None:
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(_event_with_tenant(value))
        assert excinfo.value.reason == "malformed"

    def test_constructing_a_context_validates_too(self) -> None:
        for bad in ("a#b", "", "x" * 65, "Upper"):
            with pytest.raises(ForbiddenError):
                TenantContext(bad)
        with pytest.raises(ForbiddenError):
            TenantContext(7)  # type: ignore[arg-type]

    def test_claim_value_never_leaks_into_errors(self) -> None:
        secret_looking = "Zz9-not-valid-#-marker"
        with pytest.raises(ForbiddenError) as excinfo:
            get_tenant_context(_event_with_tenant(secret_looking))
        assert secret_looking not in str(excinfo.value)
        assert secret_looking not in repr(excinfo.value)
        assert secret_looking not in (excinfo.value.reason or "")
        body = error_response(excinfo.value, make_event())["body"]
        assert secret_looking not in body


class TestTenantComesOnlyFromAuthorizerClaims:
    """Negative cross-tenant tests: request input must never decide the tenant."""

    def test_request_input_cannot_override_the_claim(self) -> None:
        event = make_event(
            {CLAIM: "tenant-a"},
            body='{"tenant_id": "tenant-b", "custom:tenant_id": "tenant-b"}',
            queryStringParameters={"tenant_id": "tenant-b", "custom:tenant_id": "tenant-b"},
            pathParameters={"tenant_id": "tenant-b"},
            headers={"custom:tenant_id": "tenant-b", "X-Tenant-Id": "tenant-b"},
            multiValueHeaders={"X-Tenant-Id": ["tenant-b"]},
            multiValueQueryStringParameters={"tenant_id": ["tenant-b"]},
        )
        assert get_tenant_context(event).tenant_id == "tenant-a"

    def test_request_input_cannot_supply_a_missing_claim(self) -> None:
        event = make_event(
            {},
            body='{"tenant_id": "tenant-b"}',
            queryStringParameters={"tenant_id": "tenant-b"},
            pathParameters={"tenant_id": "tenant-b"},
            headers={"custom:tenant_id": "tenant-b", "X-Tenant-Id": "tenant-b"},
        )
        with pytest.raises(ForbiddenError):
            get_tenant_context(event)

    def test_value_outside_the_claims_map_is_ignored(self) -> None:
        event = make_event({})
        event["requestContext"]["authorizer"][CLAIM] = "tenant-b"
        event["requestContext"]["authorizer"]["tenant_id"] = "tenant-b"
        event["requestContext"][CLAIM] = "tenant-b"
        event[CLAIM] = "tenant-b"
        with pytest.raises(ForbiddenError):
            get_tenant_context(event)

    @pytest.mark.parametrize(
        "claim_name", ["tenant_id", "custom:Tenant_ID", "custom:tenantid", "custom:tenant_id "]
    )
    def test_other_claim_names_are_ignored(self, claim_name: str) -> None:
        with pytest.raises(ForbiddenError):
            get_tenant_context(make_event({claim_name: "tenant-b"}))
