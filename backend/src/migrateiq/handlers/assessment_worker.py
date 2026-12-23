"""SQS worker: run queued assessments. Messages are data, parsed by common.queue_message.

Like the API handlers this one never indexes the event and never imports boto3. It reads the
records through common.queue_message, which validates the tenant exactly like the JWT claim, and
builds the tenant-scoped repository from that validated context only. A malformed message is
logged with a fixed reason and dropped: retrying it cannot help, and the queue's redrive policy
is not needed for it. Any other failure is reported as a partial-batch failure so SQS redelivers
it, and on the last delivery the assessment is marked FAILED instead.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common import aws
from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import AppError, ServiceUnavailableError
from migrateiq.common.logging import bind_request_context, get_logger
from migrateiq.common.queue_message import (
    WORK_KINDS,
    IncomingRecord,
    MalformedMessageError,
    decode_message,
    read_record,
    sqs_records,
)
from migrateiq.common.settings import Settings, load_settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.pricing_source import get_pricing_provider
from migrateiq.services.work_queue import WorkQueue
from migrateiq.services.worker import give_up, handle_message

logger = get_logger("migrateiq-assessment-worker")

WORKER_BUDGET_SECONDS = 240.0
PRICING_UNAVAILABLE = "pricing_provider_not_available"


def _is_transient_pricing(error: Exception) -> bool:
    return isinstance(error, ServiceUnavailableError) and error.reason == PRICING_UNAVAILABLE


def _process(record: IncomingRecord, settings: Settings, correlation_id: str, context: Any) -> bool:
    """True when the record is finished (done, dropped or given up); False to redeliver it."""
    try:
        message = decode_message(record.body, WORK_KINDS)
    except MalformedMessageError as error:
        logger.error("queue_message_rejected", reason=error.reason)
        return True
    logger.append_keys(tenant_id=message.tenant.tenant_id, assessment_id=message.record_id)
    repo = TenantRepository(
        aws.dynamodb_table(settings),
        message.tenant,
        logger=logger,
        correlation_id=correlation_id,
    )
    try:
        handle_message(
            message=message,
            repo=repo,
            s3=aws.s3_client(settings),
            queue=WorkQueue(aws.sqs_client(settings), settings),
            settings=settings,
            deadline=Deadline.from_context(context, budget=WORKER_BUDGET_SECONDS),
            logger=logger,
            correlation_id=correlation_id,
            provider_factory=get_pricing_provider,
        )
        return True
    except Exception as error:  # noqa: BLE001 - classified below, never raised to Lambda
        # Only the type is logged for a crash: parser and csv errors can carry cell content.
        if isinstance(error, AppError):
            logger.warning("message_failed", error_code=error.code, error_reason=error.reason)
        else:
            logger.error("message_crashed", error_type=type(error).__name__)
        if _is_transient_pricing(error):
            # Not the message's fault: redeliver without spending its attempts or failing it.
            return False
    if record.receive_count < settings.queue_max_receives:
        return False
    try:
        give_up(message=message, repo=repo, settings=settings, logger=logger)
        return True
    except Exception as error:  # noqa: BLE001 - leave it to the redrive policy
        logger.error("give_up_failed", error_type=type(error).__name__)
        return False


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    correlation_id = bind_request_context(logger, event, context)
    failures: list[dict[str, str]] = []
    try:
        settings = load_settings()
        records = sqs_records(event)
    except Exception as error:  # noqa: BLE001 - a bad event or bad configuration
        logger.error("worker_invocation_rejected", error_reason=getattr(error, "reason", None))
        raise
    for raw in records:
        try:
            record = read_record(raw)
        except MalformedMessageError as error:
            logger.error("queue_message_rejected", reason=error.reason)
            continue
        logger.clear_state()  # one record's tenant must never leak into the next record's logs
        logger.append_keys(correlation_id=correlation_id, message_id=record.message_id)
        if not _process(record, settings, correlation_id, context):
            failures.append({"itemIdentifier": record.message_id})
    return {"batchItemFailures": failures}
