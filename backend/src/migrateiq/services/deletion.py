"""Delete one of the caller's own assessments: its item and the objects the item points at.

What a caller can learn:

- 404 for an unknown assessment and for another tenant's: the item is read under the caller's
  own TENANT# partition, so the two cases are the same lookup and the same answer. An item past
  its TTL is answered the same way, as GET does.
- 409 while work may still write objects for it: QUEUED (the worker would write results after
  the delete), and UPLOAD_PENDING while its pre-signed upload form can still be used (the
  browser could still upload). Also 409 when the item changed status during the delete. The
  client can simply call again later.
- 200 {"assessment_id", "deleted": true} once the item is gone.
- 500 (generic) for a stored key outside this assessment's prefix (logged as
  tenant_isolation_violation, nothing deleted) and for any S3 or DynamoDB fault.

Order, and why it is retryable:

1. Every object key comes from the stored item only (upload_key, result_key, report_pdf_key,
   report_csv_key), each checked against the deterministic tenant and assessment prefix before
   anything is deleted. Nothing from the request names a key.
2. The objects are deleted first. DeleteObject of a key that is already gone succeeds, so a
   repeat is harmless.
3. The item is deleted last, conditionally on its status being the one read in step 1.

If step 2 or 3 fails the item is still there and the same call can be repeated. An item left
behind after its objects were deleted never points at nothing silently: GET and the report link
answer 410 for a completed assessment whose result object is missing, and the next DELETE
finishes the job. Deleting the item first would lose the keys and orphan the objects.

Both buckets are versioned, so DeleteObject without a version adds a delete marker. The bucket
lifecycle removes noncurrent versions after one day (and the expired delete marker later), so
the data is gone a day after the delete. Objects whose keys never reached the item (a worker
attempt that crashed after writing) cannot be found without ListBucket, which no function has;
the results/ lifecycle removes them at retention.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import ConflictError, InternalError, NotFoundError
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, VIOLATION_EVENT, TenantRepository
from migrateiq.services.models import (
    REPORT_KEY_ATTRIBUTES,
    TERMINAL,
    UPLOAD_EXPIRY_SECONDS,
    AssessmentStatus,
    assessment_sk,
    has_prefix,
    past_ttl,
    result_prefix,
    upload_prefix,
    utc_now,
)

_TIME = "%Y-%m-%dT%H:%M:%SZ"
# A pre-signed POST is checked against its expiry when S3 receives the request, so an upload
# that started just before expiry can still land a little later. The margin covers that.
_UPLOAD_WINDOW = timedelta(seconds=UPLOAD_EXPIRY_SECONDS + 60)
_RESULT_KEY_ATTRIBUTES = ("result_key", *sorted(REPORT_KEY_ATTRIBUTES.values()))


def _upload_window_open(item: dict[str, Any], now: datetime) -> bool:
    """True while the item's pre-signed upload form could still be used. Unreadable: open."""
    created = item.get("created_at")
    if not isinstance(created, str):
        return True
    try:
        then = datetime.strptime(created, _TIME).replace(tzinfo=UTC)
    except ValueError:
        return True
    return now < then + _UPLOAD_WINDOW


def _objects_to_delete(
    tenant: TenantContext,
    assessment_id: str,
    item: dict[str, Any],
    settings: Settings,
    logger: Any,
    correlation_id: str,
) -> list[tuple[str, str]]:
    """(bucket, key) for every object the item names, each checked against its prefix."""
    planned: list[tuple[str, str, str]] = [
        (settings.upload_bucket, "upload_key", upload_prefix(tenant.tenant_id, assessment_id))
    ]
    results = result_prefix(tenant.tenant_id, assessment_id)
    planned += [(settings.reports_bucket, name, results) for name in _RESULT_KEY_ATTRIBUTES]

    objects: list[tuple[str, str]] = []
    for bucket, attribute, prefix in planned:
        key = item.get(attribute)
        if key is None:
            continue
        if not has_prefix(key, prefix):
            logger.error(
                VIOLATION_EVENT,
                tenant_id=tenant.tenant_id,
                correlation_id=correlation_id,
                operation="delete_assessment",
            )
            raise InternalError("foreign_object_key")
        objects.append((bucket, key))
    return objects


def delete_assessment(
    *,
    tenant: TenantContext,
    assessment_id: str,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    logger: Any,
    correlation_id: str,
) -> dict[str, Any]:
    now = utc_now()
    sk = assessment_sk(assessment_id)
    item = repo.get_item(sk)
    if item is None:
        raise NotFoundError("assessment_not_found")
    if past_ttl(item, now):
        raise NotFoundError("assessment_past_ttl")

    status = item.get(STATUS_ATTRIBUTE)
    if status == AssessmentStatus.QUEUED:
        raise ConflictError("assessment_in_progress")
    if status == AssessmentStatus.UPLOAD_PENDING:
        if _upload_window_open(item, now):
            raise ConflictError("upload_window_open")
    elif status not in TERMINAL:
        raise InternalError("unknown_assessment_status")

    # All keys are checked before the first delete, so a bad one deletes nothing.
    for bucket, key in _objects_to_delete(
        tenant, assessment_id, item, settings, logger, correlation_id
    ):
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except ClientError:
            raise InternalError("object_delete_failed") from None

    if not repo.delete_if_status(sk, status=str(status)):
        # Changed or removed since the read (a concurrent start or delete). The objects named by
        # the item are already gone; calling again finishes the job or reports the new state.
        raise ConflictError("assessment_changed")
    logger.info("assessment_deleted", assessment_id=assessment_id, correlation_id=correlation_id)
    return {"assessment_id": assessment_id, "deleted": True}
