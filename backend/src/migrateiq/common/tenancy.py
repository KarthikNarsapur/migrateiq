"""Tenant-scoped repository over a single DynamoDB table.

Every partition key is `TENANT#<tenant_id>`, built from a validated TenantContext. No method
accepts a tenant ID, a partition key or a pagination key from the caller, so request input
cannot select another tenant's data. Every item read back is checked to belong to the caller.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, NoReturn

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import ItemExistsError, TenantIsolationError, ValidationError
from migrateiq.common.logging import get_logger

# The key attribute names of the single table. The Terraform table definition and the test
# fixture must use exactly these names; tests/test_table_schema.py enforces it.
PK_ATTRIBUTE = "pk"
SK_ATTRIBUTE = "sk"
PARTITION_PREFIX = "TENANT#"
MAX_SK_LENGTH = 256
MAX_ITEM_ATTRIBUTES = 100
DEFAULT_QUERY_LIMIT = 50
MAX_QUERY_LIMIT = 100
VIOLATION_EVENT = "tenant_isolation_violation"

_RESERVED_ATTRIBUTES = frozenset({PK_ATTRIBUTE.lower(), SK_ATTRIBUTE.lower()})
# Printable ASCII without spaces or control characters.
_SORT_KEY = re.compile(rf"[\x21-\x7e]{{1,{MAX_SK_LENGTH}}}")
_SORT_KEY_PREFIX = re.compile(rf"[\x21-\x7e]{{0,{MAX_SK_LENGTH}}}")


@dataclass(frozen=True, slots=True)
class QueryPage:
    """One page of results. `next_start_after_sk` is a sort key, never a partition key."""

    items: list[dict[str, Any]]
    next_start_after_sk: str | None


@cache
def _default_logger() -> Any:
    return get_logger("migrateiq-tenancy")


class TenantRepository:
    def __init__(
        self,
        table: Any,
        tenant: TenantContext,
        *,
        logger: Any = None,
        correlation_id: str | None = None,
    ) -> None:
        if not isinstance(tenant, TenantContext):
            raise TypeError("tenant must be a TenantContext obtained from get_tenant_context")
        self._table = table
        self._tenant = tenant
        self._pk = f"{PARTITION_PREFIX}{tenant.tenant_id}"
        self._logger = logger
        self._correlation_id = correlation_id

    # -- validation ---------------------------------------------------------

    @staticmethod
    def _validate_sk(sk: object) -> str:
        if not isinstance(sk, str) or not _SORT_KEY.fullmatch(sk):
            raise ValidationError("invalid_sort_key")
        return sk

    @staticmethod
    def _validate_prefix(prefix: object) -> str:
        if not isinstance(prefix, str) or not _SORT_KEY_PREFIX.fullmatch(prefix):
            raise ValidationError("invalid_sort_key_prefix")
        return prefix

    def _validate_item(self, item: object) -> None:
        if not isinstance(item, Mapping):
            raise ValidationError("item_not_a_mapping")
        if len(item) > MAX_ITEM_ATTRIBUTES:
            raise ValidationError("too_many_attributes")
        for name in item:
            if not isinstance(name, str) or name == "":
                raise ValidationError("invalid_attribute_name")
            if name.lower() in _RESERVED_ATTRIBUTES:
                raise ValidationError("reserved_attribute_name")

    # -- isolation guard ----------------------------------------------------

    def _reject_foreign(self, operation: str) -> NoReturn:
        """Emit the alarmable event, without item content, then fail with a generic error."""
        (self._logger or _default_logger()).error(
            VIOLATION_EVENT,
            tenant_id=self._tenant.tenant_id,
            correlation_id=self._correlation_id or "unknown",
            operation=operation,
        )
        raise TenantIsolationError("foreign_partition_key")

    def _assert_owned(self, record: Mapping[str, Any], operation: str) -> None:
        if record.get(PK_ATTRIBUTE) != self._pk:
            self._reject_foreign(operation)

    @staticmethod
    def _public(item: Mapping[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in item.items() if name != PK_ATTRIBUTE}

    # -- operations ---------------------------------------------------------

    def put_item(self, sk: str, item: Mapping[str, Any], *, overwrite: bool = False) -> None:
        self._validate_sk(sk)
        self._validate_item(item)
        kwargs: dict[str, Any] = {"Item": {**item, PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk}}
        if not overwrite:
            kwargs["ConditionExpression"] = f"attribute_not_exists({PK_ATTRIBUTE})"
        try:
            self._table.put_item(**kwargs)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise ItemExistsError("item_exists") from None
            raise

    def get_item(self, sk: str) -> dict[str, Any] | None:
        self._validate_sk(sk)
        response = self._table.get_item(
            Key={PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk}, ConsistentRead=True
        )
        item = response.get("Item")
        if not item:
            return None
        self._assert_owned(item, "get_item")
        return self._public(item)

    def query(
        self,
        sk_prefix: str = "",
        *,
        limit: int = DEFAULT_QUERY_LIMIT,
        start_after_sk: str | None = None,
    ) -> QueryPage:
        self._validate_prefix(sk_prefix)
        if type(limit) is not int or not 1 <= limit <= MAX_QUERY_LIMIT:
            raise ValidationError("invalid_limit")

        condition = Key(PK_ATTRIBUTE).eq(self._pk)
        if sk_prefix:
            condition = condition & Key(SK_ATTRIBUTE).begins_with(sk_prefix)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": condition,
            "Limit": limit,
            "ConsistentRead": True,
        }
        if start_after_sk is not None:
            self._validate_sk(start_after_sk)
            if not start_after_sk.startswith(sk_prefix):
                raise ValidationError("start_after_sk_outside_prefix")
            kwargs["ExclusiveStartKey"] = {PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: start_after_sk}

        response = self._table.query(**kwargs)
        items = response.get("Items", [])
        for item in items:
            self._assert_owned(item, "query")
        last_key = response.get("LastEvaluatedKey")
        next_token = None
        if last_key:
            self._assert_owned(last_key, "query")
            next_token = last_key.get(SK_ATTRIBUTE)
        return QueryPage(
            items=[self._public(item) for item in items], next_start_after_sk=next_token
        )

    def delete_item(self, sk: str) -> None:
        self._validate_sk(sk)
        self._table.delete_item(Key={PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk})
