"""What the queue worker does with one message, and what it does when that keeps failing.

A message either finishes (the function returns) or raises. The handler turns a raise into a
partial-batch failure, so SQS redelivers after the visibility timeout, and the queue's redrive
policy moves it to the dead-letter queue after `queue_max_receives` deliveries. On the last
delivery `give_up` marks the assessment FAILED first, so a poison message ends in a visible
terminal state instead of leaving the client polling a QUEUED assessment forever.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from migrateiq.common.deadline import Deadline
from migrateiq.common.queue_message import KIND_EXPIRE, KIND_PROCESS, QueueMessage
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, TenantRepository
from migrateiq.core.pricing import PricingProvider
from migrateiq.services.expiry import expire_if_stale
from migrateiq.services.models import TERMINAL, AssessmentStatus, assessment_sk
from migrateiq.services.processing import process_assessment, settle
from migrateiq.services.work_queue import WorkQueue


def handle_message(
    *,
    message: QueueMessage,
    repo: TenantRepository,
    s3: Any,
    queue: WorkQueue,
    settings: Settings,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
    provider_factory: Callable[[str], PricingProvider],
) -> None:
    if message.kind == KIND_PROCESS:
        process_assessment(
            tenant=message.tenant,
            assessment_id=message.assessment_id,
            repo=repo,
            s3=s3,
            settings=settings,
            deadline=deadline,
            logger=logger,
            correlation_id=correlation_id,
            provider_factory=provider_factory,
        )
    elif message.kind == KIND_EXPIRE:
        expire_if_stale(
            tenant=message.tenant,
            assessment_id=message.assessment_id,
            repo=repo,
            queue=queue,
            settings=settings,
            logger=logger,
        )


def give_up(
    *, message: QueueMessage, repo: TenantRepository, settings: Settings, logger: Any
) -> None:
    """Last delivery failed: end a still-queued assessment as FAILED. Expiry checks just stop."""
    if message.kind != KIND_PROCESS:
        return
    sk = assessment_sk(message.assessment_id)
    item = repo.get_item(sk)
    if item is None or item.get(STATUS_ATTRIBUTE) in TERMINAL:
        return
    if item.get(STATUS_ATTRIBUTE) == AssessmentStatus.QUEUED:
        settle(repo, sk, AssessmentStatus.FAILED, {"failed_reason": "gave_up"}, settings)
        logger.error("assessment_failed", reason="gave_up")
