"""The worker side of an assessment: read the scanned version, size it and store the result.

The API only validates and queues (services/starting.py); this module does the heavy work for
one QUEUED assessment. A crash anywhere leaves the item QUEUED, so the queue's redelivery runs
it again: no result is committed until the final conditional transition. Before a file is parsed
the attempt is stored, and after MAX_ATTEMPTS of them the assessment is FAILED without a parse. So
a file that ends the whole worker, which no code here can catch, is not tried again and again.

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
which attempt counts, so redelivery and concurrent deliveries are idempotent: the loser reports
whatever the winner stored.

An AWS account assessment (docs/aws-assessment-api.md) and an estate of another cloud
(docs/azure-assessment-api.md, docs/gcp-assessment-api.md) take the same path up to the bytes. Only
their savings and move need prices, and those are left out when there are none. The uploaded file is
deleted once the assessment is COMPLETED or INVALID.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any, NoReturn

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import (
    InternalError,
    ServiceUnavailableError,
    TenantIsolationError,
    ValidationError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import (
    STATUS_ATTRIBUTE,
    TTL_ATTRIBUTE,
    VIOLATION_EVENT,
    TenantRepository,
)
from migrateiq.core import inventory
from migrateiq.core.account_report import build_account_reports
from migrateiq.core.aws_inventory import AwsInventoryError, parse_aws_inventory
from migrateiq.core.azure_inventory import AzureInventoryError, parse_azure_inventory
from migrateiq.core.azure_report import build_azure_reports
from migrateiq.core.estimate import estimate_documents
from migrateiq.core.gcp_inventory import GcpInventory, GcpInventoryError, parse_gcp_inventory
from migrateiq.core.gcp_report import build_gcp_reports
from migrateiq.core.price_snapshot import SnapshotRefusedError
from migrateiq.core.pricing import (
    AWS_PRICE_LIST_SOURCE,
    PricingProvider,
)
from migrateiq.core.regions import LEGACY_REGION
from migrateiq.core.report import (
    CSV_CONTENT_TYPE,
    PDF_CONTENT_TYPE,
    ReportDataError,
    Reports,
    build_reports,
)
from migrateiq.core.sizing import ServerSizing, SizingReport, size_servers
from migrateiq.core.tco import InvalidCostError, TcoResult, compute_tco, parse_monthly_cost
from migrateiq.services.account_access import AccessProblem
from migrateiq.services.aws_account import aws_account_document
from migrateiq.services.aws_advice import (
    RESULT_TOO_LARGE,
    STORED_MOVE_NOT_VALID,
    advice,
    no_advice,
)
from migrateiq.services.azure_estate import azure_document
from migrateiq.services.estate import shorten_items
from migrateiq.services.gcp_estate import gcp_document
from migrateiq.services.models import (
    ADVICE_SOURCE,
    ATTEMPT_SECONDS,
    ATTEMPT_STARTED_ATTRIBUTE,
    ATTEMPTS_ATTRIBUTE,
    CONNECTED_FAILURE,
    CONNECTION_ATTRIBUTE,
    CSV_TYPE,
    ESTATE_SOURCES,
    GENERIC_FAILURE,
    GENERIC_REJECTION,
    GUARDDUTY_TAG,
    JSON_TYPE,
    KIND_AWS_ACCOUNT,
    KIND_AZURE_ESTATE,
    KIND_GCP_ESTATE,
    KIND_SERVERS,
    MAX_ATTEMPTS,
    MAX_ERROR_CODES,
    MAX_RESULT_BYTES,
    MOVE_ATTRIBUTE,
    PRICING_REGION_ATTRIBUTE,
    REJECTED_EVENT,
    REPORT_KEY_ATTRIBUTES,
    SCAN_CLEAN,
    SECONDS_PER_DAY,
    SOURCE_ATTRIBUTE,
    TERMINAL,
    VERSION_UNAVAILABLE_EVENT,
    XLSX_TYPE,
    AssessmentStatus,
    assessment_id_of,
    assessment_sk,
    attachment,
    has_prefix,
    kind_of,
    result_prefix,
    upload_prefix,
)
from migrateiq.services.pricing_source import (
    available_regions,
    get_azure_prices,
    get_service_prices,
    service_price_regions,
)
from migrateiq.services.validation import MoveRequest, size_limit, validate_move

_NOT_THERE = {"NoSuchKey", "NoSuchVersion", "404"}
_CENT = Decimal("0.01")
_PENDING = {"status": "PENDING"}
PRICES_MISSING = "pricing_provider_not_available"


@dataclass(frozen=True, slots=True)
class Outcome:
    status_code: int
    body: dict[str, Any]


def require_fresh_prices(provider: PricingProvider) -> None:
    """A snapshot that expired while the request ran must not price anything."""
    check = getattr(provider, "assert_fresh", None)
    if callable(check):
        try:
            check()
        except SnapshotRefusedError as error:
            raise ServiceUnavailableError(PRICES_MISSING) from error


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def retention_attributes(settings: Settings) -> dict[str, Any]:
    """The DynamoDB TTL (epoch seconds) and the retention it came from, counted from now."""
    return {
        TTL_ATTRIBUTE: int(datetime.now(UTC).timestamp())
        + settings.retention_days * SECONDS_PER_DAY,
        "retention_days": settings.retention_days,
    }


def outcome_from_item(item: dict[str, Any]) -> Outcome:
    """What a caller may be told about an assessment's state. Never cost figures."""
    status = item.get(STATUS_ATTRIBUTE)
    if status == AssessmentStatus.READING:
        return Outcome(202, {"status": "READING"})
    if status == AssessmentStatus.UPLOAD_PENDING:
        return Outcome(202, dict(_PENDING))
    if status == AssessmentStatus.QUEUED:
        return Outcome(202, {"status": "QUEUED", "assessment_id": assessment_id_of(item["sk"])})
    if status in (AssessmentStatus.FAILED, AssessmentStatus.EXPIRED):
        if CONNECTION_ATTRIBUTE not in item:
            return Outcome(200, {"status": str(status), "message": GENERIC_FAILURE})
        body = {"status": str(status), "message": CONNECTED_FAILURE}
        if item.get("failed_reason") in set(AccessProblem):
            body["code"] = str(item["failed_reason"])
        return Outcome(200, body)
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


