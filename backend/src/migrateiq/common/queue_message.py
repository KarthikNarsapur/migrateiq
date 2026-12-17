"""The work-queue message and the SQS event it arrives in.

The message is data, not authority. Its tenant is validated like any tenant (the same rules as
the JWT claim) and is used only to build the TENANT#<tenant> keys, and the worker then checks
the stored assessment itself (upload key under that tenant's prefix, expected status), so a
forged message can at worst ask for work on an assessment that already exists for that tenant.
Only the starter and upload Lambdas may send to the queue (IAM and the queue's KMS key), and the
worker never trusts a field that is not re-derived or re-checked on its side.

A message that does not fit the schema exactly is rejected whole, with a fixed reason slug.
Nothing from a rejected body is ever returned or logged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from migrateiq.common.auth import TenantContext, validate_tenant_id
from migrateiq.common.errors import AppError, ForbiddenError

MESSAGE_VERSION = 1
KIND_PROCESS = "process"
KIND_EXPIRE = "expire"
KINDS = frozenset({KIND_PROCESS, KIND_EXPIRE})
MAX_MESSAGE_BYTES = 1024
MAX_RECORDS = 10
_FIELDS = frozenset({"v", "kind", "tenant_id", "assessment_id"})
_ASSESSMENT_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII
)
_MESSAGE_ID = re.compile(r"[A-Za-z0-9\-]{1,100}", re.ASCII)


class MalformedMessageError(AppError):
    """The queue message or the event around it is not what a producer here would send."""

    code = "malformed_message"


@dataclass(frozen=True, slots=True)
class QueueMessage:
    kind: str
    tenant: TenantContext
    assessment_id: str


@dataclass(frozen=True, slots=True)
class IncomingRecord:
    """One SQS record: its id (for the partial-batch response), delivery count and message."""

    message_id: str
    receive_count: int
    body: object


def encode_message(kind: str, tenant: TenantContext, assessment_id: str) -> str:
    if kind not in KINDS or not _ASSESSMENT_ID.fullmatch(assessment_id):
        raise ValueError("invalid queue message")
    body = json.dumps(
        {"v": MESSAGE_VERSION, "kind": kind, "tenant_id": tenant.tenant_id,
         "assessment_id": assessment_id},
        separators=(",", ":"),
    )  # fmt: skip
    return body


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_: str) -> Any:
    raise ValueError("non-finite number")


def decode_message(body: object) -> QueueMessage:
    """Strictly parse a message body, or raise MalformedMessageError with a fixed slug."""
    if not isinstance(body, str) or not 2 <= len(body) <= MAX_MESSAGE_BYTES:
        raise MalformedMessageError("body_size")
    try:
        parsed = json.loads(
            body, object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise MalformedMessageError("invalid_json") from None
    if not isinstance(parsed, dict) or set(parsed) != _FIELDS:
        raise MalformedMessageError("fields")
    if type(parsed["v"]) is not int or parsed["v"] != MESSAGE_VERSION:
        raise MalformedMessageError("version")
    kind = parsed["kind"]
    if not isinstance(kind, str) or kind not in KINDS:
        raise MalformedMessageError("kind")
    assessment_id = parsed["assessment_id"]
    if not isinstance(assessment_id, str) or not _ASSESSMENT_ID.fullmatch(assessment_id):
        raise MalformedMessageError("assessment_id")
    try:
        tenant = TenantContext(validate_tenant_id(parsed["tenant_id"]))
    except ForbiddenError:
        raise MalformedMessageError("tenant") from None
    return QueueMessage(kind, tenant, assessment_id)


def sqs_records(event: object) -> list[Mapping[str, Any]]:
    """The records of an SQS event source mapping invocation, bounded."""
    records = event.get("Records") if isinstance(event, Mapping) else None
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_RECORDS:
        raise MalformedMessageError("records")
    if not all(isinstance(record, Mapping) for record in records):
        raise MalformedMessageError("records")
    return records


def read_record(record: Mapping[str, Any]) -> IncomingRecord:
    """The three fields the worker needs from a record. The body is not parsed here."""
    message_id = record.get("messageId")
    if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
        raise MalformedMessageError("message_id")
    attributes = record.get("attributes")
    raw_count = (
        attributes.get("ApproximateReceiveCount") if isinstance(attributes, Mapping) else None
    )
    # SQS sends the count as a string. A missing or odd count is treated as the first delivery:
    # the redrive policy still ends the cycle, this only decides when the worker gives up early.
    count = int(raw_count) if isinstance(raw_count, str) and raw_count.isdecimal() else 1
    return IncomingRecord(message_id, max(1, min(count, 1000)), record.get("body"))
