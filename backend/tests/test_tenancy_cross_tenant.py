"""Negative cross-tenant tests.

These must fail if the tenant guard is removed. test_guard_removal_is_detected proves it by
running the same checks against deliberately weakened repositories.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from isolation_checks import (
    GUARD_FAILURES,
    assert_foreign_items_rejected,
    assert_tenant_isolation,
)
from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import TenantIsolationError, ValidationError
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE, TenantRepository

FOREIGN_PK = "TENANT#tenant-b"
FOREIGN_SECRET = "b-confidential-content"


class ForeignItemTable:
    """A table that wrongly returns another tenant's item, as a buggy query or key would."""

    def get_item(self, **_: Any) -> dict[str, Any]:
        return {"Item": {PK_ATTRIBUTE: FOREIGN_PK, SK_ATTRIBUTE: "ITEM#x", "note": FOREIGN_SECRET}}

    def query(self, **_: Any) -> dict[str, Any]:
        return {
            "Items": [{PK_ATTRIBUTE: FOREIGN_PK, SK_ATTRIBUTE: "ITEM#x", "note": FOREIGN_SECRET}],
            "Count": 1,
        }


class ForeignLastKeyTable:
    """A query whose pagination key points into another tenant's partition."""

    def query(self, **_: Any) -> dict[str, Any]:
        return {
            "Items": [{PK_ATTRIBUTE: "TENANT#tenant-a", SK_ATTRIBUTE: "ITEM#1", "note": "own"}],
            "LastEvaluatedKey": {PK_ATTRIBUTE: FOREIGN_PK, SK_ATTRIBUTE: "ITEM#9"},
        }