def settle(
    repo: TenantRepository,
    sk: str,
    new: AssessmentStatus,
    attributes: dict[str, Any],
    settings: Settings,
    *,
    expected: AssessmentStatus = AssessmentStatus.QUEUED,
) -> Outcome:
    """Try the conditional transition, then report whatever is stored, whoever won."""
    repo.transition_status(
        sk,
        expected=expected.value,
        new=new.value,
        attributes={**attributes, "completed_at": _now(), **retention_attributes(settings)},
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


def _server_document(
    server: inventory.Server, sizing: ServerSizing, *, savings_plan_available: bool
) -> dict[str, Any]:
    on_demand = sizing.compute_on_demand_monthly
    savings = sizing.compute_savings_plan_monthly
    return {
        "name": server.name,
        "os": server.os,
        "vcpu": server.vcpu,
        "memory_gb": server.memory_gb,
        "storage_gb": server.storage_gb,
        # Information only: pricing uses storage_gb (the provisioned size).
        "storage_in_use_gb": server.storage_in_use_gb,
        "power_state": server.power_state.value,
        # False for a powered-off or suspended server: its cost below is what it WOULD cost.
        "included": sizing.in_estimate,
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
        # Never an on-demand figure under the Savings Plan name; absent unless the whole
        # estimate has a Savings Plan figure (core/tco.py).
        "one_year_sp_monthly": None
        if on_demand is None or savings is None or not savings_plan_available
        else _money(savings + sizing.storage_monthly),
        "storage_monthly": _money(sizing.storage_monthly),
    }


def result_document(
    assessment_id: str,
    servers: Sequence[inventory.Server],
    report: SizingReport,
    tco: TcoResult,
    skipped: Mapping[inventory.SkipReason, int] | None = None,
) -> dict[str, Any]:
    """The stored result: what assessment_get returns and what the reports are built from."""
    return {
        "assessment_id": assessment_id,
        "tco": _tco_document(tco),
        **estimate_documents(report, skipped),
        "servers": [
            _server_document(server, sizing, savings_plan_available=tco.savings_plan_available)
            for server, sizing in zip(servers, report.results, strict=True)
        ],
    }


def _summary(tco: TcoResult) -> dict[str, Any]:
    return {
        "servers_total": tco.servers_total,
        "servers_priced": tco.servers_priced,
        "servers_unsized": tco.servers_unsized,
        "servers_without_sp_rate": tco.servers_without_sp_rate,
        "servers_sized_on_allocated": tco.servers_sized_on_allocated,
        "servers_licence_not_priced": tco.servers_licence_not_priced,
        "servers_os_unrecognised": tco.servers_os_unrecognised,
        "servers_excluded": tco.servers_excluded,
        "excluded_would_add_monthly": str(tco.excluded_would_add_monthly),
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


def _violation_and_fail(
    *, tenant: TenantContext, repo: TenantRepository, sk: str, settings: Settings, logger: Any,
    correlation_id: str,
) -> Outcome:  # fmt: skip
    """A stored upload key outside this tenant's prefix: alarm, never read it, never retry."""
    logger.error(
        VIOLATION_EVENT,
        tenant_id=tenant.tenant_id,
        correlation_id=correlation_id,
        operation="process_assessment",
    )
    return settle(repo, sk, AssessmentStatus.FAILED, {"failed_reason": "foreign_key"}, settings)


def process_assessment(
    *,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
    provider_factory: Callable[[str], PricingProvider],
) -> Outcome | None:
    """Run one queued assessment. None means there was nothing to do (missing or not queued)."""
    sk = assessment_sk(assessment_id)
    item = repo.get_item(sk)
    if item is None:
        logger.warning("assessment_missing")
        return None
    status = item.get(STATUS_ATTRIBUTE)
    kind = kind_of(item)
    if status in TERMINAL:
        outcome = outcome_from_item(item)  # a duplicate or lost delivery: report what is stored
        if kind != KIND_SERVERS:
            # The delivery that finished may have stopped before it deleted the file.
            _delete_upload(
                tenant,
                assessment_id,
                item.get("upload_key"),
                outcome,
                s3,
                settings,
                logger,
                correlation_id,
            )
        return outcome
    if status != AssessmentStatus.QUEUED:
        # Back in UPLOAD_PENDING (the starter could not send, or the upload was replaced).
        logger.warning("assessment_not_queued")
        return None

    key = item.get("upload_key")
    prefix = upload_prefix(tenant.tenant_id, assessment_id)
    content_type = item.get("content_type")
    if not isinstance(key, str) or not key.startswith(prefix) or len(key) <= len(prefix):
        return _violation_and_fail(
            tenant=tenant, repo=repo, sk=sk, settings=settings, logger=logger,
            correlation_id=correlation_id,
        )  # fmt: skip
    if content_type not in (CSV_TYPE, XLSX_TYPE, JSON_TYPE):
        logger.error("assessment_failed", reason="unknown_content_type")
        return settle(
            repo, sk, AssessmentStatus.FAILED, {"failed_reason": "content_type"}, settings
        )
    provider: PricingProvider | None = None
    move: MoveRequest | None = None
    move_refused = False
    target_region = ""
    if kind == KIND_AWS_ACCOUNT:
        try:
            move = _stored_move(item.get(MOVE_ATTRIBUTE))
        except ValidationError:
            # Such as a Region that is no longer offered. The rest of the result does not need it.
            logger.error("aws_stored_move_refused")
            move_refused = True
    elif kind in ESTATE_SOURCES:
        stored = item.get(MOVE_ATTRIBUTE)
        region = stored.get("target_region") if isinstance(stored, dict) else None
        if not isinstance(region, str):
            logger.error("assessment_failed", reason="stored_region")
            return settle(
                repo, sk, AssessmentStatus.FAILED, {"failed_reason": "stored_region"}, settings
            )
        if region not in service_price_regions():
            # No longer offered: the assessment completes without the comparison.
            logger.error(f"{ESTATE_SOURCES[kind]}_stored_region_refused")
        target_region = region
    else:
        try:
            current_monthly_cost = parse_monthly_cost(item.get("current_monthly_cost"))
        except InvalidCostError:
            logger.error("assessment_failed", reason="stored_cost")
            return settle(
                repo, sk, AssessmentStatus.FAILED, {"failed_reason": "stored_cost"}, settings
            )

        # Queued before the Region was a choice: those were promised Mumbai prices.
        region = item.get(PRICING_REGION_ATTRIBUTE, LEGACY_REGION)
        if not isinstance(region, str) or region not in available_regions():
            logger.error("assessment_failed", reason="stored_region")
            return settle(
                repo, sk, AssessmentStatus.FAILED, {"failed_reason": "stored_region"}, settings
            )

        deadline.check()
        # Rule 13 is enforced at the first use of prices: no provider means a 503 and a retry.
        provider = provider_factory(region)
    deadline.check()
    try:
        tagging = s3.get_object_tagging(Bucket=settings.upload_bucket, Key=key)
    except ClientError as error:
        if _error_code(error) in _NOT_THERE:
            return _back_to_pending(repo, sk, logger)
        raise
    deadline.check()

    tags = {tag["Key"]: tag["Value"] for tag in tagging.get("TagSet", [])}
    scan = tags.get(GUARDDUTY_TAG)
    if scan is None:
        return _back_to_pending(repo, sk, logger)
    if scan != SCAN_CLEAN:
        logger.warning(REJECTED_EVENT, reason="scan_not_clean")
        return settle(
            repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "scan_not_clean"}, settings
        )

    version_id = tagging.get("VersionId")
    if not isinstance(version_id, str) or version_id in ("", "null"):
        logger.error(VERSION_UNAVAILABLE_EVENT)
        raise InternalError("object_version_unavailable")

    try:
        response = s3.get_object(Bucket=settings.upload_bucket, Key=key, VersionId=version_id)
    except ClientError as error:
        if _error_code(error) in _NOT_THERE:
            return _back_to_pending(repo, sk, logger)
        raise
    body = response["Body"]
    try:
        if response.get("VersionId") != version_id:
            raise InternalError("version_mismatch")
        limit = size_limit(content_type, item.get(SOURCE_ATTRIBUTE))
        length = response.get("ContentLength")
        if (
            not isinstance(length, int)
            or not 1 <= length <= limit
            or response.get("ContentType") != content_type
        ):
            logger.warning(REJECTED_EVENT, reason="object_metadata")
            return settle(
                repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "object_metadata"},
                settings,
            )  # fmt: skip
        data = body.read(limit + 1)
    finally:
        body.close()
    if len(data) > limit:
        logger.warning(REJECTED_EVENT, reason="object_size")
        return settle(
            repo, sk, AssessmentStatus.REJECTED, {"rejected_reason": "object_size"}, settings
        )
    deadline.check()

    attempt = _begin_attempt(repo, sk, item)
    if attempt is None:
        # Another delivery works on it, or did while this one read the file. If that one is
        # killed, its own message comes back.
        logger.warning("assessment_already_running")
        return None
    if attempt > MAX_ATTEMPTS:
        logger.error("assessment_failed", reason="gave_up")
        return settle(repo, sk, AssessmentStatus.FAILED, {"failed_reason": "gave_up"}, settings)
    try:
        if provider is None:
            if kind in ESTATE_SOURCES:
                built = _estate(
                    kind, data, target_region, assessment_id, provider_factory, deadline, logger
                )
            else:
                built = _aws_account(data, move, move_refused, assessment_id, deadline, logger)
            outcome = _finish_file(
                kind, built, CONNECTION_ATTRIBUTE in item, tenant, assessment_id, repo, s3,
                settings, deadline, logger,
            )  # fmt: skip
        else:
            return _servers(
                data, content_type, provider, current_monthly_cost, tenant, assessment_id, repo,
                s3, settings, deadline, logger,
            )  # fmt: skip
    except Exception as error:
        _end_attempt(repo, sk, attempt, refund=_prices_missing(error))
        raise
    _delete_upload(tenant, assessment_id, key, outcome, s3, settings, logger, correlation_id)
    return outcome


