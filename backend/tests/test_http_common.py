"""Settings, request body parsing, the time budget, AWS client configuration, responses."""

from __future__ import annotations

import json
from typing import Any

import pytest

from api_helpers import ENVIRONMENT, KMS_ARN, ORIGIN, FakeContext, api_event
from migrateiq.common import aws, deadline
from migrateiq.common.deadline import BudgetExceededError, Deadline
from migrateiq.common.errors import (
    InternalError,
    ServiceUnavailableError,
    ValidationError,
    error_response,
)
from migrateiq.common.http import (
    MAX_BODY_BYTES,
    json_response,
    parse_json_body,
    path_choice,
    path_parameter,
)
from migrateiq.common.settings import Settings, load_settings


class TestSettings:
    def test_valid(self) -> None:
        settings = load_settings(ENVIRONMENT)
        assert isinstance(settings, Settings)
        assert settings.data_kms_key_arn == KMS_ARN
        assert settings.allowed_origin == ORIGIN

    @pytest.mark.parametrize("name", list(ENVIRONMENT))
    def test_every_variable_is_required(self, name: str) -> None:
        env = {k: v for k, v in ENVIRONMENT.items() if k != name}
        with pytest.raises(InternalError):
            load_settings(env)

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("UPLOAD_BUCKET", "Has_Upper"),
            ("UPLOAD_BUCKET", "ab"),
            ("REPORTS_BUCKET", "bucket with space"),
            ("TABLE_NAME", ""),
            ("TABLE_NAME", "x" * 300),
            ("DATA_KMS_KEY_ARN", "alias/migrateiq-dev-data"),
            ("DATA_KMS_KEY_ARN", "arn:aws:s3:::bucket"),
            ("ALLOWED_ORIGIN", "http://app.example.test"),
            ("ALLOWED_ORIGIN", "*"),
            ("ALLOWED_ORIGIN", "https://app.example.test/path"),
            ("ALLOWED_ORIGIN", "https://*.example.test"),
        ],
    )
    def test_invalid_values_are_refused(self, name: str, value: str) -> None:
        with pytest.raises(InternalError):
            load_settings({**ENVIRONMENT, name: value})

    def test_reads_the_process_environment_by_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, value in ENVIRONMENT.items():
            monkeypatch.setenv(name, value)
        assert load_settings().table_name == ENVIRONMENT["TABLE_NAME"]


class TestParseJsonBody:
    def test_a_valid_object(self) -> None:
        assert parse_json_body(api_event(body={"a": 1})) == {"a": 1}

    @pytest.mark.parametrize(
        "event_kwargs",
        [
            {"body": None},
            {"raw_body": ""},
            {"raw_body": "   "},
            {"raw_body": "{not json"},
            {"raw_body": "[1, 2]"},
            {"raw_body": '"text"'},
            {"raw_body": "null"},
            {"raw_body": "12"},
            {"raw_body": '{"a": 1, "a": 2}'},
            {"raw_body": '{"a": NaN}'},
            {"raw_body": "x" * (MAX_BODY_BYTES + 1)},
            {"raw_body": '{"a": "' + "x" * MAX_BODY_BYTES + '"}'},
            {"raw_body": "é" * MAX_BODY_BYTES},
            {"raw_body": '{"a": 1}', "base64": True},
        ],
    )
    def test_bad_bodies_are_validation_errors(self, event_kwargs: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            parse_json_body(api_event(**event_kwargs))

    def test_a_non_string_body_is_a_validation_error(self) -> None:
        event = api_event()
        event["body"] = {"a": 1}
        with pytest.raises(ValidationError):
            parse_json_body(event)

    def test_deeply_nested_json_does_not_crash(self) -> None:
        nested = "[" * 5000 + "]" * 5000
        with pytest.raises(ValidationError):
            parse_json_body(api_event(raw_body=nested))

    def test_errors_never_echo_the_body(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            parse_json_body(api_event(raw_body="SECRET-MARKER-123 {"))
        assert "SECRET-MARKER-123" not in str(excinfo.value)
        assert "SECRET-MARKER-123" not in repr(excinfo.value.reason)


class TestPathParameter:
    GOOD = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"

    def test_a_valid_uuid(self) -> None:
        assert (
            path_parameter(api_event(path={"assessment_id": self.GOOD}), "assessment_id")
            == self.GOOD
        )

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "x",
            "3f2504e0-4f89-41d3-9a0c-0305e82c330",
            "3F2504E0-4F89-41D3-9A0C-0305E82C3301",
            "3f2504e04f8941d39a0c0305e82c3301",
            "../etc/passwd",
            "3f2504e0-4f89-41d3-9a0c-0305e82c3301/x",
            "3f2504e0-4f89-41d3-9a0c-0305e82c3301\n",
            "ASSESSMENT#1",
            "tenant-b",
            7,
            None,
        ],
    )
    def test_anything_but_a_canonical_lowercase_uuid_is_refused(self, value: Any) -> None:
        with pytest.raises(ValidationError):
            path_parameter(api_event(path={"assessment_id": value}), "assessment_id")

    def test_missing_path_parameters(self) -> None:
        with pytest.raises(ValidationError):
            path_parameter(api_event(path=None), "assessment_id")
        with pytest.raises(ValidationError):
            path_parameter(api_event(path={}), "assessment_id")


