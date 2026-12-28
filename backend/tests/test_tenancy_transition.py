"""Conditional status transitions on the tenant-scoped repository."""

from __future__ import annotations

import re
from typing import Any

import pytest
from botocore.exceptions import ClientError

from isolation_checks import GUARD_FAILURES, assert_transition_isolation
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import TenantIsolationError, ValidationError
from migrateiq.common.tenancy import (
    MAX_SK_LENGTH,
    MAX_TRANSITION_ATTRIBUTES,
    PK_ATTRIBUTE,
    SK_ATTRIBUTE,
    STATUS_ATTRIBUTE,
    TenantRepository,
)

SK = "ASSESSMENT#1"


@pytest.fixture
def repo(table: Any, tenant_a: TenantContext) -> TenantRepository:
    repository = TenantRepository(table, tenant_a)
    repository.put_item(SK, {STATUS_ATTRIBUTE: "UPLOAD_PENDING", "file_name": "servers.csv"})
    return repository


class TestTransition:
    def test_moves_the_status_and_sets_attributes(self, repo: TenantRepository) -> None:
        moved = repo.transition_status(
            SK,
            expected="UPLOAD_PENDING",
            new="COMPLETED",
            attributes={"result_key": "results/x.json", "servers": 12},
        )
        assert moved is True
        item = repo.get_item(SK)
        assert item is not None
        assert item[STATUS_ATTRIBUTE] == "COMPLETED"
        assert item["result_key"] == "results/x.json"
        assert item["servers"] == 12
        assert item["file_name"] == "servers.csv"  # untouched attributes survive
        assert item[SK_ATTRIBUTE] == SK

    def test_attributes_are_optional(self, repo: TenantRepository) -> None:
        assert repo.transition_status(SK, expected="UPLOAD_PENDING", new="REJECTED") is True
        assert repo.get_item(SK)[STATUS_ATTRIBUTE] == "REJECTED"  # type: ignore[index]

    def test_a_wrong_expected_status_changes_nothing(self, repo: TenantRepository) -> None:
        moved = repo.transition_status(
            SK, expected="COMPLETED", new="REJECTED", attributes={"result_key": "x"}
        )
        assert moved is False
        item = repo.get_item(SK)
        assert item is not None
        assert item[STATUS_ATTRIBUTE] == "UPLOAD_PENDING"
        assert "result_key" not in item

    def test_only_one_of_two_racing_transitions_wins(self, repo: TenantRepository) -> None:
        first = repo.transition_status(
            SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={"result_key": "one"}
        )
        second = repo.transition_status(
            SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={"result_key": "two"}
        )
        assert (first, second) == (True, False)
        assert repo.get_item(SK)["result_key"] == "one"  # type: ignore[index]

    def test_a_missing_item_is_never_created(self, repo: TenantRepository, table: Any) -> None:
        before = len(table.scan()["Items"])
        moved = repo.transition_status(
            "ASSESSMENT#missing", expected="UPLOAD_PENDING", new="COMPLETED"
        )
        assert moved is False
        assert len(table.scan()["Items"]) == before
        assert repo.get_item("ASSESSMENT#missing") is None

    def test_other_dynamodb_errors_are_not_swallowed(self, tenant_a: TenantContext) -> None:
        class Throttled:
            def update_item(self, **_: Any) -> None:
                raise ClientError(
                    {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                    "UpdateItem",
                )

        with pytest.raises(ClientError):
            TenantRepository(Throttled(), tenant_a).transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED"
            )


