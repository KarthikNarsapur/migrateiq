"""Application errors and the generic responses clients see.

Clients get a fixed code, a fixed message and a correlation ID. The internal reason, the
exception text, class names and stack traces never leave the process; they go to the
structured log only.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from typing import Any

_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9-]{8,64}", re.ASCII)


class AppError(Exception):
    """Base class. `reason` is a short internal slug for logs, never shown to clients."""

    status_code = 500
    code = "internal_error"
    public_message = "Internal server error"
    retry_after_seconds: int | None = None

    def __init__(self, reason: str | None = None) -> None:
        super().__init__(self.code)
        self.reason = reason


class ValidationError(AppError):
    status_code = 400
    code = "validation_error"
    public_message = "Invalid request"


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"
    public_message = "Authentication required"


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"
    public_message = "Access denied"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    public_message = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    public_message = "Request conflicts with the current state"


class ReadingInProgressError(ConflictError):
    """The connected account is being read already. A second reading would cost again."""

    code = "reading_in_progress"
    public_message = "This account is being read already"


class AzureNotAvailableError(ValidationError):
    """Azure connections are switched off: this deployment has no queues for them."""

    code = "azure_not_available"
    public_message = "Connecting Azure is not available"


class IdsMissingError(ValidationError):
    """A test of an Azure connection that has no directory and application ID yet."""

    code = "ids_missing"
    public_message = "Enter the directory ID and the application ID"


class InvalidIdsError(ValidationError):
    code = "invalid_ids"
    public_message = "The directory ID or the application ID is not valid"


class IdsFixedError(ConflictError):
    """The Azure connection worked once, so its IDs can not be replaced any more."""

    code = "ids_fixed"
    public_message = "The IDs of a connection that worked cannot be changed"


class TooManyConnectionsError(ConflictError):
    """For a new Azure connection. A new AWS one gets the code of ConflictError, as before."""

    code = "too_many_connections"
    public_message = "The limit of connections is reached"


class LimitReachedError(AppError):
    """The tenant used up what it may do in one hour or one day."""

    status_code = 429
    code = "limit_reached"
    public_message = "The limit for this is reached. Try again later"


class ResultExpiredError(AppError):
    """The stored result was removed on purpose (the bucket lifecycle expired it).

    410 and not 404: 404 means an unknown assessment, or one that belongs to someone else, and
    those two must stay indistinguishable. 410 is permanent, so a client stops retrying and can
    offer to run the assessment again. It is not a 5xx because nothing is wrong on the server.
    """

    status_code = 410
    code = "result_expired"
    public_message = (
        "The result is no longer available. Upload the file again to run a new assessment."
    )


class ItemExistsError(ConflictError):
    """A create was refused because the item already exists."""


class ServiceUnavailableError(AppError):
    """Nothing is wrong with the request; try again shortly. Used for time budget and outages."""

    status_code = 503
    code = "service_unavailable"
    public_message = "The service is temporarily unavailable. Try again shortly."
    retry_after_seconds = 5


class BudgetExceededError(ServiceUnavailableError):
    """The request ran out of its time budget before it could finish safely."""


class InternalError(AppError):
    status_code = 500
    code = "internal_error"
    public_message = "Internal server error"


class TenantIsolationError(InternalError):
    """A read returned data that does not belong to the calling tenant.

    Clients see a generic internal error. The repository logs the distinct event
    `tenant_isolation_violation` before raising this.
    """


def _valid_request_id(value: object) -> str | None:
    if isinstance(value, str) and _REQUEST_ID_PATTERN.fullmatch(value):
        return value
    return None


def get_correlation_id(event: object, context: object) -> str:
    """Return a server-side correlation ID.

    Order: API Gateway request ID, then the Lambda request ID, then a new UUID. A value
    supplied by the client (for example an X-Correlation-Id header) is never used, because
    it would let a caller choose what appears in the logs.
    """
    if isinstance(event, Mapping):
        request_context = event.get("requestContext")
        if isinstance(request_context, Mapping):
            found = _valid_request_id(request_context.get("requestId"))
            if found:
                return found
    found = _valid_request_id(getattr(context, "aws_request_id", None))
    if found:
        return found
    return str(uuid.uuid4())


def error_response(
    exc: BaseException,
    event: object = None,
    context: object = None,
    *,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Build an API Gateway proxy response for any exception, with nothing internal in it."""
    error = exc if isinstance(exc, AppError) else InternalError("unhandled_exception")
    correlation_id = correlation_id or get_correlation_id(event, context)
    body = {
        "error": {
            "code": error.code,
            "message": error.public_message,
            "correlation_id": correlation_id,
        }
    }
    headers = {
        "Content-Type": "application/json",
        "X-Content-Type-Options": "nosniff",
        "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
        "Cache-Control": "no-store",
        "X-Correlation-Id": correlation_id,
    }
    if error.retry_after_seconds is not None:
        headers["Retry-After"] = str(error.retry_after_seconds)
    return {"statusCode": error.status_code, "headers": headers, "body": json.dumps(body)}
