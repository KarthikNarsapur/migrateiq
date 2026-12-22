"""GET /assessments: the caller's assessments of the last few days, newest first."""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.deadline import Deadline
from migrateiq.common.http import fail, json_response
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.history import list_recent_assessments

logger = get_logger("migrateiq-assessment-list")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        deadline = Deadline.from_context(context)
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        result = list_recent_assessments(repo=repo, deadline=deadline, logger=logger)
        logger.info(
            "assessments_listed", count=len(result["assessments"]), truncated=result["truncated"]
        )
        return json_response(200, result, settings, correlation_id=correlation_id)
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