def _prices_missing(error: Exception) -> bool:
    return isinstance(error, ServiceUnavailableError) and error.reason == PRICES_MISSING


def _begin_attempt(repo: TenantRepository, sk: str, item: dict[str, Any]) -> int | None:
    """Store that an attempt begins and return its number. None if another one may be running.
    Above MAX_ATTEMPTS nothing is stored and the caller must not begin."""
    used = int(item.get(ATTEMPTS_ATTRIBUTE, 0))
    started = item.get(ATTEMPT_STARTED_ATTRIBUTE)
    now = int(datetime.now(UTC).timestamp())
    if started and now - int(started) < ATTEMPT_SECONDS:
        return None
    if used >= MAX_ATTEMPTS:
        return used + 1
    won = repo.transition_status(
        sk,
        expected=AssessmentStatus.QUEUED.value,
        new=AssessmentStatus.QUEUED.value,
        attributes={ATTEMPTS_ATTRIBUTE: used + 1, ATTEMPT_STARTED_ATTRIBUTE: now},
        unchanged={
            ATTEMPTS_ATTRIBUTE: item.get(ATTEMPTS_ATTRIBUTE),
            ATTEMPT_STARTED_ATTRIBUTE: started,
        },
    )
    return used + 1 if won else None


def _end_attempt(repo: TenantRepository, sk: str, attempt: int, *, refund: bool) -> None:
    """An attempt that raised has ended, so the next one need not wait. Missing prices are not the
    fault of the file, so that attempt does not count."""
    repo.transition_status(
        sk,
        expected=AssessmentStatus.QUEUED.value,
        new=AssessmentStatus.QUEUED.value,
        attributes={
            ATTEMPTS_ATTRIBUTE: attempt - 1 if refund else attempt,
            ATTEMPT_STARTED_ATTRIBUTE: 0,
        },
        unchanged={ATTEMPTS_ATTRIBUTE: attempt},
    )


