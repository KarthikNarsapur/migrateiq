"""The customer's connected AWS accounts: create, list and delete the records, and ask for a test
or a reading. Other functions do the test and the reading (services/account_reading.py), because
only they may sign in to a customer's account.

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

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import (
    ConflictError,
    InternalError,
    NotFoundError,
    ReadingInProgressError,
    ServiceUnavailableError,
    ValidationError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import MAX_QUERY_LIMIT, STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.limits import take_slot
from migrateiq.services.models import (
    COMPLETED_AT_FORMAT,
    CONNECTION_ATTRIBUTE,
    JSON_TYPE,
    AssessmentStatus,
    assessment_sk,
    upload_prefix,
    utc_now,
)
from migrateiq.services.processing import retention_attributes
from migrateiq.services.work_queue import MAX_DELAY_SECONDS, AccountQueues, WorkQueue

MAX_CONNECTIONS = 10
MAX_LABEL_LENGTH = 64
TESTS_PER_HOUR = 10
READINGS_PER_DAY = 5
UNTESTED = "UNTESTED"
TESTING = "TESTING"
CONNECTED = "CONNECTED"
REFUSED = "REFUSED"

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


def connection_sk(connection_id: str) -> str:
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
        # Of the last test, so nothing is said about it while a new one runs.
        "problem": None if item[STATUS_ATTRIBUTE] == TESTING else item.get("problem"),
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
    repo.put_item(connection_sk(connection_id), item)
    return _public(connection_id, item)


def _existing(repo: TenantRepository, connection_id: str) -> dict[str, Any]:
    item = repo.get_item(connection_sk(connection_id))
    if item is None:
        raise NotFoundError("connection_not_found")
    return item


def request_test(
    *,
    tenant: TenantContext,
    connection_id: str,
    repo: TenantRepository,
    queues: AccountQueues,
    logger: Any,
) -> dict[str, Any]:
    """Queue a test. A repeat while one is running queues another, in case the first was lost."""
    sk = connection_sk(connection_id)
    item = _existing(repo, connection_id)
    slot = take_slot(repo, "TEST", limit=TESTS_PER_HOUR, window_seconds=3600)
    before = item[STATUS_ATTRIBUTE]
    if before != TESTING and not repo.transition_status(sk, expected=before, new=TESTING):
        repo.delete_item(slot)
        raise ConflictError("connection_changed")
    try:
        queues.send_test(tenant, connection_id)
    except Exception as error:
        if before != TESTING:
            repo.transition_status(sk, expected=TESTING, new=before)
        repo.delete_item(slot)
        logger.error("queue_send_failed", error_type=type(error).__name__)
        raise ServiceUnavailableError("queue_unavailable") from None
    return _public(connection_id, {**item, STATUS_ATTRIBUTE: TESTING})


def request_reading(
    *,
    tenant: TenantContext,
    connection_id: str,
    repo: TenantRepository,
    queues: AccountQueues,
    work_queue: WorkQueue,
    settings: Settings,
    logger: Any,
) -> dict[str, Any]:
    """Create the assessment and queue the reading of the account.

    The connection names its last reading, and only one of several calls at once can put its own
    there. So a double click, or a repeat after a lost answer, does not read and charge twice.
    """
    item = _existing(repo, connection_id)
    if item[STATUS_ATTRIBUTE] != CONNECTED:
        raise ConflictError("connection_not_connected")
    last = item.get("last_reading")
    if last is not None:
        running = repo.get_item(assessment_sk(last))
        if running is not None and running.get(STATUS_ATTRIBUTE) == AssessmentStatus.READING:
            raise ReadingInProgressError("reading_in_progress")
    assessment_id = str(uuid.uuid4())
    sk = assessment_sk(assessment_id)
    slot = take_slot(repo, "READ", limit=READINGS_PER_DAY, window_seconds=86_400)
    # First what ends an assessment that waits too long. If this call is cut off later, nothing
    # can stay in READING. Without an assessment the check does nothing.
    try:
        first_check = min(settings.pending_max_age_minutes * 60, MAX_DELAY_SECONDS)
        work_queue.send_expiry_check(tenant, assessment_id, first_check)
    except Exception as error:
        repo.delete_item(slot)
        logger.error("expiry_check_not_queued", error_type=type(error).__name__)
        raise ServiceUnavailableError("queue_unavailable") from None
    repo.put_item(
        sk,
        {
            STATUS_ATTRIBUTE: AssessmentStatus.READING.value,
            CONNECTION_ATTRIBUTE: connection_id,
            "file_name": item["label"],  # what the history shows
            "content_type": JSON_TYPE,
            "upload_key": f"{upload_prefix(tenant.tenant_id, assessment_id)}{uuid.uuid4()}",
            "created_at": utc_now().strftime(COMPLETED_AT_FORMAT),
            **retention_attributes(settings),
        },
    )
    # Only now, so that whoever finds this assessment on the connection also finds it READING.
    if not repo.replace_attribute_if(
        connection_sk(connection_id),
        status=CONNECTED,
        attribute="last_reading",
        expected=last,
        new=assessment_id,
    ):
        repo.delete_item(sk)
        repo.delete_item(slot)
        raise ReadingInProgressError("connection_changed")
    try:
        queues.send_read(tenant, assessment_id)
    except Exception as error:
        repo.delete_item(sk)
        repo.delete_item(slot)
        logger.error("queue_send_failed", error_type=type(error).__name__)
        raise ServiceUnavailableError("queue_unavailable") from None
    return {"assessment_id": assessment_id, "status": AssessmentStatus.READING.value}


def list_connections(repo: TenantRepository) -> dict[str, Any]:
    rows = [_public(item["sk"].removeprefix(_PREFIX), item) for item in _stored(repo)]
    rows.sort(key=lambda row: (row["created_at"], row["connection_id"]), reverse=True)
    return {"connections": rows}


def delete_connection(*, connection_id: str, repo: TenantRepository) -> dict[str, Any]:
    _existing(repo, connection_id)
    repo.delete_item(connection_sk(connection_id))
    return {"connection_id": connection_id, "deleted": True}
