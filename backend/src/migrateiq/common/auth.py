"""Tenant identity from the API Gateway authorizer claims.

The tenant ID comes only from the verified Cognito ID token claim `custom:tenant_id`, which
API Gateway places under requestContext.authorizer.claims. Cognito access tokens do not carry
custom attributes, so the API authorizer and the frontend must use ID tokens. Nothing
from the request body, query string, path or headers is ever used to decide the tenant.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from migrateiq.common.errors import ForbiddenError

TENANT_CLAIM = "custom:tenant_id"
MAX_TENANT_ID_LENGTH = 64

# Lowercase letters, digits and hyphens, starting with a letter or digit. This excludes "#"
# and every character that could blur the TENANT#<id> key prefix. fullmatch avoids the
# trailing-newline pitfall of "$".
_TENANT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*", re.ASCII)


def validate_tenant_id(value: object) -> str:
    """Return the value if it is a well-formed tenant ID, otherwise raise ForbiddenError.

    The value is never normalised (no stripping, no case folding) and never included in the
    error: the reason is a fixed slug.
    """
    if not isinstance(value, str):
        raise ForbiddenError("invalid_type")
    if value == "":
        raise ForbiddenError("empty")
    if len(value) > MAX_TENANT_ID_LENGTH:
        raise ForbiddenError("too_long")
    if not _TENANT_ID_PATTERN.fullmatch(value):
        raise ForbiddenError("malformed")
    return value


@dataclass(frozen=True, slots=True)
class TenantContext:
    """A validated tenant. The tenant-scoped repository accepts only this type."""

    tenant_id: str

    def __post_init__(self) -> None:
        validate_tenant_id(self.tenant_id)


def _mapping_at(parent: Mapping[str, Any], key: str, reason: str) -> Mapping[str, Any]:
    child = parent.get(key)
    if not isinstance(child, Mapping):
        raise ForbiddenError(reason)
    return child


def get_tenant_context(event: object) -> TenantContext:
    """Extract the tenant from the authorizer claims, or raise ForbiddenError."""
    if not isinstance(event, Mapping):
        raise ForbiddenError("missing_request_context")
    request_context = _mapping_at(event, "requestContext", "missing_request_context")
    authorizer = _mapping_at(request_context, "authorizer", "missing_authorizer")
    claims = _mapping_at(authorizer, "claims", "missing_claims")
    if TENANT_CLAIM not in claims:
        raise ForbiddenError("missing_tenant_claim")
    return TenantContext(claims[TENANT_CLAIM])
