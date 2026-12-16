"""GET /assessments/{assessment_id}: read an assessment, refusing non-presentable results."""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.http import fail, json_response, path_parameter
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.results import get_assessment

logger = get_logger("migrateiq-assessment-get")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        assessment_id = path_parameter(event, "assessment_id")
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        outcome = get_assessment(
            tenant=tenant,
            assessment_id=assessment_id,
            repo=repo,
            s3=aws.s3_client(settings),
            settings=settings,
            logger=logger,
            correlation_id=correlation_id,
        )
        logger.info("assessment_read", status=outcome.body["status"])
        return json_response(
            outcome.status_code, outcome.body, settings, correlation_id=correlation_id
        )
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
