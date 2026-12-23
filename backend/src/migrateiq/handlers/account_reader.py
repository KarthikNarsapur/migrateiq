"""SQS worker that signs in to connected AWS accounts: it tests a connection or reads an account.

Two functions run this handler with the same role, each with a queue of its own, so that a test
never waits behind a reading. As in the other worker, a malformed message is logged and dropped.
Any other failure returns the message to the queue: the service has made sure that no account is
read a second time.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.deadline import Deadline
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.queue_message import (
    ACCOUNT_KINDS,
    MalformedMessageError,
    decode_message,
    read_record,
    sqs_records,
)
from migrateiq.common.settings import load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.account_reading import handle_account_message

logger = get_logger("migrateiq-account-reader")

BUDGET_SECONDS = 900.0  # the function's own time limit is lower and decides


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    failures: list[dict[str, str]] = []
    settings = load_settings()
    own_account = aws.own_account_id(context)
    for raw in sqs_records(event):
        logger.clear_state()  # one record's tenant must never leak into the next record's logs
        logger.append_keys(correlation_id=correlation_id)
        try:
            record = read_record(raw)
            message = decode_message(record.body, ACCOUNT_KINDS)
        except MalformedMessageError as error:
            logger.error("queue_message_rejected", reason=error.reason)
            continue
        logger.append_keys(tenant_id=message.tenant.tenant_id, record_id=message.record_id)
        repo = TenantRepository(
            aws.dynamodb_table(settings),
            message.tenant,
            logger=logger,
            correlation_id=correlation_id,
        )
        try:
            handle_account_message(
                message=message,
                repo=repo,
                sts=aws.sts_client(settings),
                s3=aws.s3_client(settings),
                settings=settings,
                own_account=own_account,
                deadline=Deadline.from_context(context, budget=BUDGET_SECONDS),
                logger=logger,
                correlation_id=correlation_id,
            )
        except Exception as error:  # noqa: BLE001 - reported to SQS, never raised to Lambda
            logger.error("message_crashed", error_type=type(error).__name__)
            failures.append({"itemIdentifier": record.message_id})
    return {"batchItemFailures": failures}
