"""The caller's connected AWS accounts: POST and GET /connections, DELETE /connections/{id}.

One function for the three routes: they work on the same few records, and every function costs two
alarms a month.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.http import (
    fail,
    json_response,
    parse_json_body,
    path_parameter,
    request_method,
)
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.connections import (
    create_connection,
    delete_connection,
    list_connections,
    validate_connection_request,
)

logger = get_logger("migrateiq-connections")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        method = request_method(event, frozenset({"POST", "GET", "DELETE"}))
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        if method == "POST":
            request = validate_connection_request(parse_json_body(event))
            result = create_connection(
                request=request, own_account=aws.own_account_id(context), repo=repo
            )
            logger.info("connection_created", connection_id=result["connection_id"])
            return json_response(201, result, settings, correlation_id=correlation_id)
        if method == "GET":
            result = list_connections(repo)
        else:
            connection_id = path_parameter(event, "connection_id")
            result = delete_connection(connection_id=connection_id, repo=repo)
            logger.info("connection_deleted", connection_id=connection_id)
        return json_response(200, result, settings, correlation_id=correlation_id)
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