def _servers(
    data: bytes,
    content_type: str,
    provider: PricingProvider,
    current_monthly_cost: Decimal,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
) -> Outcome:
    """Parse and price a server list, store the result and end the assessment."""
    sk = assessment_sk(assessment_id)
    parse = inventory.parse_csv if content_type == CSV_TYPE else inventory.parse_rvtools_xlsx
    # The parse checks the budget itself every few hundred rows and raises when it is gone, so it
    # stops partway instead of finishing a file it no longer has time to store.
    parsed = parse(data, on_progress=deadline.check)
    deadline.check()
    if parsed.file_error is not None or parsed.errors:
        logger.warning("assessment_invalid", error_count=len(parsed.errors))
        return settle(
            repo, sk, AssessmentStatus.INVALID, {"error_codes": _error_codes(parsed)}, settings
        )

    require_fresh_prices(provider)
    report: SizingReport = size_servers(parsed.servers, provider)
    tco = compute_tco(current_monthly_cost, report)
    document = result_document(assessment_id, parsed.servers, report, tco, parsed.skipped_by_reason)
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_RESULT_BYTES:
        logger.warning("assessment_invalid", error_count=1)
        return settle(
            repo, sk, AssessmentStatus.INVALID, {"error_codes": ["file:result_too_large"]},
            settings,
        )  # fmt: skip

    # Reports only for a result a customer may see (rule 13); core.report refuses anything else
    # as well. They are built before anything is written, so a failure stores nothing.
    rendered: Reports | None = None
    if tco.customer_presentable is True and tco.pricing_source == AWS_PRICE_LIST_SOURCE:
        try:
            rendered = build_reports(
                document, generated_at=datetime.now(UTC), on_progress=deadline.check
            )
        except ReportDataError as error:
            # Deterministic for this result: a retry would fail the same way, so end it now
            # instead of spending the queue's deliveries. The reason is a fixed slug.
            logger.error("report_build_failed", reason=str(error))
            return settle(
                repo, sk, AssessmentStatus.FAILED, {"failed_reason": "report_data"}, settings
            )

    deadline.check()
    # One random name per attempt for the result and its reports: the conditional transition
    # decides which attempt's objects count.
    stem = f"{result_prefix(tenant.tenant_id, assessment_id)}{uuid.uuid4()}"
    result_key = f"{stem}.json"
    _store(s3, settings, result_key, payload, "application/json")
    report_keys: dict[str, str] = {}
    if rendered is not None:
        _store_reports(s3, settings, stem, assessment_id, rendered, report_keys)
    outcome = settle(
        repo,
        sk,
        AssessmentStatus.COMPLETED,
        {
            "result_key": result_key,
            **report_keys,
            "summary": _summary(tco),
            "customer_presentable": tco.customer_presentable,
            "pricing_source": tco.pricing_source,
        },
        settings,
    )
    logger.info("assessment_completed", servers=tco.servers_total)
    return outcome