class TestIsolationAgainstTheRealRepository:
    def test_tenant_a_cannot_touch_tenant_b(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        assert_tenant_isolation(
            TenantRepository(table, tenant_a), TenantRepository(table, tenant_b), table
        )

    def test_a_sort_key_naming_another_tenant_does_not_change_the_partition(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        repo_a = TenantRepository(table, tenant_a)
        repo_b = TenantRepository(table, tenant_b)
        repo_b.put_item("SECRET#1", {"v": "b"})
        repo_a.put_item("TENANT#tenant-b#SECRET#1", {"v": "a"})
        b_item = repo_b.get_item("SECRET#1")
        assert b_item is not None
        assert b_item["v"] == "b"

    def test_attributes_cannot_carry_another_partition_key(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        repo_a = TenantRepository(table, tenant_a)
        repo_b = TenantRepository(table, tenant_b)
        repo_b.put_item("ITEM#1", {"v": "b"})
        with pytest.raises(ValidationError):
            repo_a.put_item("ITEM#1", {PK_ATTRIBUTE: FOREIGN_PK, "v": "evil"}, overwrite=True)
        b_item = repo_b.get_item("ITEM#1")
        assert b_item is not None
        assert b_item["v"] == "b"

    def test_pagination_cannot_step_into_another_partition(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        repo_a = TenantRepository(table, tenant_a)
        repo_b = TenantRepository(table, tenant_b)
        repo_a.put_item("ITEM#1", {"owner": "a"})
        repo_b.put_item("ITEM#2", {"owner": "b"})
        repo_b.put_item("ITEM#3", {"owner": "b"})
        page = repo_a.query("ITEM#", start_after_sk="ITEM#2")
        assert page.items == []
        assert FOREIGN_SECRET not in json.dumps(page.items)


class TestOwnershipAssertion:
    """Defence in depth: even if a read returns a foreign item, it is never handed back."""

    def test_foreign_items_are_rejected(self, tenant_a: TenantContext) -> None:
        assert_foreign_items_rejected(TenantRepository(ForeignItemTable(), tenant_a))

    def test_the_error_is_a_tenant_isolation_error(self, tenant_a: TenantContext) -> None:
        repo = TenantRepository(ForeignItemTable(), tenant_a)
        with pytest.raises(TenantIsolationError):
            repo.get_item("ITEM#x")
        with pytest.raises(TenantIsolationError):
            repo.query("ITEM#")

    def test_a_foreign_pagination_key_is_rejected(self, tenant_a: TenantContext) -> None:
        repo = TenantRepository(ForeignLastKeyTable(), tenant_a)
        with pytest.raises(TenantIsolationError):
            repo.query("ITEM#")

    def test_nothing_foreign_reaches_the_caller(self, tenant_a: TenantContext) -> None:
        repo = TenantRepository(ForeignItemTable(), tenant_a)
        result: Any = None
        with pytest.raises(TenantIsolationError):
            result = repo.get_item("ITEM#x")
        assert result is None


class TestViolationLogEvent:
    """A metric filter alarms on the message tenant_isolation_violation."""

    @pytest.mark.parametrize("operation", ["get_item", "query"])
    def test_event_fires_with_tenant_and_correlation_ids(
        self, tenant_a: TenantContext, log_capture: Any, operation: str
    ) -> None:
        repo = TenantRepository(
            ForeignItemTable(),
            tenant_a,
            logger=log_capture.logger,
            correlation_id="corr-12345678",
        )
        with pytest.raises(TenantIsolationError):
            if operation == "get_item":
                repo.get_item("ITEM#x")
            else:
                repo.query("ITEM#")
        events = [r for r in log_capture.records if r["message"] == "tenant_isolation_violation"]
        assert len(events) == 1
        event = events[0]
        assert event["level"] == "ERROR"
        assert event["tenant_id"] == "tenant-a"
        assert event["correlation_id"] == "corr-12345678"
        assert event["operation"] == operation

    def test_event_contains_no_item_content_and_no_foreign_identifiers(
        self, tenant_a: TenantContext, log_capture: Any
    ) -> None:
        repo = TenantRepository(
            ForeignItemTable(), tenant_a, logger=log_capture.logger, correlation_id="corr-1"
        )
        with pytest.raises(TenantIsolationError):
            repo.get_item("ITEM#x")
        assert FOREIGN_SECRET not in log_capture.text
        assert "tenant-b" not in log_capture.text
        assert "ITEM#x" not in log_capture.text

    def test_event_fires_for_a_foreign_pagination_key(
        self, tenant_a: TenantContext, log_capture: Any
    ) -> None:
        repo = TenantRepository(ForeignLastKeyTable(), tenant_a, logger=log_capture.logger)
        with pytest.raises(TenantIsolationError):
            repo.query("ITEM#")
        events = [r for r in log_capture.records if r["message"] == "tenant_isolation_violation"]
        assert len(events) == 1
        assert "tenant-b" not in log_capture.text

    def test_event_does_not_fire_for_normal_use(
        self, table: Any, tenant_a: TenantContext, log_capture: Any
    ) -> None:
        repo = TenantRepository(table, tenant_a, logger=log_capture.logger)
        repo.put_item("ITEM#1", {"v": 1})
        repo.get_item("ITEM#1")
        repo.query("ITEM#")
        assert "tenant_isolation_violation" not in log_capture.text


# ---------------------------------------------------------------------------
# Guard removal: the checks above must notice when a guard is missing.
# ---------------------------------------------------------------------------


class SharedPartitionRepository(TenantRepository):
    """Weakened: every tenant uses the same partition, so the tenant prefix guard is gone."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pk = "TENANT#shared"


class NoOwnershipCheckRepository(TenantRepository):
    """Weakened: the ownership assertion on returned items is removed."""

    def _assert_owned(self, *_: Any, **__: Any) -> None:
        return None


class NoReservedNameCheckRepository(TenantRepository):
    """Weakened: attributes named pk or sk are no longer rejected."""

    def _validate_item(self, *_: Any, **__: Any) -> None:
        return None


class TestGuardRemovalIsDetected:
    def test_shared_partition_is_caught(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        with pytest.raises(GUARD_FAILURES):
            assert_tenant_isolation(
                SharedPartitionRepository(table, tenant_a),
                SharedPartitionRepository(table, tenant_b),
                table,
            )

    def test_missing_reserved_name_check_is_caught(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        with pytest.raises(GUARD_FAILURES):
            assert_tenant_isolation(
                NoReservedNameCheckRepository(table, tenant_a),
                NoReservedNameCheckRepository(table, tenant_b),
                table,
            )

    def test_missing_ownership_check_is_caught(self, tenant_a: TenantContext) -> None:
        weakened = NoOwnershipCheckRepository(ForeignItemTable(), tenant_a)
        with pytest.raises(GUARD_FAILURES):
            assert_foreign_items_rejected(weakened)

    def test_the_real_repository_passes_the_same_checks(
        self, table: Any, tenant_a: TenantContext, tenant_b: TenantContext
    ) -> None:
        assert_tenant_isolation(
            TenantRepository(table, tenant_a), TenantRepository(table, tenant_b), table
        )
        assert_foreign_items_rejected(TenantRepository(ForeignItemTable(), tenant_a))
