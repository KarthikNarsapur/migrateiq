"""Read an assessment back. Cost figures leave only when the price source is the real one.

CLAUDE.md rule 13: nothing derived from the test fixture may be shown to a customer. The check
is deny by default: the stored flag must be exactly True and the stored source exactly the AWS
Price List, and the stored result document must agree. Until then the response is a 503 and the
result object is not even read.

An AWS account assessment has its own check, just as strict: the flag must be exactly True and the
source exactly the customer's own bill, on the item and in the document, and the document must say
it is of that kind. Neither kind passes the other's check. Its savings and move, if it has any, also
need the AWS Price List as the source of their prices.
"""

from __future__ import annotations

import json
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
    VIOLATION_EVENT,
    TenantRepository,
)
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, COST_EXPLORER_SOURCE
from migrateiq.core.tco import suppress_unavailable_savings_plan
from migrateiq.services.aws_advice import OLDER_RESULT, no_advice
from migrateiq.services.models import (
    ADVICE_SOURCE,
    KIND_AWS_ACCOUNT,
    MAX_RESULT_BYTES,
    REPORT_KEY_ATTRIBUTES,
    AssessmentStatus,
    assessment_sk,
    has_prefix,
    kind_of,
    past_retention,
    past_ttl,
    result_prefix,
    utc_now,
)
from migrateiq.services.processing import Outcome, outcome_from_item

_RESULT_GONE = {"NoSuchKey", "404"}
# Blocks of the stored result that are passed through when present.
OPTIONAL_BLOCKS = ("pricing_region", "service_summary", "licences_not_included", "assumptions")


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


def _presentable_aws_account(flag: object, source: object) -> bool:
    return flag is True and source == COST_EXPLORER_SOURCE


def _aws_account_outcome(assessment_id: str, document: dict[str, Any], *, reports: bool) -> Outcome:
    if document.get("kind") != KIND_AWS_ACCOUNT or not _presentable_aws_account(
        document.get("customer_presentable"), document.get("pricing_source")
    ):
        raise ServiceUnavailableError("result_not_customer_presentable")
    account = document.get("aws")
    if not isinstance(account, dict):
        raise InternalError("result_corrupt")
    # A result stored before savings existed has none of the four fields.
    account = no_advice(OLDER_RESULT, None) | account
    if account["move"]:  # one stored before this field existed has no code to give
        account["move"] = {"estimate_unavailable": None} | account["move"]
    if (account["savings"] or account["move"]) and (
        document.get(ADVICE_SOURCE) != AWS_PRICE_LIST_SOURCE
    ):
        raise ServiceUnavailableError("result_not_customer_presentable")
    return Outcome(
        200,
        {
            "status": "COMPLETED",
            "assessment_id": assessment_id,
            "kind": KIND_AWS_ACCOUNT,
            "reports": reports,
            "aws": account,
        },
    )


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
    now = utc_now()
    item = repo.get_item(assessment_sk(assessment_id))
    if item is None:
        raise NotFoundError("assessment_not_found")
    if past_ttl(item, now):
        raise NotFoundError("assessment_past_ttl")

    status = item.get(STATUS_ATTRIBUTE)
    if status != AssessmentStatus.COMPLETED:
        outcome = outcome_from_item(item)
        return Outcome(200, outcome.body)

    aws_account = kind_of(item) == KIND_AWS_ACCOUNT
    presentable = _presentable_aws_account if aws_account else _presentable
    if not presentable(item.get("customer_presentable"), item.get("pricing_source")):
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

    if past_retention(item, settings.retention_days, now):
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
    if aws_account:
        reports = all(item.get(name) for name in REPORT_KEY_ATTRIBUTES.values())
        return _aws_account_outcome(assessment_id, document, reports=reports)
    tco = document.get("tco")
    servers = document.get("servers")
    if not isinstance(tco, dict) or not isinstance(servers, list):
        raise InternalError("result_corrupt")
    if not _presentable(tco.get("customer_presentable"), tco.get("pricing_source")):
        raise ServiceUnavailableError("result_not_customer_presentable")
    # Results stored before Savings Plan figures were withheld may hold on-demand numbers under
    # the Savings Plan names; they are never returned.
    tco, servers = suppress_unavailable_savings_plan(tco, servers)

    return Outcome(
        200,
        {
            "status": "COMPLETED",
            "assessment_id": assessment_id,
            "summary": _plain(item.get("summary", {})),
            "tco": tco,
            "servers": servers,
            # Absent in results stored before these existed; the clients then show nothing.
            **{name: document[name] for name in OPTIONAL_BLOCKS if name in document},
        },
    )