class TestRequestShape:
    """The request is built from the context and placeholders only."""

    def test_the_key_comes_from_the_context_and_values_are_placeholders(
        self, table: Any, tenant_a: TenantContext
    ) -> None:
        calls: list[dict[str, Any]] = []
        real_update = table.update_item

        def spy(**kwargs: Any) -> Any:
            calls.append(kwargs)
            return real_update(**kwargs)

        table.update_item = spy
        repository = TenantRepository(table, tenant_a)
        repository.put_item(SK, {STATUS_ATTRIBUTE: "UPLOAD_PENDING"})
        repository.transition_status(
            SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={"result_key": "k"}
        )
        (call,) = calls
        assert call["Key"] == {PK_ATTRIBUTE: "TENANT#tenant-a", SK_ATTRIBUTE: SK}
        assert re.fullmatch(r"SET #status = :new(, #a\d+ = :v\d+)*", call["UpdateExpression"])
        assert "attribute_exists(#pk)" in call["ConditionExpression"]
        assert "#status = :expected" in call["ConditionExpression"]
        for text in (call["UpdateExpression"], call["ConditionExpression"]):
            for literal in ("result_key", "COMPLETED", "UPLOAD_PENDING", SK, "tenant-a"):
                assert literal not in text

    def test_values_that_look_like_expressions_are_stored_as_data(
        self, repo: TenantRepository
    ) -> None:
        hostile = "x; REMOVE #status, sk"
        repo.transition_status(
            SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={"note": hostile}
        )
        item = repo.get_item(SK)
        assert item is not None
        assert item["note"] == hostile
        assert item[STATUS_ATTRIBUTE] == "COMPLETED"


class TestValidation:
    @pytest.mark.parametrize(
        "sk", ["", "x" * (MAX_SK_LENGTH + 1), "has space", "tab\there", "é", 7, None]
    )
    def test_bad_sort_keys(self, repo: TenantRepository, sk: Any) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(sk, expected="UPLOAD_PENDING", new="COMPLETED")

    @pytest.mark.parametrize(
        "status",
        [
            "",
            "pending",
            "Pending",
            "A",
            "X" * 33,
            "PEND ING",
            "PENDING#",
            "PENDING\n",
            "-PENDING",
            "1PENDING",
            "PEN-DING",
            "PENDING; DROP",
            "ÉTAT",
            7,
            None,
            b"PENDING",
            ["PENDING"],
        ],
    )
    def test_bad_status_values(self, repo: TenantRepository, status: Any) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(SK, expected=status, new="COMPLETED")
        with pytest.raises(ValidationError):
            repo.transition_status(SK, expected="UPLOAD_PENDING", new=status)
        assert repo.get_item(SK)[STATUS_ATTRIBUTE] == "UPLOAD_PENDING"  # type: ignore[index]

    def test_a_transition_to_the_same_status_is_refused(self, repo: TenantRepository) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(SK, expected="UPLOAD_PENDING", new="UPLOAD_PENDING")

    @pytest.mark.parametrize("name", ["result_key", "updated_at", "a", "a1_b2", "x" * 64])
    def test_valid_attribute_names(self, repo: TenantRepository, name: str) -> None:
        assert repo.transition_status(
            SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={name: "v"}
        )

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "Result",
            "RESULT",
            "1abc",
            "_abc",
            "a-b",
            "a b",
            "a.b",
            "a#b",
            "a:b",
            "a\n",
            "x" * 65,
            "#status",
            ":v0",
            "a0 = :x",
            "a, b",
            "é",
            7,
            None,
            ("a",),
        ],
    )
    def test_invalid_attribute_names(self, repo: TenantRepository, name: Any) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={name: "v"}
            )
        assert repo.get_item(SK)[STATUS_ATTRIBUTE] == "UPLOAD_PENDING"  # type: ignore[index]

    @pytest.mark.parametrize("name", [PK_ATTRIBUTE, SK_ATTRIBUTE, STATUS_ATTRIBUTE])
    def test_key_and_status_attributes_cannot_be_set_through_attributes(
        self, repo: TenantRepository, name: str
    ) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes={name: "x"}
            )

    def test_the_number_of_attributes_is_capped(self, repo: TenantRepository) -> None:
        ok = {f"a{n}": n for n in range(MAX_TRANSITION_ATTRIBUTES)}
        too_many = {f"a{n}": n for n in range(MAX_TRANSITION_ATTRIBUTES + 1)}
        with pytest.raises(ValidationError):
            repo.transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes=too_many
            )
        assert repo.get_item(SK)[STATUS_ATTRIBUTE] == "UPLOAD_PENDING"  # type: ignore[index]
        assert repo.transition_status(SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes=ok)

    @pytest.mark.parametrize("attributes", [["a"], "a", 7, (("a", 1),)])
    def test_attributes_must_be_a_mapping(self, repo: TenantRepository, attributes: Any) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED", attributes=attributes
            )