def _stored_move(value: object) -> MoveRequest | None:
    if value is None:
        return None
    if isinstance(value, dict):
        days = value.get("both_sides_days")
        if isinstance(days, Decimal) and days == int(days):  # DynamoDB has no other whole number
            value = value | {"both_sides_days": int(days)}
    return validate_move(value)


@dataclass(frozen=True, slots=True)
class _Built:
    """The result of an inventory file, ready to store."""

    document: dict[str, Any]
    payload: bytes
    servers: int


def _encode(document: dict[str, Any]) -> bytes:
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


def _aws_account(
    data: bytes,
    move: MoveRequest | None,
    move_refused: bool,
    assessment_id: str,
    deadline: Deadline,
    logger: Any,
) -> _Built | AwsInventoryError:
    parsed = parse_aws_inventory(data)
    deadline.check()
    if isinstance(parsed, AwsInventoryError):
        return parsed
    document = aws_account_document(assessment_id, parsed)
    # Checked again before savings or a move are shown (services/results.py).
    document[ADVICE_SOURCE] = AWS_PRICE_LIST_SOURCE
    refused = {"move_unavailable": STORED_MOVE_NOT_VALID} if move_refused else {}
    document["aws"] |= advice(parsed, move, get_service_prices, logger) | refused
    deadline.check()
    payload = _encode(document)
    if len(payload) > MAX_RESULT_BYTES:
        logger.warning("aws_advice_left_out")
        document["aws"] |= no_advice(RESULT_TOO_LARGE, move) | refused
        payload = _encode(document)
    return _Built(document, payload, len(parsed.servers))


