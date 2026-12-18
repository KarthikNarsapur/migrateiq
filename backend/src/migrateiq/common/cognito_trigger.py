"""Cognito Pre Token Generation (V2_0) trigger event: the server-side tenant claim.

This is the only module that reads the trigger event, the way common.http is the only module
that reads the API request. Self sign-up lets anyone create a user, so the tenant cannot come
from the user. It is assigned here, from values Cognito itself verified:

* If the user already has a non-empty `custom:tenant_id` attribute (an administrator created
  the user and set it), that value is kept, after it passes the same rules common.auth applies.
* Otherwise the tenant is `t-` plus the user's `sub`, a UUID that Cognito generates. Nothing
  else is read: not the email, the user name, the client metadata or any other attribute.

The attribute is immutable and the web client cannot write it (write_attributes is only
`email`), so a user cannot choose or change it. The function raises on anything unexpected, and
a raise from the trigger makes Cognito refuse to issue the token, so a token without the claim
is never issued. Errors carry a fixed slug only: never an attribute value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from migrateiq.common.auth import TENANT_CLAIM, validate_tenant_id
from migrateiq.common.errors import ForbiddenError

DERIVED_PREFIX = "t-"
# Cognito generates `sub` as a lower-case canonical UUID. Anything else is refused.
_SUB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)
_TRIGGER_SOURCE_PREFIX = "TokenGeneration_"


def _mapping_at(parent: Mapping[str, Any], key: str, reason: str) -> Mapping[str, Any]:
    child = parent.get(key)
    if not isinstance(child, Mapping):
        raise ForbiddenError(reason)
    return child


def _tenant_for(attributes: Mapping[str, Any]) -> str:
    existing = attributes.get(TENANT_CLAIM)
    sub = attributes.get("sub")
    if not isinstance(sub, str) or not _SUB.fullmatch(sub):
        raise ForbiddenError("invalid_sub")
    if existing is not None and existing != "":
        tenant = validate_tenant_id(existing)
        # The derived namespace is reserved: an admin-assigned id that looks
        # derived must be this user's own, never another sign-up's tenant.
        if tenant.startswith(DERIVED_PREFIX) and tenant != DERIVED_PREFIX + sub:
            raise ForbiddenError("reserved_tenant_prefix")
        return tenant
    return validate_tenant_id(DERIVED_PREFIX + sub)


def add_tenant_claim(event: object) -> dict[str, Any]:
    """Return the event with `custom:tenant_id` set in the ID token, or raise ForbiddenError."""
    if not isinstance(event, dict):
        raise ForbiddenError("invalid_event")
    source = event.get("triggerSource")
    if not isinstance(source, str) or not source.startswith(_TRIGGER_SOURCE_PREFIX):
        raise ForbiddenError("unexpected_trigger_source")
    request = _mapping_at(event, "request", "missing_request")
    attributes = _mapping_at(request, "userAttributes", "missing_user_attributes")
    response = event.get("response")
    if not isinstance(response, dict):
        raise ForbiddenError("missing_response")
    tenant = _tenant_for(attributes)
    response["claimsAndScopeOverrideDetails"] = {
        "idTokenGeneration": {"claimsToAddOrOverride": {TENANT_CLAIM: tenant}}
    }
    return event
