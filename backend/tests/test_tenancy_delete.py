"""TenantRepository.delete_if_status: conditional, tenant-scoped delete (FTR gap G-DATA-6)."""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError

from isolation_checks import GUARD_FAILURES, assert_delete_isolation
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import TenantIsolationError, ValidationError
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE, STATUS_ATTRIBUTE, TenantRepository

SK = "ASSESSMENT#1"


@pytest.fixture
def repo(table: Any, tenant_a: TenantContext) -> TenantRepository:
    return TenantRepository(table, tenant_a)


class TestDeleteIfStatus:
    def test_deletes_an_item_in_the_expected_status(self, repo: TenantRepository) -> None:
        repo.put_item(SK, {STATUS_ATTRIBUTE: "COMPLETED"})
        assert repo.delete_if_status(SK, status="COMPLETED") is True
        assert repo.get_item(SK) is None

    def test_a_different_status_deletes_nothing(self, repo: TenantRepository) -> None:
        repo.put_item(SK, {STATUS_ATTRIBUTE: "QUEUED"})
        assert repo.delete_if_status(SK, status="COMPLETED") is False
        assert repo.get_item(SK) is not None

    def test_a_missing_item_is_false(self, repo: TenantRepository) -> None:
        assert repo.delete_if_status(SK, status="COMPLETED") is False

    def test_the_key_comes_from_the_context_and_the_status_is_a_placeholder(
        self, table: Any, tenant_a: TenantContext
    ) -> None:
        seen: dict[str, Any] = {}

        class Spy:
            def delete_item(self, **kwargs: Any) -> dict[str, Any]:
                seen.update(kwargs)
                return {"Attributes": {PK_ATTRIBUTE: "TENANT#tenant-a", SK_ATTRIBUTE: SK}}

        TenantRepository(Spy(), tenant_a).delete_if_status(SK, status="COMPLETED")
        assert seen["Key"] == {PK_ATTRIBUTE: "TENANT#tenant-a", SK_ATTRIBUTE: SK}
        assert seen["ExpressionAttributeValues"] == {":status": "COMPLETED"}
        assert "COMPLETED" not in seen["ConditionExpression"]
        assert "attribute_exists(#pk)" in seen["ConditionExpression"]
        assert seen["ReturnValues"] == "ALL_OLD"

    @pytest.mark.parametrize("sk", ["", "has space", "x" * 257, None, 1])
    def test_bad_sort_keys(self, repo: TenantRepository, sk: Any) -> None:
        with pytest.raises(ValidationError):
            repo.delete_if_status(sk, status="COMPLETED")

    @pytest.mark.parametrize("status", ["", "completed", "A OR 1=1", None, 3])
    def test_bad_statuses(self, repo: TenantRepository, status: Any) -> None:
        with pytest.raises(ValidationError):
            repo.delete_if_status(SK, status=status)

    def test_other_dynamodb_errors_are_not_swallowed(self, tenant_a: TenantContext) -> None:
        class Throttled:
            def delete_item(self, **_: Any) -> None:
                raise ClientError({"Error": {"Code": "ThrottlingException"}}, "DeleteItem")

        with pytest.raises(ClientError):
            TenantRepository(Throttled(), tenant_a).delete_if_status(SK, status="COMPLETED")


class ForeignOldItemTable:
    """A table whose delete reports removing another tenant's item, as a buggy key would."""

    def delete_item(self, **_: Any) -> dict[str, Any]:
        return {"Attributes": {PK_ATTRIBUTE: "TENANT#tenant-b", SK_ATTRIBUTE: SK, "x": "b-secret"}}


class TestCrossTenant:
    def test_a_delete_cannot_cross_tenants(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        assert_delete_isolation(
            TenantRepository(table, tenant_a), TenantRepository(table, tenant_b), table
        )

    def test_a_foreign_old_item_is_reported_and_logged_without_content(
        self, tenant_a: TenantContext, log_capture: Any
    ) -> None:
        repository = TenantRepository(
            ForeignOldItemTable(), tenant_a, logger=log_capture.logger, correlation_id="corr-1"
        )
        with pytest.raises(TenantIsolationError):
            repository.delete_if_status(SK, status="COMPLETED")
        (event,) = [r for r in log_capture.records if r["message"] == "tenant_isolation_violation"]
        assert event["operation"] == "delete_if_status"
        assert "b-secret" not in log_capture.text
        assert "tenant-b" not in log_capture.text


class WeakSharedPartition(TenantRepository):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pk = "TENANT#shared"


class WeakNoOwnershipCheck(TenantRepository):
    def _assert_owned(self, *_: Any, **__: Any) -> None:
        return None


class TestGuardRemovalIsDetected:
    def test_a_shared_partition_is_caught(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        with pytest.raises(GUARD_FAILURES):
            assert_delete_isolation(
                WeakSharedPartition(table, tenant_a), WeakSharedPartition(table, tenant_b), table
            )

    def test_a_missing_ownership_check_lets_a_foreign_answer_through(
        self, tenant_a: TenantContext
    ) -> None:
        weakened = WeakNoOwnershipCheck(ForeignOldItemTable(), tenant_a)
        with pytest.raises(GUARD_FAILURES):
            result = weakened.delete_if_status(SK, status="COMPLETED")
            pytest.fail(f"foreign answer was accepted (returned {result})")