def _estate(
    kind: str,
    data: bytes,
    target_region: str,
    assessment_id: str,
    load_sizes: Callable[[str], PricingProvider],
    deadline: Deadline,
    logger: Any,
) -> _Built | AzureInventoryError | GcpInventoryError:
    """An estate of another cloud. `kind` is that of the upload, never a guess from the file."""
    source = ESTATE_SOURCES[kind]
    parsed = parse_gcp_inventory(data) if kind == KIND_GCP_ESTATE else parse_azure_inventory(data)
    deadline.check()
    if isinstance(parsed, AzureInventoryError | GcpInventoryError):
        return parsed
    if isinstance(parsed, GcpInventory):
        document = gcp_document(
            assessment_id, parsed, target_region, get_service_prices, load_sizes, logger
        )
    else:
        document = azure_document(
            assessment_id,
            parsed,
            target_region,
            get_service_prices,
            load_sizes,
            get_azure_prices,
            logger,
        )
    deadline.check()
    payload = _encode(document)
    if len(payload) > MAX_RESULT_BYTES:
        logger.warning(f"{source}_items_left_out")
        shorten_items(document[source]["move"], len(payload) - MAX_RESULT_BYTES)
        payload = _encode(document)
    return _Built(document, payload, len(parsed.servers))


def _finish_file(
    kind: str,
    built: _Built | AwsInventoryError | AzureInventoryError | GcpInventoryError,
    connected: bool,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
) -> Outcome:
    """Store the result of an inventory file and end the assessment. `connected` is whether we
    wrote the file ourselves: only then may the reports say that we read the account."""
    sk = assessment_sk(assessment_id)
    if not isinstance(built, _Built):
        logger.warning("assessment_invalid", error_count=1)
        return settle(
            repo, sk, AssessmentStatus.INVALID, {"error_codes": [f"file:{built.code}"]}, settings
        )
    document = built.document
    if len(built.payload) > MAX_RESULT_BYTES:
        logger.warning("assessment_invalid", error_count=1)
        return settle(
            repo, sk, AssessmentStatus.INVALID, {"error_codes": ["file:result_too_large"]},
            settings,
        )  # fmt: skip
    deadline.check()
    stem = f"{result_prefix(tenant.tenant_id, assessment_id)}{uuid.uuid4()}"
    result_key = f"{stem}.json"
    _store(s3, settings, result_key, built.payload, "application/json")
    # Read here and not at import, so that a test can replace one.
    build = {
        KIND_AWS_ACCOUNT: build_account_reports,
        KIND_AZURE_ESTATE: build_azure_reports,
        KIND_GCP_ESTATE: build_gcp_reports,
    }[kind]
    build = partial(build, connected=connected)
    report_keys = _file_reports(build, document, stem, s3, settings, deadline, logger)
    outcome = settle(
        repo,
        sk,
        AssessmentStatus.COMPLETED,
        {
            "result_key": result_key,
            **report_keys,
            "summary": {"servers_total": built.servers},
            "customer_presentable": document["customer_presentable"],
            "pricing_source": document["pricing_source"],
            ADVICE_SOURCE: document.get(ADVICE_SOURCE),
        },
        settings,
    )
    logger.info("assessment_completed", servers=built.servers)
    return outcome


