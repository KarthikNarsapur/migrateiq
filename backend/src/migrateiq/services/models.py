"""Assessment states, keys and the generic messages clients see."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from migrateiq.common.errors import InternalError
from migrateiq.common.tenancy import TTL_ATTRIBUTE
from migrateiq.core.pricing import (
    AWS_PRICE_LIST_SOURCE,
    AZURE_COST_SOURCE,
    COST_EXPLORER_SOURCE,
    GCP_COST_SOURCE,
)

CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
JSON_TYPE = "application/json"
EXTENSIONS = {CSV_TYPE: ".csv", XLSX_TYPE: ".xlsx", JSON_TYPE: ".json"}

KIND_SERVERS = "servers"
KIND_AWS_ACCOUNT = "aws_account"
KIND_AZURE_ESTATE = "azure_estate"
KIND_GCP_ESTATE = "gcp_estate"

# The item attribute and the values of the field `source` of an upload request. A JSON file without
# it is an AWS account. The estate has the name of its source in a result.
SOURCE_ATTRIBUTE = "source"
SOURCE_AZURE = "azure"
SOURCE_GCP = "gcp"
ESTATE_SOURCES = {KIND_AZURE_ESTATE: SOURCE_AZURE, KIND_GCP_ESTATE: SOURCE_GCP}

# Where the figures of each kind must come from before a customer may see them (rule 13).
_PRICING_SOURCES = {
    KIND_SERVERS: AWS_PRICE_LIST_SOURCE,
    KIND_AWS_ACCOUNT: COST_EXPLORER_SOURCE,
    KIND_AZURE_ESTATE: AZURE_COST_SOURCE,
    KIND_GCP_ESTATE: GCP_COST_SOURCE,
}

# The field of the stored result with the source of the prices for its savings and move.
ADVICE_SOURCE = "advice_pricing_source"
# Of the Azure side of a move, when it is an estimate at list prices.
ESTIMATE_SOURCE = "azure_pricing_source"

UPLOAD_EXPIRY_SECONDS = 300
GUARDDUTY_TAG = "GuardDutyMalwareScanStatus"
SCAN_CLEAN = "NO_THREATS_FOUND"
GENERIC_REJECTION = "The file could not be accepted."
# Logged event names. The alarm metric filters in infra/modules/alarms match them exactly.
REJECTED_EVENT = "assessment_rejected"
VERSION_UNAVAILABLE_EVENT = "object_version_unavailable"
GENERIC_FAILURE = "The assessment could not be completed. Upload the file again to retry."
# For an assessment of a connected account, which has no file to upload.
CONNECTED_FAILURE = "The assessment could not be completed. Read the account again to retry."
# A start call for an assessment that is still QUEUED re-sends its message only after this long,
# so a crash between the status change and the send is healed by the client's next poll.
REQUEUE_AFTER_SECONDS = 300
# Re-sends of one assessment. After these, the queue's own redelivery and the expiry check go on.
MAX_REQUEUES = 6
REQUEUES_ATTRIBUTE = "requeues"
# How often the worker may begin with a file. Each attempt is stored before the file is parsed, so
# an attempt that ended the whole worker counts too. It must be below the queue's maxReceiveCount:
# the last delivery can then end the assessment without a parse.
MAX_ATTEMPTS = 2
ATTEMPTS_ATTRIBUTE = "attempts"
# When the running attempt began (epoch seconds), or 0 if it ended with an error.
ATTEMPT_STARTED_ATTRIBUTE = "attempt_started_at"
# After this long an attempt cannot be running any more. At least the worker's timeout in infra/.
ATTEMPT_SECONDS = 300
SECONDS_PER_DAY = 86_400
MAX_RESULT_BYTES = 4_800_000
MAX_ERROR_CODES = 50

# Report download links (CLAUDE.md rule 9): the shortest practical expiry, one object key.
REPORT_URL_EXPIRY_SECONDS = 300
# The item attributes that hold each report's object key, by format.
REPORT_KEY_ATTRIBUTES = {"pdf": "report_pdf_key", "csv": "report_csv_key"}
REPORT_FORMATS = frozenset(REPORT_KEY_ATTRIBUTES)

# The item attribute with the AWS Region whose prices the assessment uses, set when it is queued.
PRICING_REGION_ATTRIBUTE = "pricing_region"

# The move that is compared, as in the start body: of an AWS account assessment (or None), or the
# Region for an estate of another cloud.
MOVE_ATTRIBUTE = "move"

# The connection that an assessment was read through. Not there for an uploaded file.
CONNECTION_ATTRIBUTE = "connection_id"
# When the reader started, set once: only one message can start a reading.
READING_STARTED_ATTRIBUTE = "reading_started_at"
# When the reader wrote the file. From then on it may wait this long for the scan and the start.
READ_AT_ATTRIBUTE = "read_at"
READ_FILE_MAX_AGE_SECONDS = 86_400

_ASSESSMENT_PREFIX = "ASSESSMENT#"


class AssessmentStatus(StrEnum):
    READING = "READING"  # a connected account that waits to be read, or is being read
    UPLOAD_PENDING = "UPLOAD_PENDING"
    QUEUED = "QUEUED"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    INVALID = "INVALID"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


TERMINAL = (
    AssessmentStatus.COMPLETED,
    AssessmentStatus.REJECTED,
    AssessmentStatus.INVALID,
    AssessmentStatus.FAILED,
    AssessmentStatus.EXPIRED,
)
# Statuses that still wait for something and so can expire.
EXPIRABLE = (AssessmentStatus.READING, AssessmentStatus.UPLOAD_PENDING, AssessmentStatus.QUEUED)


def assessment_sk(assessment_id: str) -> str:
    return f"{_ASSESSMENT_PREFIX}{assessment_id}"


def assessment_id_of(sk: str) -> str:
    return sk.removeprefix(_ASSESSMENT_PREFIX)


def kind_of(item: dict[str, Any]) -> str:
    """Decided by what was stored when the upload link was issued, never by a later request."""
    if item.get("content_type") != JSON_TYPE:
        return KIND_SERVERS
    source = item.get(SOURCE_ATTRIBUTE)
    return next((kind for kind, own in ESTATE_SOURCES.items() if own == source), KIND_AWS_ACCOUNT)


def presentable(kind: str, stored: dict[str, Any]) -> bool:
    """CLAUDE.md rule 13, for an item or a document: exactly True, and exactly the source of its
    kind."""
    return (
        stored.get("customer_presentable") is True
        and stored.get("pricing_source") == _PRICING_SOURCES[kind]
    )


def presentable_item(item: dict[str, Any]) -> bool:
    """The check of a completed item before its result or a report is touched. That of an
    estate also names the source of the AWS prices, or None without a move."""
    kind = kind_of(item)
    return presentable(kind, item) and (
        kind not in ESTATE_SOURCES or item.get(ADVICE_SOURCE, "") in (None, AWS_PRICE_LIST_SOURCE)
    )


def upload_prefix(tenant_id: str, assessment_id: str) -> str:
    return f"incoming/{tenant_id}/{assessment_id}/"


def result_prefix(tenant_id: str, assessment_id: str) -> str:
    return f"results/{tenant_id}/{assessment_id}/"


def has_prefix(key: object, prefix: str) -> bool:
    return isinstance(key, str) and key.startswith(prefix) and len(key) > len(prefix)


def report_file_name(assessment_id: str, report_format: str) -> str:
    """The download name. Built from the validated UUID and a fixed format, never user text."""
    return f"migrateiq-assessment-{assessment_id}.{report_format}"


def attachment(assessment_id: str, report_format: str) -> str:
    return f'attachment; filename="{report_file_name(assessment_id, report_format)}"'


def utc_now() -> datetime:
    """The current time. Callers import it by name so tests can freeze it per module."""
    return datetime.now(UTC)


def past_ttl(item: dict[str, Any], now: datetime) -> bool:
    """True when the item's TTL has passed: treat it exactly like a missing item.

    DynamoDB deletes expired items within a few days, not at once, so AWS recommends filtering
    them on read. A missing or non-numeric value is never expired by DynamoDB either, so it does
    not count here.
    """
    value = item.get(TTL_ATTRIBUTE)
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return False
    return value <= int(now.timestamp())


COMPLETED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def past_retention(item: dict[str, Any], retention_days: int, now: datetime) -> bool:
    """True when a completed assessment is older than the retention, counted from completion.

    The S3 lifecycle removes results/ objects (the result and its reports) after the same
    retention plus a margin, and about a day later the delete marker too. A read after that
    answers AccessDenied (no ListBucket), which is indistinguishable from a real fault, so the
    age decides before S3 is asked. An unreadable completion time fails closed.
    """
    completed = item.get("completed_at")
    if not isinstance(completed, str):
        raise InternalError("completed_at_invalid")
    try:
        then = datetime.strptime(completed, COMPLETED_AT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise InternalError("completed_at_invalid") from None
    return now >= then + timedelta(days=retention_days)
