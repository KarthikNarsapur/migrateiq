"""Where prices come from.

Deployed code prices only from the build-time AWS Price List snapshot shipped in the package. If
the snapshot is missing, tampered with, malformed or older than the maximum age, callers get a 503,
so a deployment can never price an assessment from the test fixture (CLAUDE.md rule 13). Tests
replace `get_pricing_provider` with a stub.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.common.logging import get_logger
from migrateiq.core.price_snapshot import (
    SnapshotPricingProvider,
    SnapshotRefusedError,
    load_snapshot,
)
from migrateiq.core.pricing import PricingProvider

SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "core" / "price_snapshot.json"

_logger = get_logger("migrateiq-pricing-source")
_cached: SnapshotPricingProvider | None = None


def get_pricing_provider() -> PricingProvider:
    """The verified snapshot provider, re-checked for age on every call (warm Lambdas live long)."""
    global _cached
    now = datetime.now(UTC)
    try:
        if _cached is None:
            _cached = load_snapshot(SNAPSHOT_PATH, now=now)
        _cached.assert_fresh(now)
    except SnapshotRefusedError as error:
        _cached = None
        _logger.error("pricing snapshot refused", reason=str(error))
        raise ServiceUnavailableError("pricing_provider_not_available") from error
    return _cached
