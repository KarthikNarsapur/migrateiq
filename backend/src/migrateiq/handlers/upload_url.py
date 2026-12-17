"""POST /assessments/upload-url: create an assessment and return a pre-signed upload form."""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.http import fail, json_response, parse_json_body
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.uploads import create_upload
from migrateiq.services.validation import validate_upload_request
from migrateiq.services.work_queue import WorkQueue

logger = get_logger("migrateiq-upload-url")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        request = validate_upload_request(parse_json_body(event))
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        result = create_upload(
            tenant=tenant,
            request=request,
            repo=repo,
            s3=aws.s3_client(settings),
            settings=settings,
            queue=WorkQueue(aws.sqs_client(settings), settings) if settings.queue_url else None,
            logger=logger,
        )
        logger.info("upload_url_issued", assessment_id=result["assessment_id"])
        return json_response(200, result, settings, correlation_id=correlation_id)
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