def _file_reports(
    build: Callable[..., Reports],
    document: dict[str, Any],
    stem: str,
    s3: Any,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
) -> dict[str, str]:
    """Build and store both reports. Never raises: the result is worth more than they are, so an
    error or a spent budget completes the assessment without them.

    A report that was stored before the error is returned, so that a delete finds it.
    """
    keys: dict[str, str] = {}
    try:
        deadline.check()
        reports = build(document, generated_at=datetime.now(UTC), on_progress=deadline.check)
        _store_reports(s3, settings, stem, document["assessment_id"], reports, keys)
    except Exception as error:
        # Only the type: the message can hold values of the file.
        logger.error("report_build_failed", reason=type(error).__name__)
    return keys


def _delete_upload(
    tenant: TenantContext,
    assessment_id: str,
    key: object,
    outcome: Outcome,
    s3: Any,
    settings: Settings,
    logger: Any,
    correlation_id: str,
) -> None:
    """Delete the inventory file of an ended assessment. Never raises: the result is stored.

    The bucket is versioned and the permissions boundary allows no DeleteObjectVersion, so this
    adds a delete marker and the lifecycle removes the bytes (docs/aws-assessment-api.md).
    """
    if outcome.body["status"] not in (AssessmentStatus.COMPLETED, AssessmentStatus.INVALID):
        return
    if not has_prefix(key, upload_prefix(tenant.tenant_id, assessment_id)):
        logger.error(
            VIOLATION_EVENT,
            tenant_id=tenant.tenant_id,
            correlation_id=correlation_id,
            operation="delete_upload",
        )
        return
    try:
        s3.delete_object(Bucket=settings.upload_bucket, Key=key)
    except Exception as error:
        logger.error("upload_delete_failed", error_type=type(error).__name__)


def _store(
    s3: Any,
    settings: Settings,
    key: str,
    body: bytes,
    content_type: str,
    *,
    disposition: str | None = None,
) -> None:
    extra = {} if disposition is None else {"ContentDisposition": disposition}
    s3.put_object(
        Bucket=settings.reports_bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
        ServerSideEncryption="aws:kms",
        SSEKMSKeyId=settings.data_kms_key_arn,
        **extra,
    )


def _store_reports(
    s3: Any,
    settings: Settings,
    stem: str,
    assessment_id: str,
    reports: Reports,
    keys: dict[str, str],
) -> None:
    """Store both reports next to the result. `keys` gets each one as soon as it is stored."""
    for report_format, body, content_type in (
        ("pdf", reports.pdf, PDF_CONTENT_TYPE),
        ("csv", reports.csv, CSV_CONTENT_TYPE),
    ):
        key = f"{stem}.{report_format}"
        _store(
            s3, settings, key, body, content_type,
            disposition=attachment(assessment_id, report_format),
        )  # fmt: skip
        keys[REPORT_KEY_ATTRIBUTES[report_format]] = key


def _back_to_pending(repo: TenantRepository, sk: str, logger: Any) -> Outcome | None:
    """The scan result is not there (yet) for what the client uploaded: ask the client to start
    again later instead of holding a queue slot. The message is then consumed, not retried."""
    repo.transition_status(
        sk,
        expected=AssessmentStatus.QUEUED.value,
        new=AssessmentStatus.UPLOAD_PENDING.value,
        attributes={"requeued_at": _now()},
    )
    logger.info("assessment_back_to_pending")
    return None
