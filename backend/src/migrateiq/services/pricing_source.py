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
from migrateiq.core.azure_prices import AzurePrices, load_azure_prices
from migrateiq.core.price_snapshot import (
    EXPIRY_WARNING_DAYS,
    SnapshotPricingProvider,
    SnapshotRefusedError,
    VerifiedSnapshot,
    load_snapshot,
)
from migrateiq.core.pricing import PricingProvider
from migrateiq.core.regions import REGION_NAMES
from migrateiq.core.service_prices import ServicePrices, load_service_prices

SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / "core" / "price_snapshots"
SERVICE_PRICES_DIR = SNAPSHOT_DIR.with_name("service_prices")
AZURE_PRICES_DIR = SNAPSHOT_DIR.with_name("azure_prices")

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
    _warn_if_expiring(provider, now)
    return provider


def service_price_regions() -> frozenset[str]:
    """The Regions with prices for AWS account assessments (docs/aws-service-prices.md)."""
    return _packaged(SERVICE_PRICES_DIR)


def get_service_prices(region: str) -> ServicePrices:
    """The Region's verified prices for savings and moves. Read each time: a file takes about
    30 ms, and all of them together would hold about 50 MB of a warm Lambda."""
    if region not in service_price_regions():
        raise ServiceUnavailableError(_UNAVAILABLE)
    now = datetime.now(UTC)
    try:
        prices = load_service_prices(SERVICE_PRICES_DIR / f"{region}.json", now=now)
        if prices.region != region:
            raise SnapshotRefusedError("service prices are for another region")
    except SnapshotRefusedError as error:
        _logger.error(REFUSED_EVENT, reason=str(error), region=region)
        raise ServiceUnavailableError(_UNAVAILABLE) from error
    _warn_if_expiring(prices, now)
    return prices


@lru_cache(maxsize=1)
def _azure_files(directory: Path) -> dict[str, Path]:
    """Read once: a file can name thousands of regions."""
    return {path.stem: path for path in directory.glob("*.json")}


def get_azure_prices(region: str) -> AzurePrices | None:
    """Azure's list prices for an estimate, or None. `region` comes from the customer's file, so it
    is only compared with the names of the packaged files. A refused file leaves an assessment
    without an estimate, and the same alarm as for the AWS prices."""
    paths = _azure_files(AZURE_PRICES_DIR)
    if region not in paths:
        return None
    now = datetime.now(UTC)
    try:
        prices = load_azure_prices(paths[region], now=now)
        if prices.region != region:
            raise SnapshotRefusedError("Azure prices are for another region")
    except SnapshotRefusedError as error:
        _logger.error(REFUSED_EVENT, reason=str(error), region=region)
        return None
    _warn_if_expiring(prices, now)
    return prices


def _warn_if_expiring(provider: VerifiedSnapshot, now: datetime) -> None:
    days_left = provider.days_until_refusal(now)
    if days_left <= EXPIRY_WARNING_DAYS:
        _logger.warning(
            EXPIRING_EVENT,
            days_left=days_left,
            generated_at=provider.generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            price_list_version=provider.price_list_version,
            region=provider.region,
        )
