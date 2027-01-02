"""The customer's connected AWS accounts and Azure directories: create, list and delete the
records, and ask for a test or a reading. Other functions do the test and the reading
(services/account_reading.py for AWS), because only they may sign in to a customer's account.

A record holds the account ID, a label and the external ID. We make the external ID here, never
the customer: the customer's role trusts us only with that value, so nobody can point us at an
account whose owner did not set up this very connection (docs/aws-connect-design.md). It is not
a secret for the customer, who needs it to create the role, but it never goes to the logs.

An Azure record has the attribute `kind`; a record without it is AWS. It has no account ID, but the
IDs of the customer's directory and application, which come with a test
(docs/azure-connect-design.md, "The contract"). They can be replaced until a test succeeded once.
Every write of a test, its request and its result, is conditional on the IDs that the writer saw.
So a result never counts for other IDs than the tested ones, and IDs never change after a success.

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
    AzureNotAvailableError,
    ConflictError,
    IdsFixedError,
    IdsMissingError,
    InternalError,
    InvalidIdsError,
    NotFoundError,
    ReadingInProgressError,
    ServiceUnavailableError,
    TooManyConnectionsError,
    ValidationError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import MAX_QUERY_LIMIT, STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.limits import take_slot
from migrateiq.services.models import (
    COMPLETED_AT_FORMAT,
    CONNECTION_ATTRIBUTE,
    JSON_TYPE,
    SOURCE_ATTRIBUTE,
    SOURCE_AZURE,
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

KIND = "kind"
AZURE = "azure"
# What a test of an Azure connection can find. All but the last are for the customer to correct.
AZURE_PROBLEMS = {
    "azure_refused": REFUSED,
    "no_subscriptions": REFUSED,
    "account_too_large": REFUSED,  # more subscriptions than one reading takes
    "try_again": UNTESTED,
}

_PREFIX = "CONNECTION#"
_FIELDS = frozenset({"account_id", "label"})
_AZURE_FIELDS = frozenset({KIND, "label"})
_AZURE_IDS = ("directory_id", "application_id")
# When a test last succeeded. While it is not there, the IDs can be replaced.
_CONNECTED_AT = "connected_at"
_GUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII | re.IGNORECASE)
_ZERO_GUID = str(uuid.UUID(int=0))
_ACCOUNT_ID = re.compile(r"[0-9]{12}", re.ASCII)
_FORMULA_PREFIX = "=+-@"


@dataclass(frozen=True, slots=True)
class ConnectionRequest:
    account_id: str | None  # None for an Azure connection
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
    if body.get(KIND) == AZURE and set(body) == _AZURE_FIELDS:
        return ConnectionRequest(None, _label(body["label"]))
    if set(body) != _FIELDS:
        raise ValidationError("unexpected_or_missing_fields")
    account_id = body["account_id"]
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise ValidationError("invalid_account_id")
    return ConnectionRequest(account_id, _label(body["label"]))


def _azure_ids(body: Mapping[str, object]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for name in _AZURE_IDS:
        value = body[name]
        if not isinstance(value, str) or not _GUID.fullmatch(value) or value == _ZERO_GUID:
            raise InvalidIdsError("invalid_ids")
        ids[name] = value.lower()
    return ids


def is_aws(connection: Mapping[str, Any]) -> bool:
    return KIND not in connection


def connection_sk(connection_id: str) -> str:
    return f"{_PREFIX}{connection_id}"


def _stored(repo: TenantRepository) -> list[dict[str, Any]]:
    page = repo.query(_PREFIX, limit=MAX_QUERY_LIMIT)
    if page.next_start_after_sk is not None:  # far over the limit: never answer with a part
        raise InternalError("too_many_connections_stored")
    return page.items


def _last4(value: str | None) -> str | None:
    return None if value is None else value[-4:]


def _public(connection_id: str, item: Mapping[str, Any]) -> dict[str, Any]:
    own: dict[str, Any]
    if is_aws(item):
        own = {"account_last4": item["account_id"][-4:]}
    else:
        found = item.get("subscriptions")
        own = {
            KIND: item[KIND],
            "directory_last4": _last4(item.get("directory_id")),
            "application_last4": _last4(item.get("application_id")),
            "subscriptions": None if found is None else int(found),
        }
    return {
        "connection_id": connection_id,
        "external_id": item["external_id"],
        "label": item["label"],
        **own,
        "status": item[STATUS_ATTRIBUTE],
        "created_at": item["created_at"],
        "tested_at": item.get("tested_at"),
        # Of the last test, so nothing is said about it while a new one runs.
        "problem": None if item[STATUS_ATTRIBUTE] == TESTING else item.get("problem"),
    }


def create_connection(
    *, request: ConnectionRequest, own_account: str, repo: TenantRepository, settings: Settings
) -> dict[str, Any]:
    azure = request.account_id is None
    if azure and not settings.azure_available:
        raise AzureNotAvailableError("azure_not_available")
    if request.account_id == own_account:
        raise ValidationError("own_account")
    stored = _stored(repo)
    if len(stored) >= MAX_CONNECTIONS:
        raise (TooManyConnectionsError if azure else ConflictError)("too_many_connections")
    if not azure and any(item.get("account_id") == request.account_id for item in stored):
        raise ConflictError("account_already_connected")
    connection_id = str(uuid.uuid4())
    item = {
        STATUS_ATTRIBUTE: UNTESTED,
        **({KIND: AZURE} if azure else {"account_id": request.account_id}),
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


def validate_test_request(body: Mapping[str, object]) -> None:
    """The fields only. What they may hold depends on the connection, which is not loaded yet."""
    if body and set(body) != set(_AZURE_IDS):
        raise ValidationError("unexpected_fields")


def _ids_to_test(item: Mapping[str, Any], body: Mapping[str, object]) -> dict[str, str]:
    """The IDs for the next test of an Azure connection: new ones, or those that are stored."""
    stored = {name: item[name] for name in _AZURE_IDS if name in item}
    if not body:
        if not stored:
            raise IdsMissingError("ids_missing")
        return stored
    ids = _azure_ids(body)
    if ids != stored and item.get(_CONNECTED_AT) is not None:
        raise IdsFixedError("ids_fixed")
    return ids


def request_test(
    *,
    tenant: TenantContext,
    connection_id: str,
    body: Mapping[str, object],
    repo: TenantRepository,
    queues: AccountQueues,
    settings: Settings,
    logger: Any,
) -> dict[str, Any]:
    """Queue a test. A repeat while one is running queues another, in case the first was lost.

    New IDs of an Azure connection are stored in the same write that starts the test, and only if
    the IDs are still the ones read here and no test succeeded meanwhile. They may also replace
    IDs that are being tested: store_azure_test then drops the result of the old ones.
    """
    sk = connection_sk(connection_id)
    item = _existing(repo, connection_id)
    azure = not is_aws(item)
    changes: dict[str, Any] = {}
    seen = tested = None
    if azure:
        if not settings.azure_available:
            raise AzureNotAvailableError("azure_not_available")
        tested = _ids_to_test(item, body)
        seen = {name: item.get(name) for name in (*_AZURE_IDS, _CONNECTED_AT)}
        if any(item.get(name) != value for name, value in tested.items()):
            changes = {**tested, "tested_at": None, "problem": None}  # those were of the old IDs
    elif body:
        raise ValidationError("unexpected_fields")
    slot = take_slot(repo, "TEST", limit=TESTS_PER_HOUR, window_seconds=3600)
    before = item[STATUS_ATTRIBUTE]
    write = before != TESTING or bool(changes)
    if write and not repo.transition_status(
        sk, expected=before, new=TESTING, attributes=changes, unchanged=seen
    ):
        repo.delete_item(slot)
        raise ConflictError("connection_changed")
    try:
        queues.send_test(tenant, connection_id, azure)
    except Exception as error:
        if write:
            back = UNTESTED if changes else before
            repo.transition_status(sk, expected=TESTING, new=back, unchanged=tested)
        repo.delete_item(slot)
        logger.error("queue_send_failed", error_type=type(error).__name__)
        raise ServiceUnavailableError("queue_unavailable") from None
    return _public(connection_id, {**item, **changes, STATUS_ATTRIBUTE: TESTING})


def store_azure_test(
    *,
    repo: TenantRepository,
    connection_id: str,
    tested: Mapping[str, Any],
    problem: str | None,
    subscriptions: int | None = None,
) -> bool:
    """Store the result of a test of an Azure connection. For the function that does the test,
    which must use this and never write the status itself.

    `tested` is the record as that function read it BEFORE it signed in, and the sign-in must use
    the IDs of that same record. The write happens only if the record is still TESTING and still
    holds these IDs. Otherwise the answer is False and nothing changes: the customer disconnected,
    a second message was first, or other IDs were entered meanwhile, which have a message of their
    own. Then there is nothing left to do, and the message must not return to the queue.

    `problem` is None after a good test, with the number of `subscriptions` found, or else a key of
    AZURE_PROBLEMS. A good test fixes the IDs for good (`connected_at`). So a reading that Azure
    refuses can write CONNECTED to REFUSED itself, as for AWS.
    """
    good = problem is None
    if (
        tested.get(KIND) != AZURE
        or any(not isinstance(tested.get(name), str) for name in _AZURE_IDS)
        or (problem is not None and problem not in AZURE_PROBLEMS)
        or good != (type(subscriptions) is int and subscriptions > 0)
    ):
        raise InternalError("invalid_azure_test_result")
    now = utc_now().strftime(COMPLETED_AT_FORMAT)
    attributes: dict[str, Any] = {"tested_at": now, "problem": problem}
    if good:
        attributes |= {"subscriptions": subscriptions, _CONNECTED_AT: now}
    return repo.transition_status(
        connection_sk(connection_id),
        expected=TESTING,
        new=CONNECTED if problem is None else AZURE_PROBLEMS[problem],
        attributes=attributes,
        unchanged={name: tested[name] for name in _AZURE_IDS},
    )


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
    """Create the assessment and queue the reading of the account. The file that comes from Azure
    is marked like an uploaded one, so everything after the reading treats it the same.

    The connection names its last reading, and only one of several calls at once can put its own
    there. So a double click, or a repeat after a lost answer, does not read and charge twice.
    """
    item = _existing(repo, connection_id)
    azure = not is_aws(item)
    if azure and not settings.azure_available:
        raise AzureNotAvailableError("azure_not_available")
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
            **({SOURCE_ATTRIBUTE: SOURCE_AZURE} if azure else {}),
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
        queues.send_read(tenant, assessment_id, azure)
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
