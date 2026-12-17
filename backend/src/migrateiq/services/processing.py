"""Start an assessment: check the scan result, read the scanned version, size it and store it.

The S3 flow is deliberately narrow, because the uploads bucket denies reads of any object that
does not carry a clean scan tag (and so denies HeadObject too):

1. GetObjectTagging on the key with no version. The answer names the version it describes and
   carries that version's tags.
2. NoSuchKey, or no scan tag yet, is "pending". Any value but the exact clean one is rejected.
3. Only for a clean tag, GetObject with that exact VersionId. A missing or "null" version is
   refused, because it would mean the tag may not describe the bytes that get read.
4. ContentLength and ContentType are checked on the response before the body is touched, and
   at most limit + 1 bytes are read.

Results are stored as a new S3 object per attempt, and the conditional status transition decides
which attempt counts, so retries are idempotent and can carry a different cost.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NoReturn

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import (
    InternalError,
    NotFoundError,
    ServiceUnavailableError,
    TenantIsolationError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, VIOLATION_EVENT, TenantRepository
from migrateiq.core import inventory
from migrateiq.core.price_snapshot import SnapshotRefusedError
from migrateiq.core.pricing import PricingProvider
from migrateiq.core.sizing import ServerSizing, SizingReport, size_servers
from migrateiq.core.tco import TcoResult, compute_tco
from migrateiq.services.models import (
    CSV_TYPE,
    GENERIC_REJECTION,
    GUARDDUTY_TAG,
    MAX_ERROR_CODES,
    MAX_RESULT_BYTES,
    SCAN_CLEAN,
    TERMINAL,
    XLSX_TYPE,
    AssessmentStatus,
    assessment_id_of,
    assessment_sk,
    result_prefix,
    upload_prefix,
)
from migrateiq.services.validation import StartRequest, size_limit

_NOT_THERE = {"NoSuchKey", "NoSuchVersion", "404"}
_CENT = Decimal("0.01")
_PENDING = {"status": "PENDING"}


@dataclass(frozen=True, slots=True)
class Outcome:
    status_code: int
    body: dict[str, Any]


def _require_fresh_prices(provider: PricingProvider) -> None:
    """A snapshot that expired while the request ran must not price anything."""
    check = getattr(provider, "assert_fresh", None)
    if callable(check):
        try:
            check()
        except SnapshotRefusedError as error:
            raise ServiceUnavailableError("pricing_provider_not_available") from error


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def outcome_from_item(item: dict[str, Any]) -> Outcome:
    """What a caller may be told about an assessment's state. Never cost figures."""
    status = item.get(STATUS_ATTRIBUTE)
    if status == AssessmentStatus.UPLOAD_PENDING:
        return Outcome(202, dict(_PENDING))
    if status == AssessmentStatus.COMPLETED:
        return Outcome(200, {"status": "COMPLETED", "assessment_id": assessment_id_of(item["sk"])})
    if status == AssessmentStatus.REJECTED:
        return Outcome(200, {"status": "REJECTED", "message": GENERIC_REJECTION})
    if status == AssessmentStatus.INVALID:
        return Outcome(
            200, {"status": "INVALID", "errors": [str(c) for c in item.get("error_codes", [])]}
        )
    raise InternalError("unknown_assessment_status")


def _violation(logger: Any, tenant: TenantContext, correlation_id: str, operation: str) -> NoReturn:
    logger.error(
        VIOLATION_EVENT,
        tenant_id=tenant.tenant_id,
        correlation_id=correlation_id,
        operation=operation,
    )
    raise TenantIsolationError("foreign_object_key")


def _error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _settle(
    repo: TenantRepository, sk: str, new: AssessmentStatus, attributes: dict[str, Any]
) -> Outcome:
    """Try the conditional transition, then report whatever is stored, whoever won."""
    repo.transition_status(
        sk,
        expected=AssessmentStatus.UPLOAD_PENDING.value,
        new=new.value,
        attributes={**attributes, "completed_at": _now()},
    )
    stored = repo.get_item(sk)
    if stored is None:
        raise InternalError("assessment_vanished")
    return outcome_from_item(stored)


def _money(value: Decimal) -> str:
    return str(value.quantize(_CENT, rounding=ROUND_HALF_UP))


def _tco_document(tco: TcoResult) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for field in fields(tco):
        value = getattr(tco, field.name)
        document[field.name] = str(value) if isinstance(value, Decimal) else value
    return document


def _server_document(server: inventory.Server, sizing: ServerSizing) -> dict[str, Any]:
    on_demand = sizing.compute_on_demand_monthly
    savings = sizing.compute_savings_plan_monthly
    return {
        "name": server.name,
        "os": server.os,
        "vcpu": server.vcpu,
        "memory_gb": server.memory_gb,
        "storage_gb": server.storage_gb,
        "status": sizing.status.value,
        "instance_type": sizing.instance_type,
        "category": sizing.category.value if sizing.category else None,
        "architecture": sizing.architecture.value if sizing.architecture else None,
        "required_vcpu": str(sizing.required_vcpu.normalize()),
        "required_memory_gb": str(sizing.required_memory_gb.normalize()),
        "sized_on_allocated_capacity": sizing.sized_on_allocated_capacity,
        "confidence": sizing.confidence.value,
        "notes": list(sizing.notes),
        "on_demand_monthly": None
        if on_demand is None
        else _money(on_demand + sizing.storage_monthly),
        "one_year_sp_monthly": None
        if on_demand is None
        else _money((savings if savings is not None else on_demand) + sizing.storage_monthly),
        "storage_monthly": _money(sizing.storage_monthly),
    }


