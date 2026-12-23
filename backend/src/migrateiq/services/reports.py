"""Issue a short-lived download link for an assessment's PDF or CSV report.

The worker builds both reports when the assessment completes (services/processing.py), so this
only checks and signs. What a caller can learn:

- 404 for an unknown assessment and for another tenant's: the item is read under the caller's
  own TENANT# partition, so the two cases are the same lookup and the same answer. An item past
  its TTL (`expires_at`) is answered the same way, because DynamoDB deletes it only later.
- 404 for an AWS account assessment without this report, whatever its status: not completed, made
  before these reports existed, or the report could not be made.
- 409 while the assessment is not COMPLETED (still waiting, or ended without a result), and for
  a completed one that has no report key (logged as report_not_available).
- 503 when the result is not customer presentable (CLAUDE.md rule 13), before any S3 call.
- 410 for a completed assessment past `completed_at` plus RETENTION_DAYS, decided from the item
  before any S3 call (a read after the lifecycle removed the delete marker answers AccessDenied);
  and, inside retention, when the report object is missing.
- 500 for anything that should not happen: a report key outside this assessment's prefix (also
  logged as tenant_isolation_violation), unexpected object metadata, other S3 errors.

The link is a pre-signed GET (CLAUDE.md rule 9): one object key, 5 minutes, a fixed content type
and an attachment disposition, both enforced through the signed response-header overrides.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import (
    ConflictError,
    InternalError,
    NotFoundError,
    ResultExpiredError,
    ServiceUnavailableError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, VIOLATION_EVENT, TenantRepository
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, COST_EXPLORER_SOURCE
from migrateiq.core.report import CSV_CONTENT_TYPE, PDF_CONTENT_TYPE
from migrateiq.services.models import (
    KIND_AWS_ACCOUNT,
    REPORT_KEY_ATTRIBUTES,
    REPORT_URL_EXPIRY_SECONDS,
    AssessmentStatus,
    assessment_sk,
    attachment,
    has_prefix,
    kind_of,
    past_retention,
    past_ttl,
    result_prefix,
    utc_now,
)

CONTENT_TYPES = {"pdf": PDF_CONTENT_TYPE, "csv": CSV_CONTENT_TYPE}
_GONE = {"NoSuchKey", "404", "NotFound"}


def _presentable(item: dict[str, Any]) -> bool:
    aws_account = kind_of(item) == KIND_AWS_ACCOUNT
    source = COST_EXPLORER_SOURCE if aws_account else AWS_PRICE_LIST_SOURCE
    return item.get("customer_presentable") is True and item.get("pricing_source") == source


def create_report_url(
    *,
    tenant: TenantContext,
    assessment_id: str,
    report_format: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    logger: Any,
    correlation_id: str,
) -> dict[str, Any]:
    if report_format not in REPORT_KEY_ATTRIBUTES:
        raise InternalError("unknown_report_format")  # the handler validates it first
    now = utc_now()
    item = repo.get_item(assessment_sk(assessment_id))
    if item is None:
        raise NotFoundError("assessment_not_found")
    if past_ttl(item, now):
        raise NotFoundError("assessment_past_ttl")
    key = item.get(REPORT_KEY_ATTRIBUTES[report_format])
    if key is None and kind_of(item) == KIND_AWS_ACCOUNT:
        raise NotFoundError("aws_account_without_this_report")
    if item.get(STATUS_ATTRIBUTE) != AssessmentStatus.COMPLETED:
        raise ConflictError("report_not_available")
    if past_retention(item, settings.retention_days, now):
        logger.warning("result_expired", assessment_id=assessment_id, reason="retention")
        raise ResultExpiredError("report_expired")
    if not _presentable(item):
        raise ServiceUnavailableError("result_not_customer_presentable")

    if key is None:
        # Completed without reports (for example before reports existed): nothing to sign.
        logger.warning("report_not_available", report_format=report_format)
        raise ConflictError("report_not_available")
    owned = has_prefix(key, result_prefix(tenant.tenant_id, assessment_id))
    if not owned or not str(key).endswith(f".{report_format}"):
        logger.error(
            VIOLATION_EVENT,
            tenant_id=tenant.tenant_id,
            correlation_id=correlation_id,
            operation="create_report_url",
        )
        raise InternalError("foreign_report_key")

    content_type = CONTENT_TYPES[report_format]
    try:
        head = s3.head_object(Bucket=settings.reports_bucket, Key=key)
    except ClientError as error:
        if str(error.response.get("Error", {}).get("Code", "")) in _GONE:
            logger.warning("result_expired", assessment_id=assessment_id)
            raise ResultExpiredError("report_expired") from None
        raise InternalError("report_unreadable") from None
    if head.get("ContentType") != content_type:
        raise InternalError("report_metadata_mismatch")

    url = s3.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.reports_bucket,
            "Key": key,
            "ResponseContentType": content_type,
            "ResponseContentDisposition": attachment(assessment_id, report_format),
            "ResponseCacheControl": "no-store",
        },
        ExpiresIn=REPORT_URL_EXPIRY_SECONDS,
        HttpMethod="GET",
    )
    return {
        "assessment_id": assessment_id,
        "format": report_format,
        "url": url,
        "expires_in": REPORT_URL_EXPIRY_SECONDS,
    }
