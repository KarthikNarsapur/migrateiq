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
# The attribute that conditional transitions compare and set.
STATUS_ATTRIBUTE = "status"
# The table's DynamoDB TTL attribute: a Number holding Unix epoch seconds. It must equal the
# Terraform `ttl { attribute_name }` of the table; tests/test_table_schema.py enforces it. TTL
# ignores an item whose value has another name, is a string, or is in milliseconds.
TTL_ATTRIBUTE = "expires_at"
PARTITION_PREFIX = "TENANT#"
MAX_SK_LENGTH = 256
MAX_ITEM_ATTRIBUTES = 100
MAX_TRANSITION_ATTRIBUTES = 50
DEFAULT_QUERY_LIMIT = 50
MAX_QUERY_LIMIT = 100
VIOLATION_EVENT = "tenant_isolation_violation"

# The only attributes replace_attribute_if may change. Extend it only by editing this file: the
# method compares and sets a value without a status change, so it must not reach anything that
# decides access, location, retention or state.
REPLACEABLE_ATTRIBUTES = frozenset({"requeued_at", "move", "reading_started_at", "last_reading"})

_RESERVED_ATTRIBUTES = frozenset({PK_ATTRIBUTE.lower(), SK_ATTRIBUTE.lower()})
# Names a transition may set: lower snake case. Status values: upper snake case.
_ATTRIBUTE_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}", re.ASCII)
_STATUS_VALUE = re.compile(r"[A-Z][A-Z0-9_]{1,31}", re.ASCII)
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

    @staticmethod
    def _validate_status(value: object) -> str:
        if not isinstance(value, str) or not _STATUS_VALUE.fullmatch(value):
            raise ValidationError("invalid_status")
        return value

    def _validate_transition_attributes(self, attributes: object) -> None:
        if not isinstance(attributes, Mapping):
            raise ValidationError("attributes_not_a_mapping")
        if len(attributes) > MAX_TRANSITION_ATTRIBUTES:
            raise ValidationError("too_many_attributes")
        for name in attributes:
            if not isinstance(name, str) or not _ATTRIBUTE_NAME.fullmatch(name):
                raise ValidationError("invalid_attribute_name")
            if name in _RESERVED_ATTRIBUTES or name == STATUS_ATTRIBUTE:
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

    def transition_status(
        self,
        sk: str,
        *,
        expected: str,
        new: str,
        attributes: Mapping[str, Any] | None = None,
        unchanged: Mapping[str, Any] | None = None,
    ) -> bool:
        """Move an item from one status to another, only if it is still in `expected`.

        Returns True if this call made the transition and False if the item is missing, belongs
        to nobody in this tenant, or is not in `expected` any more (for example because a retry
        got there first). It never creates an item. The partition key comes from the tenant
        context. Attribute names must be lower snake case and cannot be a key or the status
        attribute; names and values only ever reach DynamoDB as expression placeholders.

        `unchanged` names attributes that must still hold these values too, or nothing is written
        and the answer is False. None also matches an attribute that is not there. Only with it
        may `expected` and `new` be the same status.
        """
        self._validate_sk(sk)
        self._validate_status(expected)
        self._validate_status(new)
        if expected == new and not unchanged:
            raise ValidationError("transition_to_same_status")
        changes: Mapping[str, Any] = {} if attributes is None else attributes
        self._validate_transition_attributes(changes)
        same: Mapping[str, Any] = {} if unchanged is None else unchanged
        self._validate_transition_attributes(same)

        item_key = {PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk}
        names = {"#pk": PK_ATTRIBUTE, "#status": STATUS_ATTRIBUTE}
        values: dict[str, Any] = {":expected": expected, ":new": new}
        assignments = ["#status = :new"]
        for index, (name, value) in enumerate(changes.items()):
            names[f"#a{index}"] = name
            values[f":v{index}"] = value
            assignments.append(f"#a{index} = :v{index}")
        conditions = ["attribute_exists(#pk)", "#status = :expected"]
        for index, (name, value) in enumerate(same.items()):
            names[f"#c{index}"] = name
            values[f":c{index}"] = value
            equal = f"#c{index} = :c{index}"
            conditions.append(
                f"(attribute_not_exists(#c{index}) OR {equal})" if value is None else equal
            )
        try:
            response = self._table.update_item(
                Key=item_key,
                UpdateExpression="SET " + ", ".join(assignments),
                ConditionExpression=" AND ".join(conditions),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        self._assert_owned(response.get("Attributes") or {}, "transition_status")
        return True

    def replace_attribute_if(
        self, sk: str, *, status: str, attribute: str, expected: Any, new: Any
    ) -> bool:
        """Set one attribute only if the item is in `status` and still holds `expected` there.
        None also matches an attribute that is not there.

        Returns False when the condition fails (someone else got there first). It never creates
        an item and never changes the status; the partition key comes from the tenant context.
        """
        self._validate_sk(sk)
        self._validate_status(status)
        if attribute not in REPLACEABLE_ATTRIBUTES:
            raise ValidationError("attribute_not_replaceable")
        self._validate_transition_attributes({attribute: new})
        same = "(attribute_not_exists(#a) OR #a = :old)" if expected is None else "#a = :old"
        try:
            response = self._table.update_item(
                Key={PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk},
                UpdateExpression="SET #a = :new",
                ConditionExpression=f"attribute_exists(#pk) AND #status = :status AND {same}",
                ExpressionAttributeNames={
                    "#pk": PK_ATTRIBUTE,
                    "#status": STATUS_ATTRIBUTE,
                    "#a": attribute,
                },
                ExpressionAttributeValues={":status": status, ":old": expected, ":new": new},
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        self._assert_owned(response.get("Attributes") or {}, "replace_attribute_if")
        return True

    def delete_item(self, sk: str) -> None:
        self._validate_sk(sk)
        self._table.delete_item(Key={PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk})

    def delete_if_status(self, sk: str, *, status: str) -> bool:
        """Delete an item only if it exists in this tenant's partition and is still in `status`.

        Returns True if this call deleted it and False if the item is missing (another tenant's
        item at the same sort key is, by construction, missing here) or has moved on to another
        status, for example because a concurrent request started it. The partition key comes
        from the tenant context; the status reaches DynamoDB only as a placeholder value. The old
        item is returned by DynamoDB and checked to belong to this tenant, so a foreign deletion
        cannot pass unnoticed.
        """
        self._validate_sk(sk)
        self._validate_status(status)
        try:
            response = self._table.delete_item(
                Key={PK_ATTRIBUTE: self._pk, SK_ATTRIBUTE: sk},
                ConditionExpression="attribute_exists(#pk) AND #status = :status",
                ExpressionAttributeNames={"#pk": PK_ATTRIBUTE, "#status": STATUS_ATTRIBUTE},
                ExpressionAttributeValues={":status": status},
                ReturnValues="ALL_OLD",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        self._assert_owned(response.get("Attributes") or {}, "delete_if_status")
        return True
