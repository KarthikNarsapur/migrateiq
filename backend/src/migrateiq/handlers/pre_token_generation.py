"""Cognito Pre Token Generation trigger: puts a server-assigned custom:tenant_id in ID tokens.

Not an API route. It runs inside Cognito sign-in, so it takes no tenant from common.auth: it
produces the claim that common.auth later verifies. Any failure raises, and Cognito then issues
no token.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common.cognito_trigger import add_tenant_claim
from migrateiq.common.errors import AppError
from migrateiq.common.logging import get_logger

logger = get_logger("migrateiq-pre-token-generation")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    logger.clear_state()
    try:
        return add_tenant_claim(event)
    except AppError as error:
        logger.warning("token_claim_refused", error_reason=error.reason)
        raise
    except Exception:
        logger.exception("token_claim_crashed")
        raise
