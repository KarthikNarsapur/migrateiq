"""POST /assessments/{assessment_id}/start: validate and queue a scanned upload, then return."""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.deadline import Deadline
from migrateiq.common.http import fail, json_response, parse_json_body, path_parameter
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.pricing_source import get_pricing_provider
from migrateiq.services.starting import start_assessment
from migrateiq.services.validation import validate_start_request
from migrateiq.services.work_queue import WorkQueue

logger = get_logger("migrateiq-assessment-start")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    deadline = Deadline.from_context(context)
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        assessment_id = path_parameter(event, "assessment_id")
        request = validate_start_request(parse_json_body(event))
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        outcome = start_assessment(
            tenant=tenant,
            assessment_id=assessment_id,
            request=request,
            repo=repo,
            s3=aws.s3_client(settings),
            queue=WorkQueue(aws.sqs_client(settings), settings),
            settings=settings,
            deadline=deadline,
            logger=logger,
            correlation_id=correlation_id,
            provider_factory=get_pricing_provider,
        )
        return json_response(
            outcome.status_code, outcome.body, settings, correlation_id=correlation_id
        )
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
