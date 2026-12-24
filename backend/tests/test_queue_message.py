"""The queue message schema: what the producer writes is exactly what the worker accepts."""

from __future__ import annotations

import json
import uuid

import pytest

from migrateiq.common.auth import TenantContext
from migrateiq.common.queue_message import (
    WORK_KINDS,
    MalformedMessageError,
    decode_message,
    encode_message,
    read_record,
    sqs_records,
)

AID = str(uuid.uuid4())


def test_a_round_trip_keeps_the_tenant_assessment_and_kind() -> None:
    body = encode_message("process", TenantContext("tenant-a"), AID)
    assert json.loads(body) == {
        "v": 1,
        "kind": "process",
        "tenant_id": "tenant-a",
        "assessment_id": AID,
    }
    message = decode_message(body, WORK_KINDS)
    assert (message.kind, message.tenant.tenant_id, message.record_id) == (
        "process",
        "tenant-a",
        AID,
    )


def test_the_encoder_refuses_what_the_decoder_would_refuse() -> None:
    with pytest.raises(ValueError):
        encode_message("other", TenantContext("tenant-a"), AID)
    with pytest.raises(ValueError):
        encode_message("process", TenantContext("tenant-a"), "not-a-uuid")


@pytest.mark.parametrize("body", [None, 5, b"{}", "", "{", "NaN", '{"v":NaN}', "[" * 5000])
def test_garbage_is_rejected_with_a_fixed_reason(body: object) -> None:
    with pytest.raises(MalformedMessageError) as caught:
        decode_message(body, WORK_KINDS)
    assert caught.value.reason in {"body_size", "invalid_json", "fields"}


def test_upper_case_assessment_ids_are_not_canonical() -> None:
    body = encode_message("process", TenantContext("tenant-a"), AID).replace(AID, AID.upper())
    with pytest.raises(MalformedMessageError):
        decode_message(body, WORK_KINDS)


def test_read_record_defaults_a_missing_receive_count_to_the_first_delivery() -> None:
    record = read_record({"messageId": "abc-1", "body": "x"})
    assert (record.message_id, record.receive_count) == ("abc-1", 1)
    record = read_record(
        {"messageId": "abc-1", "body": "x", "attributes": {"ApproximateReceiveCount": "7"}}
    )
    assert record.receive_count == 7
    odd = read_record(
        {"messageId": "abc-1", "body": "x", "attributes": {"ApproximateReceiveCount": "-3"}}
    )
    assert odd.receive_count == 1


@pytest.mark.parametrize("record", [{}, {"messageId": ""}, {"messageId": "a b"}, {"messageId": 3}])
def test_a_record_needs_a_plain_message_id(record: dict[str, object]) -> None:
    with pytest.raises(MalformedMessageError):
        read_record(record)


def test_the_batch_size_is_bounded() -> None:
    with pytest.raises(MalformedMessageError):
        sqs_records({"Records": [{}] * 11})
