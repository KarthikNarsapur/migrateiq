"""Structured logging that never records tokens, file contents or personal data.

Every record passes through `sanitize` before it is serialised. Sensitive keys are redacted,
secret-shaped substrings are masked, long strings are truncated and bytes are never written.
Logging the whole Lambda event (the Powertools log_event option) is forbidden because the event
contains the Authorization header and the claims; use `log_request_summary` instead.

Once per process (a Lambda cold start) the first stdout logger created also writes one
`runtime_versions` record with the boto3 and botocore versions the runtime supplies, so a drift
from the tested pin in requirements-dev.txt is visible in the logs (G-SUP-1). That logger is
whichever module-level `get_logger` runs first on import, often a service's rather than the
handler's, so the record's `service` field may not name the handler.
"""

from __future__ import annotations

import platform
import re
import threading
from collections.abc import Mapping
from typing import IO, Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.logging.formatter import LambdaPowertoolsFormatter

from migrateiq.common.errors import get_correlation_id

REDACTED = "[REDACTED]"
MAX_STRING_LENGTH = 256
MAX_EXCEPTION_LENGTH = 4000
MAX_COLLECTION_ITEMS = 50
MAX_DEPTH = 6

_LONG_TEXT_KEYS = frozenset({"exception", "stack_trace"})

# A key is redacted when its normalised form (lower case, letters and digits only) contains
# one of these fragments, or equals one of the exact names.
_SENSITIVE_FRAGMENTS = (
    "token",
    "password",
    "passwd",
    "secret",
    "authorization",
    "cookie",
    "apikey",
    "credential",
    "email",
    "phone",
)
_SENSITIVE_EXACT = frozenset(
    {
        "name",
        "givenname",
        "familyname",
        "fullname",
        "username",
        "userid",
        "sub",
        "address",
        "birthdate",
    }
)

_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_AWS_KEY_ID = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_MASKS = (_JWT, _BEARER, _AWS_KEY_ID, _EMAIL)


def _is_sensitive_key(key: str) -> bool:
    normalised = re.sub(r"[^a-z0-9]", "", key.lower())
    return normalised in _SENSITIVE_EXACT or any(f in normalised for f in _SENSITIVE_FRAGMENTS)


def _sanitize_text(value: str, limit: int) -> str:
    for pattern in _MASKS:
        value = pattern.sub(REDACTED, value)
    if len(value) > limit:
        return value[:limit] + "...[truncated]"
    return value


def sanitize(value: Any, key: str | None = None, _depth: int = 0) -> Any:
    """Return a copy of `value` that is safe to log. The input is not modified."""
    if key is not None and _is_sensitive_key(key):
        return REDACTED
    if _depth >= MAX_DEPTH:
        return "[TRUNCATED]"
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return _sanitize_text(
            value, MAX_EXCEPTION_LENGTH if key in _LONG_TEXT_KEYS else MAX_STRING_LENGTH
        )
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<bytes len={len(value)}>"
    if isinstance(value, Mapping):
        return {
            str(k): sanitize(v, key=str(k), _depth=_depth + 1)
            for k, v in list(value.items())[:MAX_COLLECTION_ITEMS]
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [sanitize(v, _depth=_depth + 1) for v in list(value)[:MAX_COLLECTION_ITEMS]]
    # Unknown objects are described by type only. Calling repr() could expose their contents.
    return f"<{type(value).__name__}>"


class RedactingFormatter(LambdaPowertoolsFormatter):
    """Powertools JSON formatter that sanitises every field just before serialisation."""

    def serialize(self, log: dict[str, Any]) -> str:  # type: ignore[override]
        return super().serialize(log=sanitize(log))


_VERSION_PATTERN = re.compile(r"[0-9A-Za-z.+-]{1,32}")
_runtime_versions_lock = threading.Lock()
_runtime_versions_logged = False


def _import_sdk_module(name: str) -> Any:
    """Import one of the two runtime SDK modules by a literal name; anything else is refused.

    Literal imports only (no `importlib.import_module` on a variable), so no caller can make
    this load an arbitrary module.
    """
    if name == "boto3":
        import boto3

        return boto3
    if name == "botocore":
        import botocore

        return botocore
    raise ImportError(name)


def _module_version(name: str) -> str:
    """The `__version__` of boto3 or botocore, or "unknown". Never raises."""
    try:
        module = _import_sdk_module(name)
    except Exception:  # any import failure: reporting must never stop a cold start
        return "unknown"
    version = getattr(module, "__version__", None)
    if isinstance(version, str) and _VERSION_PATTERN.fullmatch(version):
        return version
    return "unknown"


def runtime_versions() -> dict[str, str]:
    """Version strings of the runtime-supplied AWS SDK and of Python. Nothing else."""
    return {
        "boto3_version": _module_version("boto3"),
        "botocore_version": _module_version("botocore"),
        "python_version": platform.python_version(),
    }


def log_runtime_versions_once(logger: Logger) -> bool:
    """Write the `runtime_versions` record the first time it is called in this process.

    Returns True when this call wrote it. Later calls (warm invocations, other loggers) do nothing.
    """
    global _runtime_versions_logged
    with _runtime_versions_lock:
        if _runtime_versions_logged:
            return False
        _runtime_versions_logged = True
    logger.info("runtime_versions", **runtime_versions())
    return True


def get_logger(service: str, *, stream: IO[str] | None = None) -> Logger:
    """Create a JSON logger for `service` that redacts sensitive data.

    The first logger writing to stdout in a process (a handler's or a service's module-level
    logger, whichever is imported first) reports the runtime versions, once per cold start. A
    logger given an explicit stream (tests, tools) does not, so it only ever holds the records its
    caller writes.
    """
    logger = Logger(service=service, stream=stream, logger_formatter=RedactingFormatter())
    if stream is None:
        log_runtime_versions_once(logger)
    return logger


def bind_request_context(
    logger: Logger,
    event: object,
    context: object,
    *,
    tenant_id: str | None = None,
) -> str:
    """Attach the correlation ID, and the tenant ID when known, to every later record."""
    correlation_id = get_correlation_id(event, context)
    logger.append_keys(correlation_id=correlation_id)
    if tenant_id is not None:
        logger.append_keys(tenant_id=tenant_id)
    return correlation_id


def _clip(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def log_request_summary(logger: Logger, event: object, correlation_id: str) -> None:
    """Log the request line only: method and route template. No headers, body or claims."""
    method = ""
    resource = ""
    if isinstance(event, Mapping):
        raw_method = event.get("httpMethod")
        method = (
            raw_method
            if isinstance(raw_method, str) and re.fullmatch(r"[A-Z]{3,10}", raw_method)
            else "INVALID"
        )
        resource = _clip(event.get("resource"), 128)
    logger.info(
        "request_received", http_method=method, resource=resource, correlation_id=correlation_id
    )
