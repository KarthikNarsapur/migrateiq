"""Where prices come from.

Deployed code prices only from the build-time AWS Price List snapshots shipped in the package, one
file per AWS Region. If the Region's snapshot is tampered with, malformed or older than the
maximum age, callers get a 503, so a deployment can never price an assessment from the test
fixture (CLAUDE.md rule 13). Tests replace `get_pricing_provider` with a stub.

`available_regions` is the allowlist: the Regions that have both a packaged snapshot and a name.
A Region from outside is only ever compared with it, and no path is built before that. Only the
file of the Region asked for is read, and it is kept for the life of the warm Lambda.

Two logged events feed CloudWatch alarms (infra/modules/alarms): `price_snapshot_expiring` on
every call while the snapshot is within EXPIRY_WARNING_DAYS of refusal, and
`price_snapshot_refused` whenever it is refused, or when no snapshot is packaged at all. Both are
log based, so they appear only when an assessment is started or processed; the `generated_at` date
inside each snapshot is the source of truth for its age.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.common.logging import get_logger
from migrateiq.core.price_snapshot import (
    EXPIRY_WARNING_DAYS,
    SnapshotPricingProvider,
    SnapshotRefusedError,
    load_snapshot,
)
from migrateiq.core.pricing import PricingProvider
from migrateiq.core.regions import REGION_NAMES

SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / "core" / "price_snapshots"

# The alarm metric filters match these messages exactly.
EXPIRING_EVENT = "price_snapshot_expiring"
REFUSED_EVENT = "price_snapshot_refused"
_UNAVAILABLE = "pricing_provider_not_available"

_logger = get_logger("migrateiq-pricing-source")
# At most one entry per Region of the allowlist (about 0.3 MB each).
_cached: dict[str, SnapshotPricingProvider] = {}


@lru_cache(maxsize=4)
def _packaged(directory: Path) -> frozenset[str]:
    return frozenset(path.stem for path in directory.glob("*.json")) & REGION_NAMES.keys()


def available_regions() -> frozenset[str]:
    """The Regions an assessment can be priced for. None at all is a 503, not an empty choice."""
    regions = _packaged(SNAPSHOT_DIR)
    if not regions:
        _logger.error(REFUSED_EVENT, reason="no pricing snapshot is packaged")
        raise ServiceUnavailableError(_UNAVAILABLE)
    return regions


def get_pricing_provider(region: str) -> PricingProvider:
    """The Region's verified provider, re-checked for age on every call (warm Lambdas live long)."""
    if region not in available_regions():
        # Callers check the Region first, so this is a fault of ours and not a request error.
        raise ServiceUnavailableError(_UNAVAILABLE)
    now = datetime.now(UTC)
    try:
        provider = _cached.get(region)
        if provider is None:
            provider = load_snapshot(SNAPSHOT_DIR / f"{region}.json", now=now)
            if provider.region != region:
                raise SnapshotRefusedError("pricing snapshot is for another region")
            _cached[region] = provider
        provider.assert_fresh(now)
    except SnapshotRefusedError as error:
        _cached.pop(region, None)
        _logger.error(REFUSED_EVENT, reason=str(error), region=region)
        raise ServiceUnavailableError(_UNAVAILABLE) from error
    days_left = provider.days_until_refusal(now)
    if days_left <= EXPIRY_WARNING_DAYS:
        _logger.warning(
            EXPIRING_EVENT,
            days_left=days_left,
            generated_at=provider.generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            price_list_version=provider.price_list_version,
            region=region,
        )
    return provider
