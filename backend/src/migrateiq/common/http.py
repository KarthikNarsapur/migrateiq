"""API Gateway proxy plumbing: request body, path parameter, responses and error mapping.

This is the only module that reads the raw request. It reads three parts only, the JSON body,
the path parameters and the HTTP method, and it validates them strictly. It never reads the
tenant or any user identity: that comes from common.auth.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from migrateiq.common.errors import AppError, ValidationError, error_response
from migrateiq.common.settings import Settings, allowed_origin_only

MAX_BODY_BYTES = 4096
# Lets the browser read these on a cross-origin response (CORS hides them otherwise).
EXPOSE_HEADERS = "X-Correlation-Id, Retry-After"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_: str) -> Any:
    raise ValueError("non-finite number")


def parse_json_body(event: object) -> dict[str, Any]:
    """The request body as a JSON object. Anything else is a validation error."""
    if not isinstance(event, Mapping):
        raise ValidationError("invalid_event")
    if event.get("isBase64Encoded") is True:
        raise ValidationError("base64_body")
    raw = event.get("body")
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError("missing_body")
    if len(raw) > MAX_BODY_BYTES:
        raise ValidationError("body_too_large")
    try:
        if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
            raise ValidationError("body_too_large")
        parsed = json.loads(
            raw, object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise ValidationError("invalid_json") from None
    if not isinstance(parsed, dict):
        raise ValidationError("body_not_an_object")
    return parsed


def request_route(event: object, choices: frozenset[str]) -> str:
    """Method and path template, such as "GET /connections": one that the function serves."""
    given = event if isinstance(event, Mapping) else {}
    value = f"{given.get('httpMethod')} {given.get('resource')}"
    if value not in choices:
        raise ValidationError("invalid_route")
    return value


def path_parameter(event: object, name: str) -> str:
    """A path parameter that must be a canonical lower-case UUID."""
    parameters = event.get("pathParameters") if isinstance(event, Mapping) else None
    value = parameters.get(name) if isinstance(parameters, Mapping) else None
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise ValidationError("invalid_path_parameter")
    return value


def path_choice(event: object, name: str, choices: frozenset[str]) -> str:
    """A path parameter that must be exactly one of a fixed set of values (case sensitive)."""
    parameters = event.get("pathParameters") if isinstance(event, Mapping) else None
    value = parameters.get(name) if isinstance(parameters, Mapping) else None
    if not isinstance(value, str) or value not in choices:
        raise ValidationError("invalid_path_parameter")
    return value


def _json_default(value: object) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    raise TypeError("value is not JSON serialisable")


def _headers(
    settings: Settings | None, correlation_id: str | None, extra: Mapping[str, str] | None
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    }
    if correlation_id:
        headers["X-Correlation-Id"] = correlation_id
    if settings is not None:
        headers["Access-Control-Allow-Origin"] = settings.allowed_origin
        headers["Access-Control-Expose-Headers"] = EXPOSE_HEADERS
        headers["Vary"] = "Origin"
    headers.update(extra or {})
    return headers


def json_response(
    status_code: int,
    body: Any,
    settings: Settings | None,
    *,
    correlation_id: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": _headers(settings, correlation_id, headers),
        "body": json.dumps(body, separators=(",", ":"), default=_json_default),
    }


def fail(
    error: BaseException,
    event: object,
    context: object,
    logger: Any,
    correlation_id: str,
    settings: Settings | None,
) -> dict[str, Any]:
    """Log the failure and return a generic response. Never raises, never leaks detail."""
    if isinstance(error, AppError):
        log = logger.error if error.status_code >= 500 else logger.warning
        log("request_failed", error_code=error.code, error_reason=error.reason)
    else:
        logger.exception("request_crashed")
    response = error_response(error, event, context, correlation_id=correlation_id)
    origin = settings.allowed_origin if settings is not None else allowed_origin_only()
    if origin is not None:
        response["headers"]["Access-Control-Allow-Origin"] = origin
        response["headers"]["Access-Control-Expose-Headers"] = EXPOSE_HEADERS
        response["headers"]["Vary"] = "Origin"
    return response
