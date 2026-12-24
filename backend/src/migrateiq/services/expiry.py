"""End assessments that wait too long, without ever listing across tenants.

Each assessment gets one expiry-check message when it is created. The check runs for exactly one
tenant and one assessment: if it is still waiting (READING, UPLOAD_PENDING or QUEUED) and older
than the configured age, the conditional transition marks it EXPIRED; if it is younger, the check
sends itself again with the remaining delay (SQS delays at most 15 minutes). A finished assessment
ends the chain. DynamoDB's TTL removes the item itself later, so this is only about the client's
view.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.models import (
    EXPIRABLE,
    READ_AT_ATTRIBUTE,
    READ_FILE_MAX_AGE_SECONDS,
    READING_STARTED_ATTRIBUTE,
    AssessmentStatus,
    assessment_sk,
)
from migrateiq.services.processing import retention_attributes
from migrateiq.services.work_queue import MAX_DELAY_SECONDS, WorkQueue

_TIME = "%Y-%m-%dT%H:%M:%SZ"
_BEGAN = {
    AssessmentStatus.READING.value: READING_STARTED_ATTRIBUTE,
    AssessmentStatus.UPLOAD_PENDING.value: READ_AT_ATTRIBUTE,
    AssessmentStatus.QUEUED.value: "queued_at",
}


def _age_seconds(item: dict[str, Any]) -> float | None:
    """Time spent in the current wait: a QUEUED item counts from `queued_at`, so a long upload
    wait does not expire a freshly queued assessment. The reading of an account counts from its
    start, and the file that it wrote from the moment it was written."""
    began = item.get(_BEGAN.get(str(item.get(STATUS_ATTRIBUTE)), ""))
    created = began if isinstance(began, str) else item.get("created_at")
    if not isinstance(created, str):
        return None
    try:
        then = datetime.strptime(created, _TIME).replace(tzinfo=UTC)
    except ValueError:
        return None
    return (datetime.now(UTC) - then).total_seconds()


def expire_if_stale(
    *,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    queue: WorkQueue,
    settings: Settings,
    logger: Any,
) -> bool:
    """Return True if this call marked the assessment EXPIRED."""
    sk = assessment_sk(assessment_id)
    item = repo.get_item(sk)
    if item is None:
        return False
    status = item.get(STATUS_ATTRIBUTE)
    if status not in EXPIRABLE:
        return False
    limit = settings.pending_max_age_minutes * 60
    if status == AssessmentStatus.UPLOAD_PENDING and READ_AT_ATTRIBUTE in item:
        limit = READ_FILE_MAX_AGE_SECONDS  # nobody has to wait at the page for a reading
    age = _age_seconds(item)
    if age is None:
        age = float(limit)  # no usable timestamp: treat as due rather than wait forever
    if age < limit:
        queue.send_expiry_check(tenant, assessment_id, min(int(limit - age) + 1, MAX_DELAY_SECONDS))
        return False
    expired = repo.transition_status(
        sk,
        expected=str(status),
        new=AssessmentStatus.EXPIRED.value,
        attributes={
            "completed_at": datetime.now(UTC).strftime(_TIME),
            **retention_attributes(settings),
        },
    )
    if expired:
        logger.warning("assessment_expired", from_status=str(status))
        return True
    # Lost the race to a status change (for example UPLOAD_PENDING -> QUEUED): look again soon.
    latest = repo.get_item(sk)
    if latest is not None and latest.get(STATUS_ATTRIBUTE) in EXPIRABLE:
        queue.send_expiry_check(tenant, assessment_id, 60)
    return False
