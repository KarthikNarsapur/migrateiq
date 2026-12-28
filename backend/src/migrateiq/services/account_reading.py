"""Test a connection and read a connected account. Only the two functions with the reader's role
run this: they alone may sign in to a customer's account (docs/aws-connect-design.md).

A reading is never repeated by itself, because the customer pays for some of the calls. The
message that sets `reading_started_at` reads; any other finds it set and reads nothing. Whatever
goes wrong after that ends the assessment as FAILED with one of the fixed codes of AccessProblem.
If the function itself is stopped, its message comes back after the time that a reading can take,
and then only marks the assessment as FAILED.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from migrateiq.common.deadline import Deadline
from migrateiq.common.queue_message import KIND_READ, QueueMessage
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import STATUS_ATTRIBUTE, VIOLATION_EVENT, TenantRepository
from migrateiq.services.account_access import (
    AccessError,
    AccessProblem,
    Credentials,
    collect,
    sign_in,
)
from migrateiq.services.connections import (
    CONNECTED,
    REFUSED,
    TESTING,
    UNTESTED,
    connection_sk,
    is_aws,
)
from migrateiq.services.models import (
    COMPLETED_AT_FORMAT,
    CONNECTION_ATTRIBUTE,
    JSON_TYPE,
    READ_AT_ATTRIBUTE,
    READING_STARTED_ATTRIBUTE,
    AssessmentStatus,
    assessment_sk,
    has_prefix,
    upload_prefix,
    utc_now,
)
from migrateiq.services.processing import retention_attributes, settle

COLLECT_SECONDS = 720.0
# Left after the collector's time limit, to write the file and the state.
FINISH_SECONDS = 45.0
FINISH_ATTEMPTS = 3
# No reading runs longer than the function (840 seconds, infra/modules/api/main.tf).
STARTED_LONG_AGO_SECONDS = 900
# Logged when the customer's role refused us or lets others in. infra/modules/alarms matches it.
REFUSED_EVENT = "connection_refused"
# Logged when the message of an Azure connection reached this function, which must not happen.
WRONG_KIND_EVENT = "connection_of_another_kind"

_REFUSALS = {AccessProblem.ROLE_REFUSED, AccessProblem.EXTERNAL_ID_NOT_REQUIRED}


def _now() -> str:
    return utc_now().strftime(COMPLETED_AT_FORMAT)


def _sign_in(sts: Any, connection: dict[str, Any], own_account: str, logger: Any) -> Credentials:
    try:
        return sign_in(
            sts,
            account_id=connection["account_id"],
            external_id=connection["external_id"],
            own_account=own_account,
        )
    except AccessError as error:
        if error.problem in _REFUSALS:
            logger.warning(REFUSED_EVENT, reason=str(error.problem))
        raise


def _test(
    connection_id: str, repo: TenantRepository, sts: Any, own_account: str, logger: Any
) -> None:
    sk = connection_sk(connection_id)
    connection = repo.get_item(sk)
    if connection is None or connection.get(STATUS_ATTRIBUTE) != TESTING:
        return  # disconnected, or a second message for a test that is done
    if not is_aws(connection):  # it stays as it is: only its own function may store a result
        logger.error(WRONG_KIND_EVENT)
        return
    status, problem = CONNECTED, None
    try:
        _sign_in(sts, connection, own_account, logger)
    except AccessError as error:
        status = REFUSED if error.problem in _REFUSALS else UNTESTED
        problem = str(error.problem)
    repo.transition_status(
        sk, expected=TESTING, new=status, attributes={"tested_at": _now(), "problem": problem}
    )
    logger.info("connection_tested", status=status)


def _long_ago(started: object) -> bool:
    try:
        then = datetime.strptime(str(started), COMPLETED_AT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return True
    return (utc_now() - then).total_seconds() > STARTED_LONG_AGO_SECONDS


def _read(
    message: QueueMessage,
    repo: TenantRepository,
    sts: Any,
    s3: Any,
    settings: Settings,
    own_account: str,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
) -> None:
    sk = assessment_sk(message.record_id)

    def fail(problem: AccessProblem, exit_code: int | None = None) -> None:
        logger.warning("account_reading_failed", reason=str(problem), exit_code=exit_code)
        reason = {"failed_reason": str(problem)}
        settle(
            repo, sk, AssessmentStatus.FAILED, reason, settings, expected=AssessmentStatus.READING
        )

    item = repo.get_item(sk)
    if item is None or item.get(STATUS_ATTRIBUTE) != AssessmentStatus.READING:
        return  # expired in the queue, or a second message for a reading that is done
    started = item.get(READING_STARTED_ATTRIBUTE)
    if started is not None:
        if _long_ago(started):
            fail(AccessProblem.TRY_AGAIN)
        return
    if not repo.replace_attribute_if(
        sk,
        status=AssessmentStatus.READING.value,
        attribute=READING_STARTED_ATTRIBUTE,
        expected=None,
        new=_now(),
    ):
        return  # another message was first

    try:
        key = item.get("upload_key")
        if not has_prefix(key, upload_prefix(message.tenant.tenant_id, message.record_id)):
            logger.error(
                VIOLATION_EVENT,
                tenant_id=message.tenant.tenant_id,
                correlation_id=correlation_id,
                operation="read_account",
            )
            raise AccessError(AccessProblem.NOT_READ)
        connection = repo.get_item(connection_sk(str(item.get(CONNECTION_ATTRIBUTE))))
        if connection is None:
            raise AccessError(AccessProblem.CONNECTION_GONE)
        if not is_aws(connection):
            logger.error(WRONG_KIND_EVENT)
            raise AccessError(AccessProblem.NOT_READ)
        try:
            credentials = _sign_in(sts, connection, own_account, logger)
        except AccessError as error:
            if error.problem in _REFUSALS:
                repo.transition_status(
                    connection_sk(item[CONNECTION_ATTRIBUTE]),
                    expected=CONNECTED,
                    new=REFUSED,
                    attributes={"tested_at": _now(), "problem": str(error.problem)},
                )
            raise
        seconds = min(COLLECT_SECONDS, deadline.remaining() - FINISH_SECONDS)
        data = collect(credentials, label=connection["label"], seconds=seconds)
        latest = repo.get_item(sk)
        if latest is None or latest.get(STATUS_ATTRIBUTE) != AssessmentStatus.READING:
            return  # it ended meanwhile, so nothing may be written for it
        s3.put_object(
            Bucket=settings.upload_bucket,
            Key=key,
            Body=data,
            ContentType=JSON_TYPE,
            ServerSideEncryption="aws:kms",
            SSEKMSKeyId=settings.data_kms_key_arn,
        )
    except AccessError as error:
        fail(error.problem, error.exit_code)
        return
    except Exception as error:  # noqa: BLE001 - never read again: the customer pays for it
        # The type only: an error from AWS can hold names and account IDs.
        logger.error("account_reading_crashed", error_type=type(error).__name__)
        fail(AccessProblem.TRY_AGAIN)
        return
    for attempt in range(FINISH_ATTEMPTS):  # the customer has paid for this reading
        try:
            won = repo.transition_status(
                sk,
                expected=AssessmentStatus.READING.value,
                new=AssessmentStatus.UPLOAD_PENDING.value,
                attributes={READ_AT_ATTRIBUTE: _now(), **retention_attributes(settings)},
            )
            break
        except Exception:  # noqa: BLE001 - the last one goes to the handler
            if attempt == FINISH_ATTEMPTS - 1:
                raise
            time.sleep(1)
    if won:
        logger.info("account_read", size=len(data))


def handle_account_message(
    *,
    message: QueueMessage,
    repo: TenantRepository,
    sts: Any,
    s3: Any,
    settings: Settings,
    own_account: str,
    deadline: Deadline,
    logger: Any,
    correlation_id: str,
) -> None:
    if message.kind == KIND_READ:
        _read(message, repo, sts, s3, settings, own_account, deadline, logger, correlation_id)
    else:
        _test(message.record_id, repo, sts, own_account, logger)
