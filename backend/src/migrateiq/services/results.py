"""Read an assessment back. Cost figures leave only when the price source is the real one.

CLAUDE.md rule 13: nothing derived from the test fixture may be shown to a customer. The check
is deny by default: the stored flag must be exactly True and the stored source exactly the AWS
Price List, and the stored result document must agree. Until then the response is a 503 and the
result object is not even read.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import (
    InternalError,
    NotFoundError,
    ResultExpiredError,
    ServiceUnavailableError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import (
    STATUS_ATTRIBUTE,
    TTL_ATTRIBUTE,
    VIOLATION_EVENT,
    TenantRepository,
)
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE
from migrateiq.services.models import (
    MAX_RESULT_BYTES,
    AssessmentStatus,
    assessment_sk,
    has_prefix,
    result_prefix,
)
from migrateiq.services.processing import Outcome, outcome_from_item

_RESULT_GONE = {"NoSuchKey", "404"}
_TIME = "%Y-%m-%dT%H:%M:%SZ"


def _past_ttl(item: dict[str, Any], now: datetime) -> bool:
    """True when the item's TTL has passed. DynamoDB deletes expired items within a few days, not
    at once, so AWS recommends filtering them on read. A missing or non-numeric value is never
    expired by DynamoDB either, so it does not count here; retention below still applies."""
    value = item.get(TTL_ATTRIBUTE)
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return False
    return value <= int(now.timestamp())


def _past_retention(item: dict[str, Any], settings: Settings, now: datetime) -> bool:
    """True when the result is older than the configured retention, counted from completion.

    The S3 lifecycle removes results/ objects after the same retention plus a margin, and about
    a noncurrent-version period later the delete marker too. A read after that answers
    AccessDenied (the role has no ListBucket), which is indistinguishable from a real fault, so
    the age decides before S3 is asked.
    """
    completed = item.get("completed_at")
    if not isinstance(completed, str):
        raise InternalError("completed_at_invalid")
    try:
        then = datetime.strptime(completed, _TIME).replace(tzinfo=UTC)
    except ValueError:
        raise InternalError("completed_at_invalid") from None
    return now >= then + timedelta(days=settings.retention_days)


def _plain(value: Any) -> Any:
    """DynamoDB hands back Decimals; the API speaks plain numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    if isinstance(value, dict):
        return {key: _plain(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [_plain(inner) for inner in value]
    return value


def _presentable(flag: object, source: object) -> bool:
    return flag is True and source == AWS_PRICE_LIST_SOURCE


def get_assessment(
    *,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    logger: Any,
    correlation_id: str,
) -> Outcome:
    now = datetime.now(UTC)
    item = repo.get_item(assessment_sk(assessment_id))
    if item is None:
        raise NotFoundError("assessment_not_found")
    if _past_ttl(item, now):
        raise NotFoundError("assessment_past_ttl")

    status = item.get(STATUS_ATTRIBUTE)
    if status != AssessmentStatus.COMPLETED:
        outcome = outcome_from_item(item)
        return Outcome(200, outcome.body)

    if not _presentable(item.get("customer_presentable"), item.get("pricing_source")):
        raise ServiceUnavailableError("result_not_customer_presentable")

    key = item.get("result_key")
    if not has_prefix(key, result_prefix(tenant.tenant_id, assessment_id)):
        logger.error(
            VIOLATION_EVENT,
            tenant_id=tenant.tenant_id,
            correlation_id=correlation_id,
            operation="get_assessment",
        )
        raise InternalError("foreign_result_key")

    if _past_retention(item, settings, now):
        logger.warning("result_expired", assessment_id=assessment_id, reason="retention")
        raise ResultExpiredError("result_expired")

    try:
        stored = s3.get_object(Bucket=settings.reports_bucket, Key=key)
    except ClientError as error:
        # The key is the right shape for this assessment and the object is simply gone, inside
        # retention (removed by hand, or retention was lengthened after S3 expired it). Anything
        # else (access denied, throttling, a missing bucket) is a fault and stays a generic 500.
        if str(error.response.get("Error", {}).get("Code", "")) in _RESULT_GONE:
            logger.warning("result_expired", assessment_id=assessment_id)
            raise ResultExpiredError("result_expired") from None
        raise InternalError("result_unreadable") from None
    body = stored["Body"]
    try:
        raw = body.read(MAX_RESULT_BYTES + 1)
    finally:
        body.close()
    if len(raw) > MAX_RESULT_BYTES:
        raise InternalError("result_too_large")
    try:
        document = json.loads(raw)
    except ValueError:
        raise InternalError("result_corrupt") from None
    if not isinstance(document, dict) or document.get("assessment_id") != assessment_id:
        raise InternalError("result_mismatch")
    tco = document.get("tco")
    servers = document.get("servers")
    if not isinstance(tco, dict) or not isinstance(servers, list):
        raise InternalError("result_corrupt")
    if not _presentable(tco.get("customer_presentable"), tco.get("pricing_source")):
        raise ServiceUnavailableError("result_not_customer_presentable")

    return Outcome(
        200,
        {
            "status": "COMPLETED",
            "assessment_id": assessment_id,
            "summary": _plain(item.get("summary", {})),
            "tco": tco,
            "servers": servers,
        },
    )
