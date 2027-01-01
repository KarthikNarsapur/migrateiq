"""Issue a pre-signed POST for one upload and create the pending assessment."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.limits import take_slot
from migrateiq.services.models import (
    SOURCE_ATTRIBUTE,
    UPLOAD_EXPIRY_SECONDS,
    AssessmentStatus,
    assessment_sk,
    upload_prefix,
)
from migrateiq.services.processing import retention_attributes
from migrateiq.services.validation import UploadRequest
from migrateiq.services.work_queue import MAX_DELAY_SECONDS, WorkQueue

# Uploads a tenant may start in one day (UTC). S3 accepts a form as often as it is sent until it
# expires, and each copy is stored and scanned, so this limits the forms and not the copies.
UPLOADS_PER_DAY = 30


def create_upload(
    *,
    tenant: TenantContext,
    request: UploadRequest,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
    queue: WorkQueue | None = None,
    logger: Any = None,
) -> dict[str, Any]:
    assessment_id = str(uuid.uuid4())
    key = f"{upload_prefix(tenant.tenant_id, assessment_id)}{uuid.uuid4()}"
    kms = settings.data_kms_key_arn

    # Exact conditions only: this bucket, this key, this type, this encryption, this size range.
    # The form is signed first. If signing fails nothing has been written.
    post = s3.generate_presigned_post(
        Bucket=settings.upload_bucket,
        Key=key,
        Fields={
            "Content-Type": request.content_type,
            "x-amz-server-side-encryption": "aws:kms",
            "x-amz-server-side-encryption-aws-kms-key-id": kms,
        },
        Conditions=[
            {"Content-Type": request.content_type},
            {"x-amz-server-side-encryption": "aws:kms"},
            {"x-amz-server-side-encryption-aws-kms-key-id": kms},
            ["content-length-range", 1, request.size],
        ],
        ExpiresIn=UPLOAD_EXPIRY_SECONDS,
    )

    # Not given back if the write below fails: this function may only create items, not delete.
    take_slot(repo, "UPLOAD", limit=UPLOADS_PER_DAY, window_seconds=86_400)
    repo.put_item(
        assessment_sk(assessment_id),
        {
            STATUS_ATTRIBUTE: AssessmentStatus.UPLOAD_PENDING.value,
            "file_name": request.file_name,
            "content_type": request.content_type,
            **({SOURCE_ATTRIBUTE: request.source} if request.source else {}),
            "declared_size": request.size,
            "upload_key": key,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **retention_attributes(settings),
        },
    )
    if queue is not None:
        # The expiry check ends the assessment if it never finishes. Losing it is not an error
        # for the client: the item's TTL still removes it.
        try:
            first_check = min(settings.pending_max_age_minutes * 60, MAX_DELAY_SECONDS)
            queue.send_expiry_check(tenant, assessment_id, first_check)
        except Exception as error:
            if logger is not None:
                logger.error("expiry_check_not_queued", error_type=type(error).__name__)
    return {
        "assessment_id": assessment_id,
        "upload": {"url": post["url"], "fields": post["fields"]},
        "expires_in": UPLOAD_EXPIRY_SECONDS,
    }
