"""Pre Token Generation trigger: every ID token carries a server-assigned custom:tenant_id.

Security-critical (CLAUDE.md rules 1, 2 and 7): the tenant is derived from the verified `sub`
or kept from an admin-set attribute, never from anything the client sends, and a malformed
event raises so that Cognito issues no token at all.
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from typing import Any

import pytest

from migrateiq.common.auth import MAX_TENANT_ID_LENGTH, validate_tenant_id
from migrateiq.common.cognito_trigger import TENANT_CLAIM, add_tenant_claim
from migrateiq.common.errors import AppError
from migrateiq.handlers.pre_token_generation import handler

SUB = "1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d"
OVERRIDE = (
    "response",
    "claimsAndScopeOverrideDetails",
    "idTokenGeneration",
    "claimsToAddOrOverride",
)


def make_trigger_event(
    attributes: dict[str, Any] | None = None,
    *,
    sub: Any = SUB,
    source: str = "TokenGeneration_Authentication",
    client_metadata: Any = None,
) -> dict[str, Any]:
    user_attributes: dict[str, Any] = {"email": "someone@example.com", "email_verified": "true"}
    if sub is not None:
        user_attributes["sub"] = sub
    user_attributes.update(attributes or {})
    return {
        "version": "2",
        "triggerSource": source,
        "region": "ap-south-1",
        "userPoolId": "ap-south-1_example",
        "userName": SUB,
        "request": {
            "userAttributes": user_attributes,
            "groupConfiguration": {"groupsToOverride": [], "iamRolesToOverride": []},
            "scopes": ["openid", "email"],
            "clientMetadata": client_metadata or {},
        },
        "response": {"claimsAndScopeOverrideDetails": None},
    }


def claims_of(result: dict[str, Any]) -> dict[str, Any]:
    node: Any = result
    for key in OVERRIDE:
        node = node[key]
    return node


class TestDerivedTenant:
    def test_self_sign_up_user_gets_a_tenant_derived_from_sub(self) -> None:
        result = handler(make_trigger_event(), None)
        assert claims_of(result) == {TENANT_CLAIM: f"t-{SUB}"}

    def test_derived_tenant_passes_the_auth_rules(self) -> None:
        tenant = claims_of(add_tenant_claim(make_trigger_event()))[TENANT_CLAIM]
        assert validate_tenant_id(tenant) == tenant
        assert len(tenant) <= MAX_TENANT_ID_LENGTH

    def test_it_is_deterministic_across_sign_ins_and_refreshes(self) -> None:
        first = claims_of(add_tenant_claim(make_trigger_event()))
        again = claims_of(
            add_tenant_claim(make_trigger_event(source="TokenGeneration_RefreshTokens"))
        )
        assert first == again

    def test_different_users_get_different_tenants(self) -> None:
        other = str(uuid.uuid4())
        a = claims_of(add_tenant_claim(make_trigger_event()))
        b = claims_of(add_tenant_claim(make_trigger_event(sub=other)))
        assert a != b

    def test_empty_attribute_counts_as_absent(self) -> None:
        result = add_tenant_claim(make_trigger_event({TENANT_CLAIM: ""}))
        assert claims_of(result) == {TENANT_CLAIM: f"t-{SUB}"}

    def test_the_rest_of_the_event_is_preserved(self) -> None:
        event = make_trigger_event()
        result = add_tenant_claim(copy.deepcopy(event))
        assert result["request"] == event["request"]
        assert result["userPoolId"] == event["userPoolId"]


class TestClientSuppliedValuesAreIgnored:
    @pytest.mark.parametrize(
        "client_metadata",
        [
            {"tenant_id": "victim"},
            {"custom:tenant_id": "victim"},
            {"tenantId": "victim", "sub": "victim"},
        ],
    )
    def test_client_metadata_never_selects_the_tenant(
        self, client_metadata: dict[str, str]
    ) -> None:
        result = add_tenant_claim(make_trigger_event(client_metadata=client_metadata))
        assert claims_of(result) == {TENANT_CLAIM: f"t-{SUB}"}

    def test_other_attributes_and_the_user_name_are_ignored(self) -> None:
        event = make_trigger_event({"custom:tenant_id_x": "victim", "tenant_id": "victim"})
        event["userName"] = "victim"
        assert claims_of(add_tenant_claim(event)) == {TENANT_CLAIM: f"t-{SUB}"}

    def test_the_email_never_influences_the_value(self) -> None:
        a = add_tenant_claim(make_trigger_event({"email": "a@example.com"}))
        b = add_tenant_claim(make_trigger_event({"email": "b@example.com"}))
        assert claims_of(a) == claims_of(b)


class TestExistingAdminTenant:
    def test_a_valid_admin_tenant_is_kept_unchanged(self) -> None:
        result = add_tenant_claim(make_trigger_event({TENANT_CLAIM: "acme-corp"}))
        assert claims_of(result) == {TENANT_CLAIM: "acme-corp"}

    @pytest.mark.parametrize(
        "bad", ["UPPER", "has space", "a#b", "-lead", "a" * (MAX_TENANT_ID_LENGTH + 1), 5, ["x"]]
    )
    def test_an_invalid_existing_tenant_fails_closed(self, bad: Any) -> None:
        with pytest.raises(AppError):
            add_tenant_claim(make_trigger_event({TENANT_CLAIM: bad}))


class TestFailsClosed:
    @pytest.mark.parametrize(
        "sub",
        [None, "", 7, "not-a-uuid", SUB.upper(), SUB + "x", "t-" + SUB, SUB + "\n", "../" + SUB],
    )
    def test_missing_or_malformed_sub_is_rejected(self, sub: Any) -> None:
        with pytest.raises(AppError):
            add_tenant_claim(make_trigger_event(sub=sub))

    @pytest.mark.parametrize(
        "event",
        [
            None,
            "x",
            [],
            {},
            {"triggerSource": "TokenGeneration_Authentication"},
            {"triggerSource": "TokenGeneration_Authentication", "request": {}, "response": {}},
            {
                "triggerSource": "TokenGeneration_Authentication",
                "request": {"userAttributes": "x"},
                "response": {},
            },
            {
                "triggerSource": "TokenGeneration_Authentication",
                "request": {"userAttributes": {"sub": SUB}},
            },
            {
                "triggerSource": "TokenGeneration_Authentication",
                "request": {"userAttributes": {"sub": SUB}},
                "response": "x",
            },
        ],
    )
    def test_malformed_events_raise(self, event: Any) -> None:
        with pytest.raises(AppError):
            add_tenant_claim(event)

    @pytest.mark.parametrize("source", ["", "PostConfirmation_ConfirmSignUp", "Other", None, 3])
    def test_unexpected_trigger_sources_raise(self, source: Any) -> None:
        with pytest.raises(AppError):
            add_tenant_claim(make_trigger_event(source=source))

    def test_the_handler_raises_instead_of_returning_a_token_without_the_claim(self) -> None:
        with pytest.raises(AppError):
            handler(make_trigger_event(sub=None), None)


class TestNoPersonalDataInLogs:
    def test_success_and_failure_log_no_email_sub_or_tenant(
        self, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        handler(make_trigger_event(), None)
        with pytest.raises(AppError):
            handler(make_trigger_event(sub="someone@example.com"), None)
        with pytest.raises(AppError):
            handler(make_trigger_event({TENANT_CLAIM: "BAD VALUE"}), None)
        out = capsys.readouterr()
        text = out.out + out.err + caplog.text
        for secret in (SUB, "someone@example.com", "BAD VALUE", f"t-{SUB}"):
            assert secret not in text
        for line in text.splitlines():
            if line.startswith("{"):
                json.loads(line)


def test_a_stored_tenant_in_the_derived_namespace_must_be_the_users_own() -> None:
    from migrateiq.common import cognito_trigger
    from migrateiq.common.errors import ForbiddenError

    own = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
    other = "ffffffff-4f50-4a6b-8c7d-9e0f1a2b3c4d"

    def event(stored: str) -> dict[str, object]:
        return {
            "triggerSource": "TokenGeneration_Authentication",
            "request": {"userAttributes": {"sub": own, "custom:tenant_id": stored}},
            "response": {},
        }

    result = cognito_trigger.add_tenant_claim(event(f"t-{own}"))
    claims = result["response"]["claimsAndScopeOverrideDetails"]["idTokenGeneration"]
    assert claims["claimsToAddOrOverride"]["custom:tenant_id"] == f"t-{own}"
    with pytest.raises(ForbiddenError):
        cognito_trigger.add_tenant_claim(event(f"t-{other}"))
