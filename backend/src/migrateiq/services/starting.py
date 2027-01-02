"""Start an assessment on the API side: validate, check the scan result, queue, answer.

Nothing here reads the uploaded bytes or parses anything: the object is only tagged-checked, and
the heavy work is left to the worker (services/processing.py). That keeps the API call short
however large the workbook is.

1. The stored assessment must exist for this tenant, the body must be the one for its stored file
   type and source (400 otherwise), and it must be READING or UPLOAD_PENDING (or already QUEUED or
   finished, in which case the stored state is returned and no work is queued twice).
2. For a server list, the chosen Region's prices must be available. If they are not, the answer is
   a 503 and nothing is queued, because the work could not produce a presentable result (CLAUDE.md
   rule 13). An AWS account and an estate of another cloud have a result without prices as well.
3. A move is stored before the scan result is known, because the client may ask again without it,
   such as after a page reload. It replaces an earlier one only while the assessment is READING
   or UPLOAD_PENDING and nobody else changed it since it was read. A call without a move leaves
   what is stored. For a connected account that is still READING this is all that a start does.
   The target Region of such an estate is stored in the same way. It always needs one, so a call
   without it is a 400 when none is stored.
4. GetObjectTagging, with no version: no scan tag yet is "pending" (the client asks again), and
   any value but the exact clean one is rejected. The worker re-checks this on the exact
   version before it reads a byte.
5. The conditional transition UPLOAD_PENDING -> QUEUED stores the cost and the Region of a server
   list, and ends every change of the choices. Whoever loses the race, or calls again with other
   values, gets what is stored. Only the winner sends the message, and if the send fails the
   transition is undone so the client can simply call again.

Starts have no limit of their own. An assessment is queued once, and its number is limited where it
is created: by the uploads a day (services/uploads.py) or the readings a day (connections.py).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import (
    InternalError,
    NotFoundError,
    ServiceUnavailableError,
    TenantIsolationError,
    ValidationError,
)
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, VIOLATION_EVENT, TenantRepository
from migrateiq.core.pricing import PricingProvider
from migrateiq.services.models import (
    CSV_TYPE,
    ESTATE_SOURCES,
    GUARDDUTY_TAG,
    JSON_TYPE,
    KIND_AWS_ACCOUNT,
    KIND_SERVERS,
    MAX_REQUEUES,
    MOVE_ATTRIBUTE,
    PRICING_REGION_ATTRIBUTE,
    REJECTED_EVENT,
    REQUEUE_AFTER_SECONDS,
    REQUEUES_ATTRIBUTE,
    SCAN_CLEAN,
    TERMINAL,
    XLSX_TYPE,
    AssessmentStatus,
    assessment_sk,
    kind_of,
    past_ttl,
    upload_prefix,
    utc_now,
)
from migrateiq.services.processing import (
    Outcome,
    outcome_from_item,
    require_fresh_prices,
    settle,
)
from migrateiq.services.validation import (
    AnyStartRequest,
    EstateMoveRequest,
    MoveRequest,
    StartRequest,
)
from migrateiq.services.work_queue import WorkQueue

_NOT_THERE = {"NoSuchKey", "NoSuchVersion", "404"}
_TIME = "%Y-%m-%dT%H:%M:%SZ"
_BODIES: dict[str, tuple[type, ...]] = {
    KIND_SERVERS: (StartRequest,),
    KIND_AWS_ACCOUNT: (MoveRequest, type(None)),
    **dict.fromkeys(ESTATE_SOURCES, (EstateMoveRequest, type(None))),
}


def _error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _seconds_since(stamp: object) -> float | None:
    if not isinstance(stamp, str):
        return None
    try:
        then = datetime.strptime(stamp, _TIME).replace(tzinfo=UTC)
    except ValueError:
        return None
    return (datetime.now(UTC) - then).total_seconds()


def start_assessment(
    *,
    tenant: TenantContext,
    assessment_id: str,
    request: AnyStartRequest,
    repo: TenantRepository,
    s3: Any,
    queue: WorkQueue,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
    provider_factory: Callable[[str], PricingProvider],
) -> Outcome:
    sk = assessment_sk(assessment_id)
    item = repo.get_item(sk)
    if item is None:
        raise NotFoundError("assessment_not_found")
    if past_ttl(item, utc_now()):
        raise NotFoundError("assessment_past_ttl")
    kind = kind_of(item)
    if not isinstance(request, _BODIES[kind]):
        raise ValidationError("body_does_not_match_file_type")
    if kind in ESTATE_SOURCES and request is None and item.get(MOVE_ATTRIBUTE) is None:
        raise ValidationError("target_region_missing")
    status = item.get(STATUS_ATTRIBUTE)
    if status in TERMINAL:
        return outcome_from_item(item)
    if status == AssessmentStatus.QUEUED:
        return _already_queued(tenant, assessment_id, item, repo, queue, logger)
    if status not in (AssessmentStatus.READING, AssessmentStatus.UPLOAD_PENDING):
        raise InternalError("unknown_assessment_status")

    key = item.get("upload_key")
    prefix = upload_prefix(tenant.tenant_id, assessment_id)
    if not isinstance(key, str) or not key.startswith(prefix) or len(key) <= len(prefix):
        logger.error(
            VIOLATION_EVENT,
            tenant_id=tenant.tenant_id,
            correlation_id=correlation_id,
            operation="start_assessment",
        )
        raise TenantIsolationError("foreign_object_key")
    if item.get("content_type") not in (CSV_TYPE, XLSX_TYPE, JSON_TYPE):
        raise InternalError("unknown_content_type")

    chosen: dict[str, Any] = {}
    if isinstance(request, StartRequest):
        # Rule 13: with no real price source nothing is queued. The provider is not used here.
        require_fresh_prices(provider_factory(request.region))
        chosen = {
            "current_monthly_cost": str(request.current_monthly_cost),
            PRICING_REGION_ATTRIBUTE: request.region,
        }
    elif request is not None:
        old, move = item.get(MOVE_ATTRIBUTE), request.stored()
        if move != old and not repo.replace_attribute_if(
            sk,
            status=str(status),
            attribute=MOVE_ATTRIBUTE,
            expected=old,
            new=move,
        ):
            return _stored_outcome(repo, sk)  # another call was first
    if status == AssessmentStatus.READING:
        return outcome_from_item(item)  # there is no file yet, so S3 is not asked
    deadline.check()
    try:
        tagging = s3.get_object_tagging(Bucket=settings.upload_bucket, Key=key)
    except ClientError as error:
        if _error_code(error) in _NOT_THERE:
            return Outcome(202, {"status": "PENDING"})
        raise
    deadline.check()

    tags = {tag["Key"]: tag["Value"] for tag in tagging.get("TagSet", [])}
    scan = tags.get(GUARDDUTY_TAG)
    if scan is None:
        return Outcome(202, {"status": "PENDING"})
    if scan != SCAN_CLEAN:
        logger.warning(REJECTED_EVENT, reason="scan_not_clean")
        return settle(
            repo,
            sk,
            AssessmentStatus.REJECTED,
            {"rejected_reason": "scan_not_clean"},
            settings,
            expected=AssessmentStatus.UPLOAD_PENDING,
        )

    queued_at = datetime.now(UTC).strftime(_TIME)
    won = repo.transition_status(
        sk,
        expected=AssessmentStatus.UPLOAD_PENDING.value,
        new=AssessmentStatus.QUEUED.value,
        attributes={
            **chosen,
            "queued_at": queued_at,
            "requeued_at": queued_at,
        },
    )
    if won:
        try:
            queue.send_process(tenant, assessment_id)
        except Exception as error:
            # Undo, so the item is not stuck waiting for a message that was never sent. If even
            # the undo fails the expiry check ends it.
            repo.transition_status(
                sk,
                expected=AssessmentStatus.QUEUED.value,
                new=AssessmentStatus.UPLOAD_PENDING.value,
            )
            logger.error("queue_send_failed", error_type=type(error).__name__)
            raise ServiceUnavailableError("queue_unavailable") from None
        logger.info("assessment_queued")
    return _stored_outcome(repo, sk)


def _stored_outcome(repo: TenantRepository, sk: str) -> Outcome:
    stored = repo.get_item(sk)
    if stored is None:
        raise NotFoundError("assessment_vanished")  # a concurrent DELETE won
    return outcome_from_item(stored)


def _already_queued(
    tenant: TenantContext,
    assessment_id: str,
    item: dict[str, Any],
    repo: TenantRepository,
    queue: WorkQueue,
    logger: Any,
) -> Outcome:
    """A repeat call. If the message is overdue it is re-sent, once per window and at most
    MAX_REQUEUES times.

    The re-send is won with a conditional update of `requeued_at` (old value to now), so of any
    number of concurrent or repeated calls exactly one sends, and the next one waits a window.
    """
    # `queued_at` is the original queue time and only expiry reads it. The re-send window moves
    # `requeued_at`, so polling cannot keep an assessment alive past its expiry age.
    old = item.get("requeued_at")
    age = _seconds_since(old)
    sent = int(item.get(REQUEUES_ATTRIBUTE, 0))
    due = old is not None and (age is None or age >= REQUEUE_AFTER_SECONDS)
    if due and sent < MAX_REQUEUES:
        sk = assessment_sk(assessment_id)
        now = datetime.now(UTC).strftime(_TIME)
        queued = AssessmentStatus.QUEUED.value
        won = now != old and repo.transition_status(
            sk,
            expected=queued,
            new=queued,
            attributes={"requeued_at": now, REQUEUES_ATTRIBUTE: sent + 1},
            unchanged={"requeued_at": old},
        )
        if won:
            try:
                queue.send_process(tenant, assessment_id)
                logger.info("assessment_requeued")
            except Exception as error:
                repo.transition_status(
                    sk,
                    expected=queued,
                    new=queued,
                    attributes={"requeued_at": old, REQUEUES_ATTRIBUTE: sent},
                    unchanged={"requeued_at": now},
                )
                logger.error("queue_send_failed", error_type=type(error).__name__)
                raise ServiceUnavailableError("queue_unavailable") from None
    return outcome_from_item(item)
