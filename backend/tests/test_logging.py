from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import LogCapture, make_event
from migrateiq.common.logging import (
    REDACTED,
    bind_request_context,
    log_request_summary,
    sanitize,
)

# Fake secrets are assembled at runtime so that no secret-shaped literal sits in the repository.
FAKE_JWT = ".".join(["eyJ" + "hbGciOiJub25lIn0", "eyJ" + "zdWIiOiJ4In0", "c2ln" + "bmF0dXJl"])
FAKE_AWS_KEY_ID = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_EMAIL = "someone" + "@" + "example.org"


class TestStructure:
    def test_output_is_json_lines_with_the_standard_fields(self, log_capture: LogCapture) -> None:
        log_capture.logger.info("hello", step="one")
        (record,) = log_capture.records
        assert record["message"] == "hello"
        assert record["level"] == "INFO"
        assert record["service"].startswith("test-")
        assert record["step"] == "one"

    def test_correlation_and_tenant_ids_are_bound_once(self, log_capture: LogCapture) -> None:
        event = make_event({"custom:tenant_id": "tenant-a"}, request_id="req-12345678")
        correlation_id = bind_request_context(log_capture.logger, event, None, tenant_id="tenant-a")
        log_capture.logger.info("first")
        log_capture.logger.info("second")
        assert correlation_id == "req-12345678"
        for record in log_capture.records:
            assert record["correlation_id"] == "req-12345678"
            assert record["tenant_id"] == "tenant-a"


class TestKeyRedaction:
    @pytest.mark.parametrize(
        "key",
        [
            "authorization",
            "Authorization",
            "token",
            "id_token",
            "access_token",
            "refresh_token",
            "idToken",
            "password",
            "new_password",
            "secret",
            "client_secret",
            "api_key",
            "x-api-key",
            "cookie",
            "Set-Cookie",
            "email",
            "Email",
            "phone_number",
            "given_name",
            "family_name",
            "username",
            "sub",
        ],
    )
    def test_sensitive_keys_are_redacted(self, log_capture: LogCapture, key: str) -> None:
        log_capture.logger.info("request", extra={key: "visible-value-123"})
        assert "visible-value-123" not in log_capture.text
        assert REDACTED in log_capture.text

    def test_nested_values_are_redacted(self, log_capture: LogCapture) -> None:
        payload = {
            "headers": {"Authorization": "Bearer visible-value-123", "Accept": "text/plain"},
            "claims": [{"email": "visible-value-123"}, {"tenant_id": "tenant-a"}],
            "user": {"name": "visible-value-123"},
        }
        log_capture.logger.info("request", extra={"context": payload})
        assert "visible-value-123" not in log_capture.text
        assert "text/plain" in log_capture.text
        assert "tenant-a" in log_capture.text

    def test_safe_keys_are_not_redacted(self, log_capture: LogCapture) -> None:
        log_capture.logger.info("done", extra={"tenant_id": "tenant-a", "item_count": 3})
        (record,) = log_capture.records
        assert record["tenant_id"] == "tenant-a"
        assert record["item_count"] == 3


class TestValueMasking:
    def test_secrets_inside_strings_are_masked(self, log_capture: LogCapture) -> None:
        log_capture.logger.info(
            f"token {FAKE_JWT} key {FAKE_AWS_KEY_ID} mail {FAKE_EMAIL} Bearer abc.def-ghi"
        )
        log_capture.logger.info("extra", extra={"detail": f"user {FAKE_EMAIL} sent {FAKE_JWT}"})
        for secret in (FAKE_JWT, FAKE_AWS_KEY_ID, FAKE_EMAIL, "abc.def-ghi"):
            assert secret not in log_capture.text

    def test_formatted_message_arguments_are_masked(self, log_capture: LogCapture) -> None:
        log_capture.logger.info("login by %s", FAKE_EMAIL)
        assert FAKE_EMAIL not in log_capture.text

    def test_exception_text_is_masked(self, log_capture: LogCapture) -> None:
        try:
            raise ValueError(f"failed for {FAKE_EMAIL} with {FAKE_JWT}")
        except ValueError:
            log_capture.logger.exception("handler failed")
        assert FAKE_EMAIL not in log_capture.text
        assert FAKE_JWT not in log_capture.text

    def test_long_strings_are_truncated(self, log_capture: LogCapture) -> None:
        log_capture.logger.info("upload", extra={"content": "x" * 5000})
        assert "x" * 300 not in log_capture.text
        assert "truncated" in log_capture.text

    def test_bytes_are_never_logged(self, log_capture: LogCapture) -> None:
        log_capture.logger.info("upload", extra={"payload": b"PK\x03\x04 spreadsheet bytes"})
        assert "spreadsheet" not in log_capture.text
        assert "<bytes len=" in log_capture.text

    def test_odd_values_do_not_crash_logging(self, log_capture: LogCapture) -> None:
        class Weird:
            def __repr__(self) -> str:
                return f"Weird({FAKE_EMAIL})"

        log_capture.logger.info(
            "odd", extra={"obj": Weird(), "set": {1, 2}, "nested": {5: "int key"}, "none": None}
        )
        assert FAKE_EMAIL not in log_capture.text
        assert log_capture.records  # still produced valid JSON

    def test_deep_nesting_is_bounded(self) -> None:
        value: Any = "leaf"
        for _ in range(50):
            value = {"next": value}
        assert "leaf" not in json.dumps(sanitize(value))


class TestRequestSummary:
    def test_only_allow_listed_fields_are_logged(self, log_capture: LogCapture) -> None:
        event = make_event(
            {
                "custom:tenant_id": "tenant-a",
                "email": FAKE_EMAIL,
                "sub": "user-sub-123",
                "given_name": "Visible",
            },
            body=json.dumps({"password": "visible-value-123", "file": "cell contents"}),
            headers={"Authorization": "Bearer " + FAKE_JWT, "Cookie": "session=visible-value-123"},
            queryStringParameters={"q": "visible-value-123"},
        )
        correlation_id = bind_request_context(log_capture.logger, event, None, tenant_id="tenant-a")
        log_request_summary(log_capture.logger, event, correlation_id)
        (record,) = log_capture.records
        assert record["message"] == "request_received"
        assert record["http_method"] == "GET"
        assert record["resource"] == "/assessments/{id}"
        assert record["tenant_id"] == "tenant-a"
        for leaked in (
            FAKE_EMAIL,
            "user-sub-123",
            "Visible",
            "visible-value-123",
            "cell contents",
            FAKE_JWT,
        ):
            assert leaked not in log_capture.text

    def test_hostile_values_in_the_summary_are_neutralised(self, log_capture: LogCapture) -> None:
        event = make_event({}, httpMethod="GET\nINJECTED", resource="/x" + "y" * 1000)
        log_request_summary(log_capture.logger, event, "req-12345678")
        assert len(log_capture.records) == 1  # a newline did not create a second log line
        assert "y" * 300 not in log_capture.text


class TestStaticRules:
    def test_log_event_is_never_enabled(self) -> None:
        """Powertools log_event=True would write the whole event, tokens included, to the log."""
        source_root = Path(__file__).resolve().parents[1] / "src"
        offenders = [
            str(path)
            for path in source_root.rglob("*.py")
            if "log_event=True" in path.read_text(encoding="utf-8")
        ]
        assert offenders == []

    def test_sanitize_is_pure(self) -> None:
        original = {"token": "visible-value-123", "n": 1}
        assert sanitize(original)["token"] == REDACTED
        assert original["token"] == "visible-value-123"
