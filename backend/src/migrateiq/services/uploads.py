"""Issue a pre-signed POST for one upload and create the pending assessment."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, TenantRepository
from migrateiq.services.models import (
    UPLOAD_EXPIRY_SECONDS,
    AssessmentStatus,
    assessment_sk,
    upload_prefix,
)
from migrateiq.services.validation import UploadRequest


def create_upload(
    *,
    tenant: TenantContext,
    request: UploadRequest,
    repo: TenantRepository,
    s3: Any,
    settings: Settings,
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

    repo.put_item(
        assessment_sk(assessment_id),
        {
            STATUS_ATTRIBUTE: AssessmentStatus.UPLOAD_PENDING.value,
            "file_name": request.file_name,
            "content_type": request.content_type,
            "declared_size": request.size,
            "upload_key": key,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    )
    return {
        "assessment_id": assessment_id,
        "upload": {"url": post["url"], "fields": post["fields"]},
        "expires_in": UPLOAD_EXPIRY_SECONDS,
    }
