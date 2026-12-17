"""GET /assessments/{assessment_id}/report/{report_format}: a short-lived report download link."""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.http import fail, json_response, path_choice, path_parameter
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.models import REPORT_FORMATS
from migrateiq.services.reports import create_report_url

logger = get_logger("migrateiq-report-url")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        assessment_id = path_parameter(event, "assessment_id")
        report_format = path_choice(event, "report_format", REPORT_FORMATS)
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        result = create_report_url(
            tenant=tenant,
            assessment_id=assessment_id,
            report_format=report_format,
            repo=repo,
            s3=aws.s3_client(settings),
            settings=settings,
            logger=logger,
            correlation_id=correlation_id,
        )
        # The URL carries a temporary credential, so it is never logged.
        logger.info("report_url_issued", assessment_id=assessment_id, report_format=report_format)
        return json_response(200, result, settings, correlation_id=correlation_id)
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