def _summary(tco: TcoResult) -> dict[str, Any]:
    return {
        "servers_total": tco.servers_total,
        "servers_priced": tco.servers_priced,
        "servers_unsized": tco.servers_unsized,
        "servers_without_sp_rate": tco.servers_without_sp_rate,
        "servers_sized_on_allocated": tco.servers_sized_on_allocated,
        "low_confidence": tco.low_confidence,
        "low_confidence_share_pct": None
        if tco.low_confidence_share_pct is None
        else str(tco.low_confidence_share_pct),
        "is_complete": tco.is_complete,
        "currency": tco.currency,
    }


def _error_codes(result: inventory.ParseResult) -> list[str]:
    if result.file_error is not None:
        return [f"file:{result.file_error.code}"]
    return [
        f"{error.row}:{error.column or '-'}:{error.code}"
        for error in result.errors[:MAX_ERROR_CODES]
    ]


def start_assessment(
    *,
    tenant: TenantContext,
    assessment_id: str,
    request: StartRequest,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
    provider_factory: Callable[[], PricingProvider],
) -> Outcome:
    sk = assessment_sk(assessment_id)
    item = repo.get_item(sk)
    if item is None:
        raise NotFoundError("assessment_not_found")
    if item.get(STATUS_ATTRIBUTE) in TERMINAL:
        return outcome_from_item(item)
    if item.get(STATUS_ATTRIBUTE) != AssessmentStatus.UPLOAD_PENDING:
        raise InternalError("unknown_assessment_status")

    key = item.get("upload_key")
    prefix = upload_prefix(tenant.tenant_id, assessment_id)
    content_type = item.get("content_type")
    if not isinstance(key, str) or not key.startswith(prefix) or len(key) <= len(prefix):
        _violation(logger, tenant, correlation_id, "start_assessment")
    if content_type not in (CSV_TYPE, XLSX_TYPE):
        raise InternalError("unknown_content_type")

    deadline.check()
    try:
        tagging = s3.get_object_tagging(Bucket=settings.upload_bucket, Key=key)
    except ClientError as error:
        if _error_code(error) in _NOT_THERE:
            return Outcome(202, dict(_PENDING))
        raise
    deadline.check()

    tags = {tag["Key"]: tag["Value"] for tag in tagging.get("TagSet", [])}
    scan = tags.get(GUARDDUTY_TAG)
    if scan is None:
        return Outcome(202, dict(_PENDING))
    if scan != SCAN_CLEAN:
        logger.warning("assessment_rejected", reason="scan_not_clean")
        return _settle(repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "scan_not_clean"})

    version_id = tagging.get("VersionId")
    if not isinstance(version_id, str) or version_id in ("", "null"):
        logger.error("object_version_unavailable")
        raise InternalError("object_version_unavailable")

    provider = provider_factory()
    deadline.check()

    try:
        response = s3.get_object(Bucket=settings.upload_bucket, Key=key, VersionId=version_id)
    except ClientError as error:
        if _error_code(error) in _NOT_THERE:
            return Outcome(202, dict(_PENDING))
        raise
    body = response["Body"]
    try:
        if response.get("VersionId") != version_id:
            raise InternalError("version_mismatch")
        limit = size_limit(content_type)
        length = response.get("ContentLength")
        if (
            not isinstance(length, int)
            or not 1 <= length <= limit
            or response.get("ContentType") != content_type
        ):
            logger.warning("assessment_rejected", reason="object_metadata")
            return _settle(
                repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "object_metadata"}
            )
        data = body.read(limit + 1)
    finally:
        body.close()
    if len(data) > limit:
        logger.warning("assessment_rejected", reason="object_size")
        return _settle(repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "object_size"})
    deadline.check()

    parse = inventory.parse_csv if content_type == CSV_TYPE else inventory.parse_rvtools_xlsx
    # The parse checks the budget itself every few hundred rows and raises when it is gone, so it
    # stops partway instead of finishing a file it no longer has time to store.
    parsed = parse(data, on_progress=deadline.check)
    deadline.check()
    if parsed.file_error is not None or parsed.errors:
        logger.warning("assessment_invalid", error_count=len(parsed.errors))
        return _settle(repo, sk, AssessmentStatus.INVALID, {"error_codes": _error_codes(parsed)})

    _require_fresh_prices(provider)
    report: SizingReport = size_servers(parsed.servers, provider)
    tco = compute_tco(request.current_monthly_cost, report)
    document = {
        "assessment_id": assessment_id,
        "tco": _tco_document(tco),
        "servers": [
            _server_document(server, sizing)
            for server, sizing in zip(parsed.servers, report.results, strict=True)
        ],
    }
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_RESULT_BYTES:
        logger.warning("assessment_invalid", error_count=1)
        return _settle(
            repo, sk, AssessmentStatus.INVALID, {"error_codes": ["file:result_too_large"]}
        )

    deadline.check()
    result_key = f"{result_prefix(tenant.tenant_id, assessment_id)}{uuid.uuid4()}.json"
    s3.put_object(
        Bucket=settings.reports_bucket,
        Key=result_key,
        Body=payload,
        ContentType="application/json",
        ServerSideEncryption="aws:kms",
        SSEKMSKeyId=settings.data_kms_key_arn,
    )
    outcome = _settle(
        repo,
        sk,
        AssessmentStatus.COMPLETED,
        {
            "result_key": result_key,
            "summary": _summary(tco),
            "customer_presentable": tco.customer_presentable,
            "pricing_source": tco.pricing_source,
        },
    )
    logger.info("assessment_completed", servers=tco.servers_total)
    return outcome
