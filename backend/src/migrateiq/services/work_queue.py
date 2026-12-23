"""Sending work to the queue. The only place services talk to SQS.

Messages carry the tenant and the ID of one record and nothing else (see common.queue_message).
SQS caps a delay at 15 minutes, which is why an expiry check re-sends itself until it is due.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import InternalError
from migrateiq.common.queue_message import (
    KIND_EXPIRE,
    KIND_PROCESS,
    KIND_READ,
    KIND_TEST,
    encode_message,
)
from migrateiq.common.settings import Settings

MAX_DELAY_SECONDS = 900


class WorkQueue:
    def __init__(self, sqs: Any, settings: Settings) -> None:
        if settings.queue_url is None:
            raise InternalError("invalid_setting:QUEUE_URL")
        self._sqs = sqs
        self._url = settings.queue_url

    def _send(self, kind: str, tenant: TenantContext, assessment_id: str, delay: int) -> None:
        self._sqs.send_message(
            QueueUrl=self._url,
            MessageBody=encode_message(kind, tenant, assessment_id),
            DelaySeconds=max(0, min(delay, MAX_DELAY_SECONDS)),
        )

    def send_process(self, tenant: TenantContext, assessment_id: str) -> None:
        self._send(KIND_PROCESS, tenant, assessment_id, 0)

    def send_expiry_check(
        self, tenant: TenantContext, assessment_id: str, delay_seconds: int
    ) -> None:
        self._send(KIND_EXPIRE, tenant, assessment_id, delay_seconds)


class AccountQueues:
    """Work for the functions that sign in to connected AWS accounts. A test has a queue of its
    own, so that it never waits behind a reading."""

    def __init__(self, sqs: Any, settings: Settings) -> None:
        if settings.reads_queue_url is None or settings.tests_queue_url is None:
            raise InternalError("invalid_setting:READS_QUEUE_URL")
        self._sqs = sqs
        self._reads = settings.reads_queue_url
        self._tests = settings.tests_queue_url

    def send_read(self, tenant: TenantContext, assessment_id: str) -> None:
        self._sqs.send_message(
            QueueUrl=self._reads, MessageBody=encode_message(KIND_READ, tenant, assessment_id)
        )

    def send_test(self, tenant: TenantContext, connection_id: str) -> None:
        self._sqs.send_message(
            QueueUrl=self._tests, MessageBody=encode_message(KIND_TEST, tenant, connection_id)
        )