class ForeignAttributesTable:
    """A table that answers an update with another tenant's item, as a buggy key would."""

    def update_item(self, **_: Any) -> dict[str, Any]:
        return {
            "Attributes": {
                PK_ATTRIBUTE: "TENANT#tenant-b",
                SK_ATTRIBUTE: SK,
                STATUS_ATTRIBUTE: "COMPLETED",
                "secret": "b-confidential-content",
            }
        }


class NoAttributesTable:
    def update_item(self, **_: Any) -> dict[str, Any]:
        return {}


class TestCrossTenant:
    def test_a_transition_cannot_cross_tenants(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        assert_transition_isolation(
            TenantRepository(table, tenant_a), TenantRepository(table, tenant_b), table
        )

    def test_a_foreign_answer_is_refused_and_logged_without_content(
        self, tenant_a: TenantContext, log_capture: Any
    ) -> None:
        repository = TenantRepository(
            ForeignAttributesTable(), tenant_a, logger=log_capture.logger, correlation_id="corr-1"
        )
        with pytest.raises(TenantIsolationError):
            repository.transition_status(SK, expected="UPLOAD_PENDING", new="COMPLETED")
        (event,) = [r for r in log_capture.records if r["message"] == "tenant_isolation_violation"]
        assert event["operation"] == "transition_status"
        assert event["tenant_id"] == "tenant-a"
        assert "b-confidential-content" not in log_capture.text
        assert "tenant-b" not in log_capture.text

    def test_an_answer_without_the_partition_key_fails_closed(
        self, tenant_a: TenantContext
    ) -> None:
        with pytest.raises(TenantIsolationError):
            TenantRepository(NoAttributesTable(), tenant_a).transition_status(
                SK, expected="UPLOAD_PENDING", new="COMPLETED"
            )


class WeakSharedPartition(TenantRepository):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pk = "TENANT#shared"


class WeakNoAttributeValidation(TenantRepository):
    def _validate_transition_attributes(self, *_: Any, **__: Any) -> None:
        return None


class WeakNoOwnershipCheck(TenantRepository):
    def _assert_owned(self, *_: Any, **__: Any) -> None:
        return None


class TestGuardRemovalIsDetected:
    def test_a_shared_partition_is_caught(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        with pytest.raises(GUARD_FAILURES):
            assert_transition_isolation(
                WeakSharedPartition(table, tenant_a), WeakSharedPartition(table, tenant_b), table
            )

    def test_missing_attribute_validation_is_caught(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        with pytest.raises(GUARD_FAILURES):
            assert_transition_isolation(
                WeakNoAttributeValidation(table, tenant_a),
                WeakNoAttributeValidation(table, tenant_b),
                table,
            )

    def test_a_missing_ownership_check_lets_a_foreign_answer_through(
        self, tenant_a: TenantContext
    ) -> None:
        weakened = WeakNoOwnershipCheck(ForeignAttributesTable(), tenant_a)
        with pytest.raises(GUARD_FAILURES):
            # The real repository raises TenantIsolationError here; the weakened one returns.
            result = weakened.transition_status(SK, expected="UPLOAD_PENDING", new="COMPLETED")
            pytest.fail(f"foreign answer was accepted (returned {result})")

    def test_the_real_repository_passes_the_same_checks(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        assert_transition_isolation(
            TenantRepository(table, tenant_a), TenantRepository(table, tenant_b), table
        )


class TestUnchanged:
    def test_writes_only_while_the_named_attributes_hold_these_values(
        self, table: Any, repo: TenantRepository, tenant_b: TenantContext
    ) -> None:
        same = {"expected": "UPLOAD_PENDING", "new": "UPLOAD_PENDING"}
        first = {"file_name": "servers.csv", "note": None}  # None: it is not there
        assert repo.transition_status(SK, **same, attributes={"note": "a"}, unchanged=first)
        assert not repo.transition_status(SK, **same, attributes={"note": "b"}, unchanged=first)
        assert not repo.transition_status(
            SK, expected="UPLOAD_PENDING", new="QUEUED", unchanged={"note": "b"}
        )
        other = TenantRepository(table, tenant_b)
        assert not other.transition_status(SK, **same, unchanged={"note": None})
        stored = repo.get_item(SK)
        assert stored is not None
        assert (stored["note"], stored[STATUS_ATTRIBUTE]) == ("a", "UPLOAD_PENDING")
        assert table.scan()["Count"] == 1

    @pytest.mark.parametrize("name", ["pk", "sk", "status", "Bad-Name", ""])
    def test_refuses_key_status_and_odd_names(self, repo: TenantRepository, name: str) -> None:
        with pytest.raises(ValidationError):
            repo.transition_status(
                SK, expected="UPLOAD_PENDING", new="QUEUED", unchanged={name: "a"}
            )


class TestReplaceAttributeIf:
    def test_changes_only_when_status_and_value_match(self, repo: TenantRepository) -> None:
        repo.transition_status(SK, expected="UPLOAD_PENDING", new="QUEUED",
                               attributes={"requeued_at": "t0"})  # fmt: skip
        args = {"status": "QUEUED", "attribute": "requeued_at"}
        assert repo.replace_attribute_if(SK, **args, expected="t0", new="t1") is True
        assert repo.replace_attribute_if(SK, **args, expected="t0", new="t2") is False
        assert repo.replace_attribute_if(SK, status="COMPLETED", attribute="requeued_at",
                                         expected="t1", new="t3") is False  # fmt: skip
        stored = repo.get_item(SK)
        assert stored is not None
        assert stored["requeued_at"] == "t1" and stored[STATUS_ATTRIBUTE] == "QUEUED"

    def test_expecting_none_also_matches_an_attribute_that_is_not_there(
        self, table: Any, repo: TenantRepository, tenant_b: TenantContext
    ) -> None:
        args = {"status": "UPLOAD_PENDING", "attribute": "move", "expected": None}
        other = TenantRepository(table, tenant_b)
        assert other.replace_attribute_if(SK, **args, new={"n": 0}) is False
        assert table.scan()["Count"] == 1
        assert repo.replace_attribute_if(SK, **args, new=None) is True
        assert repo.replace_attribute_if(SK, **args, new={"n": 1}) is True
        assert repo.replace_attribute_if(SK, **args, new={"n": 2}) is False
        stored = repo.get_item(SK)
        assert stored is not None and stored["move"] == {"n": 1}

    def test_never_creates_an_item_and_never_crosses_tenants(
        self, table: Any, repo: TenantRepository, tenant_b: TenantContext
    ) -> None:
        other = TenantRepository(table, tenant_b)
        assert other.replace_attribute_if(
            SK, status="UPLOAD_PENDING", attribute="requeued_at", expected="a", new="x"
        ) is False  # fmt: skip
        assert other.replace_attribute_if(
            "ASSESSMENT#none", status="QUEUED", attribute="requeued_at", expected="x", new="y"
        ) is False  # fmt: skip
        assert table.scan()["Count"] == 1
        mine = repo.get_item(SK)
        assert mine is not None and mine["file_name"] == "servers.csv"

    @pytest.mark.parametrize(
        "attribute",
        [
            "pk",
            "sk",
            "status",
            "ttl",
            "expires_at",
            "upload_key",
            "queued_at",
            "result_key",
            "Bad-Name",
            "",
        ],
    )
    def test_refuses_key_status_and_odd_attribute_names(
        self, repo: TenantRepository, attribute: str
    ) -> None:
        with pytest.raises(ValidationError):
            repo.replace_attribute_if(
                SK, status="UPLOAD_PENDING", attribute=attribute, expected="a", new="b"
            )
