"""Read an assessment back. Cost figures leave only when the price source is the real one.

CLAUDE.md rule 13: nothing derived from the test fixture may be shown to a customer. The check
is deny by default: the stored flag must be exactly True and the stored source exactly the AWS
Price List, and the stored result document must agree. Until then the response is a 503 and the
result object is not even read.

An AWS account assessment and an estate of another cloud have their own check, just as strict: the
flag must be exactly True and the source exactly the customer's own bill at that provider, on the
item and in the document, and the document must say it is of that kind. No kind passes the check of
another. Savings and a move, if there are any, also need the AWS Price List as the source of their
prices.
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
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, AZURE_RETAIL_SOURCE
from migrateiq.core.tco import suppress_unavailable_savings_plan
from migrateiq.services.aws_advice import OLDER_RESULT, no_advice
from migrateiq.services.models import (
    ADVICE_SOURCE,
    KIND_AZURE_ESTATE,
    KIND_GCP_ESTATE,
    KIND_SERVERS,
    MAX_RESULT_BYTES,
    REPORT_KEY_ATTRIBUTES,
    SOURCE_AZURE,
    SOURCE_GCP,
    AssessmentStatus,
    assessment_sk,
    has_prefix,
    kind_of,
    past_retention,
    past_ttl,
    presentable,
    presentable_item,
    result_prefix,
    utc_now,
)
from migrateiq.services.processing import Outcome, outcome_from_item

_RESULT_GONE = {"NoSuchKey", "404"}
MAX_ITEMS_SHOWN = 500  # of the move of an estate. The CSV has all that are stored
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


def _aws_account(document: dict[str, Any]) -> dict[str, Any]:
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
    return account


def _estate(document: dict[str, Any], source: str, list_source: str | None) -> dict[str, Any]:
    """The estate of another cloud. `list_source` is that of the prices for an estimate, or None for
    a cloud that has no estimates."""
    estate = document.get(source)
    if not isinstance(estate, dict) or "move" not in estate:
        raise InternalError("result_corrupt")
    move = estate["move"]
    if move is None:
        return estate
    if document.get(ADVICE_SOURCE) != AWS_PRICE_LIST_SOURCE:
        raise ServiceUnavailableError("result_not_customer_presentable")
    if not isinstance(move, dict) or not isinstance(move.get("items"), list):
        raise InternalError("result_corrupt")
    # One stored before this field existed has none, and is not an estimate.
    date_field = f"{source}_prices_as_of"
    move = {date_field: None} | move
    # An estimate without its date would look like a bill, so it must not have a source, or totals
    # without the month of a bill.
    is_bill = move[date_field] is None
    if (
        document.get(f"{source}_pricing_source") != (None if is_bill else list_source)
        or (not is_bill and list_source is None)
        or (is_bill and estate.get("month") is None and move.get("totals"))
    ):
        raise ServiceUnavailableError("result_not_customer_presentable")
    return estate | {"move": move | {"items": move["items"][:MAX_ITEMS_SHOWN]}}


def _azure_estate(document: dict[str, Any]) -> dict[str, Any]:
    return _estate(document, SOURCE_AZURE, AZURE_RETAIL_SOURCE)


def _gcp_estate(document: dict[str, Any]) -> dict[str, Any]:
    estate = _estate(document, SOURCE_GCP, None)
    if estate["move"] is not None and not estate["move"].get("prices_as_of"):
        raise ServiceUnavailableError("result_not_customer_presentable")
    return estate


def _bill_outcome(
    assessment_id: str, kind: str, document: dict[str, Any], *, reports: bool
) -> Outcome:
    """The answer for a kind that starts from the customer's own bill."""
    if document.get("kind") != kind or not presentable(kind, document):
        raise ServiceUnavailableError("result_not_customer_presentable")
    if kind == KIND_AZURE_ESTATE:
        shown = {"azure": _azure_estate(document)}
    elif kind == KIND_GCP_ESTATE:
        shown = {"gcp": _gcp_estate(document)}
    else:
        shown = {"aws": _aws_account(document)}
    return Outcome(
        200,
        {
            "status": "COMPLETED",
            "assessment_id": assessment_id,
            "kind": kind,
            "reports": reports,
            **shown,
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

    if not presentable_item(item):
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
    kind = kind_of(item)
    if kind != KIND_SERVERS:
        reports = all(item.get(name) for name in REPORT_KEY_ATTRIBUTES.values())
        return _bill_outcome(assessment_id, kind, document, reports=reports)
    tco = document.get("tco")
    servers = document.get("servers")
    if not isinstance(tco, dict) or not isinstance(servers, list):
        raise InternalError("result_corrupt")
    if not presentable(KIND_SERVERS, tco):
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
