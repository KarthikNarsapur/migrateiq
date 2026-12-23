"""The customer's connected AWS accounts: create, list and delete the records.

A record holds the account ID, a label and the external ID. We make the external ID here, never
the customer: the customer's role trusts us only with that value, so nobody can point us at an
account whose owner did not set up this very connection (docs/aws-connect-design.md). It is not
a secret for the customer, who needs it to create the role, but it never goes to the logs.

What a caller can learn: 404 for an unknown connection and for another tenant's, because both are
the same lookup in the caller's own partition. Another tenant that has the same account is never
mentioned.

The limits are checked before the write and not in one transaction. Two calls at the same moment
can go over the limit, or store an account twice. That costs nothing and opens nothing, and the
list still shows every one.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from migrateiq.common.errors import ConflictError, InternalError, NotFoundError, ValidationError
from migrateiq.common.tenancy import MAX_QUERY_LIMIT, STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.models import COMPLETED_AT_FORMAT, utc_now

MAX_CONNECTIONS = 10
MAX_LABEL_LENGTH = 64
UNTESTED = "UNTESTED"

_PREFIX = "CONNECTION#"
_FIELDS = frozenset({"account_id", "label"})
_ACCOUNT_ID = re.compile(r"[0-9]{12}", re.ASCII)
_FORMULA_PREFIX = "=+-@"


@dataclass(frozen=True, slots=True)
class ConnectionRequest:
    account_id: str
    label: str


def _label(value: object) -> str:
    if not isinstance(value, str) or len(value) > MAX_LABEL_LENGTH:
        raise ValidationError("invalid_label")
    label = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(label) <= MAX_LABEL_LENGTH or label[0] in _FORMULA_PREFIX:
        raise ValidationError("invalid_label")
    # Control, format, private and unassigned characters, and line or paragraph separators.
    if any(unicodedata.category(ch)[0] == "C" for ch in label) or not label.isprintable():
        raise ValidationError("invalid_label")
    return label


def validate_connection_request(body: Mapping[str, object]) -> ConnectionRequest:
    if set(body) != _FIELDS:
        raise ValidationError("unexpected_or_missing_fields")
    account_id = body["account_id"]
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise ValidationError("invalid_account_id")
    return ConnectionRequest(account_id, _label(body["label"]))


def _connection_sk(connection_id: str) -> str:
    return f"{_PREFIX}{connection_id}"


def _stored(repo: TenantRepository) -> list[dict[str, Any]]:
    page = repo.query(_PREFIX, limit=MAX_QUERY_LIMIT)
    if page.next_start_after_sk is not None:  # far over the limit: never answer with a part
        raise InternalError("too_many_connections_stored")
    return page.items


def _public(connection_id: str, item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "connection_id": connection_id,
        "external_id": item["external_id"],
        "label": item["label"],
        "account_last4": item["account_id"][-4:],
        "status": item[STATUS_ATTRIBUTE],
        "created_at": item["created_at"],
        "tested_at": item.get("tested_at"),
    }


def create_connection(
    *, request: ConnectionRequest, own_account: str, repo: TenantRepository
) -> dict[str, Any]:
    if request.account_id == own_account:
        raise ValidationError("own_account")
    stored = _stored(repo)
    if len(stored) >= MAX_CONNECTIONS:
        raise ConflictError("too_many_connections")
    if any(item["account_id"] == request.account_id for item in stored):
        raise ConflictError("account_already_connected")
    connection_id = str(uuid.uuid4())
    item = {
        STATUS_ATTRIBUTE: UNTESTED,
        "account_id": request.account_id,
        "external_id": str(uuid.uuid4()),  # 122 random bits from the system's secure source
        "label": request.label,
        "created_at": utc_now().strftime(COMPLETED_AT_FORMAT),
    }
    repo.put_item(_connection_sk(connection_id), item)
    return _public(connection_id, item)


def list_connections(repo: TenantRepository) -> dict[str, Any]:
    rows = [_public(item["sk"].removeprefix(_PREFIX), item) for item in _stored(repo)]
    rows.sort(key=lambda row: (row["created_at"], row["connection_id"]), reverse=True)
    return {"connections": rows}


def delete_connection(*, connection_id: str, repo: TenantRepository) -> dict[str, Any]:
    sk = _connection_sk(connection_id)
    if repo.get_item(sk) is None:
        raise NotFoundError("connection_not_found")
    repo.delete_item(sk)
    return {"connection_id": connection_id, "deleted": True}
