"""The caller's connected AWS accounts and Azure directories: the routes in ROUTES.

One function for all of them: they work on the same few records, and every function costs two
alarms a month.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.auth import get_tenant_context
from migrateiq.common.errors import ValidationError
from migrateiq.common.http import (
    fail,
    json_response,
    parse_json_body,
    path_parameter,
    request_route,
)
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.connections import (
    create_connection,
    delete_connection,
    list_connections,
    request_reading,
    request_test,
    validate_connection_request,
    validate_test_request,
)
from migrateiq.services.work_queue import AccountQueues, WorkQueue

logger = get_logger("migrateiq-connections")

ONE = "/connections/{connection_id}"
CREATE, LIST, DELETE = "POST /connections", "GET /connections", f"DELETE {ONE}"
TEST, READ = f"POST {ONE}/test", f"POST {ONE}/assessments"
ROUTES = frozenset({CREATE, LIST, DELETE, TEST, READ})


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    settings: Settings | None = None
    try:
        settings = load_settings()
        tenant = get_tenant_context(event)
        logger.append_keys(tenant_id=tenant.tenant_id)
        route = request_route(event, ROUTES)
        repo = TenantRepository(
            aws.dynamodb_table(settings), tenant, logger=logger, correlation_id=correlation_id
        )
        status_code = 200
        if route == LIST:
            result = list_connections(repo)
        elif route == CREATE:
            request = validate_connection_request(parse_json_body(event))
            result = create_connection(
                request=request,
                own_account=aws.own_account_id(context),
                repo=repo,
                settings=settings,
            )
            status_code = 201
            logger.info("connection_created", connection_id=result["connection_id"])
        else:
            connection_id = path_parameter(event, "connection_id")
            logger.append_keys(connection_id=connection_id)
            if route == DELETE:
                result = delete_connection(connection_id=connection_id, repo=repo)
                logger.info("connection_deleted")
            else:
                body = parse_json_body(event)
                if route == TEST:
                    validate_test_request(body)
                elif body:
                    raise ValidationError("unexpected_fields")
                sqs = aws.sqs_client(settings)
                queues = AccountQueues(sqs, settings)
                status_code = 202
                if route == TEST:
                    result = request_test(
                        tenant=tenant,
                        connection_id=connection_id,
                        body=body,
                        repo=repo,
                        queues=queues,
                        settings=settings,
                        logger=logger,
                    )
                    logger.info("connection_test_queued")
                else:
                    result = request_reading(
                        tenant=tenant,
                        connection_id=connection_id,
                        repo=repo,
                        queues=queues,
                        work_queue=WorkQueue(sqs, settings),
                        settings=settings,
                        logger=logger,
                    )
                    logger.info("account_reading_queued", assessment_id=result["assessment_id"])
        return json_response(status_code, result, settings, correlation_id=correlation_id)
    except Exception as error:  # noqa: BLE001 - every failure becomes a generic response
        return fail(error, event, context, logger, correlation_id, settings)
