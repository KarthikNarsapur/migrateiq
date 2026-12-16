"""Where prices come from.

The real AWS Price List provider does not exist yet. Until it does, no pricing is available and
callers get a 503, so a deployment can never price an assessment from the test fixture
(CLAUDE.md rule 13). Tests replace `get_pricing_provider` with a stub.
"""

from __future__ import annotations

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.pricing import PricingProvider


def get_pricing_provider() -> PricingProvider:
    raise ServiceUnavailableError("pricing_provider_not_available")