class TestPathChoice:
    CHOICES = frozenset({"pdf", "csv"})

    @pytest.mark.parametrize("value", ["pdf", "csv"])
    def test_an_allowed_value(self, value: str) -> None:
        event = api_event(path={"report_format": value})
        assert path_choice(event, "report_format", self.CHOICES) == value

    @pytest.mark.parametrize(
        "value", ["", "PDF", "pdf ", " csv", "pdf\n", "xlsx", "pdf/x", "../pdf", 1, None, ["pdf"]]
    )
    def test_anything_else_is_refused(self, value: Any) -> None:
        with pytest.raises(ValidationError):
            path_choice(api_event(path={"report_format": value}), "report_format", self.CHOICES)

    def test_missing_path_parameters(self) -> None:
        for path in (None, {}, {"assessment_id": "pdf"}):
            with pytest.raises(ValidationError):
                path_choice(api_event(path=path), "report_format", self.CHOICES)


class TestResponses:
    def test_a_success_response(self) -> None:
        response = json_response(200, {"ok": True}, load_settings(ENVIRONMENT))
        assert response["statusCode"] == 200
        assert json.loads(response["body"]) == {"ok": True}
        headers = response["headers"]
        assert headers["Content-Type"] == "application/json"
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Strict-Transport-Security"] == "max-age=63072000; includeSubDomains"
        assert headers["Access-Control-Allow-Origin"] == ORIGIN
        assert headers["Access-Control-Expose-Headers"] == "X-Correlation-Id, Retry-After"
        assert headers["Vary"] == "Origin"

    def test_no_cors_header_without_settings(self) -> None:
        response = json_response(200, {}, None)
        assert "Access-Control-Allow-Origin" not in response["headers"]
        assert "Access-Control-Expose-Headers" not in response["headers"]

    def test_service_unavailable_asks_the_client_to_retry(self) -> None:
        response = error_response(ServiceUnavailableError("x"), api_event())
        assert response["statusCode"] == 503
        assert response["headers"]["Retry-After"] == "5"
        assert json.loads(response["body"])["error"]["code"] == "service_unavailable"


class TestDeadline:
    def test_budget_is_the_smaller_of_25_seconds_and_the_lambda_remainder(self) -> None:
        assert Deadline.from_context(FakeContext(60_000)).budget == pytest.approx(25.0)
        assert Deadline.from_context(FakeContext(10_000)).budget == pytest.approx(8.0)
        assert Deadline.from_context(None).budget == pytest.approx(25.0)

    def test_a_context_with_too_little_time_is_already_expired(self) -> None:
        with pytest.raises(BudgetExceededError):
            Deadline.from_context(FakeContext(1500)).check()

    def test_it_expires_as_the_clock_advances(self, monkeypatch: pytest.MonkeyPatch) -> None:
        now = [100.0]
        monkeypatch.setattr(deadline, "_monotonic", lambda: now[0])
        budget = Deadline(25.0)
        budget.check()
        now[0] += 24.9
        budget.check()
        assert budget.remaining() == pytest.approx(0.1)
        now[0] += 0.2
        with pytest.raises(BudgetExceededError):
            budget.check()

    def test_the_error_is_a_503_with_a_generic_message(self) -> None:
        assert issubclass(BudgetExceededError, ServiceUnavailableError)
        response = error_response(BudgetExceededError("budget"), api_event())
        assert response["statusCode"] == 503
        assert "budget" not in response["body"]


class TestAwsClients:
    def test_s3_client_has_short_timeouts_and_capped_retries(self, api_env: Any) -> None:
        config = api_env.s3.meta.config
        assert config.connect_timeout <= 3
        assert config.read_timeout <= 6
        retries = config.retries
        total = retries.get("total_max_attempts", retries.get("max_attempts", 0) + 1)
        assert total <= 3

    def test_clients_are_cached_until_cleared(self, api_env: Any) -> None:
        assert aws.s3_client(api_env.settings) is api_env.s3
        aws.clear_caches()
        assert aws.s3_client(api_env.settings) is not api_env.s3
