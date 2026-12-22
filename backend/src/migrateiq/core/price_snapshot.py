"""The real AWS Price List provider, backed by a build-time snapshot file for one AWS Region.

The snapshots (`price_snapshots/<region>.json`) are produced by `scripts/build_price_snapshot.py`
from the public AWS price list, which needs no credentials. This module only reads one: no AWS
calls, no network, standard library only.

CLAUDE.md rule 13: `SnapshotPricingProvider` is the ONLY class whose `source` is "aws-price-list",
and the only way to get an instance is `load_snapshot`, which refuses anything that is not
a well-formed, hash-verified, fresh snapshot carrying that source. The hash is an integrity check
(corruption, hand edits, a fixture relabelled by mistake). It is not authentication: whoever can
commit to the repository can also recompute it, so the snapshot is protected by code review.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from migrateiq.core.pricing import (
    AWS_PRICE_LIST_SOURCE,
    InstancePrice,
    InstanceType,
    OsFamily,
    PricingDataError,
    parse_catalogue,
)

SCHEMA_VERSION: Final = 1
HASH_KEY: Final = "content_sha256"
MAX_SNAPSHOT_AGE: Final = timedelta(days=35)
# Within this many whole days of MAX_SNAPSHOT_AGE the deployed code logs a warning
# (services/pricing_source.py), so a human refreshes the snapshot before it is refused.
EXPIRY_WARNING_DAYS: Final = 7
_CLOCK_SKEW: Final = timedelta(minutes=5)
_MAX_BYTES: Final = 5_000_000
_MAX_GAPS: Final = 5_000
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)
_SAFE_TEXT = re.compile(r"[A-Za-z0-9 _.:/\-]{1,120}", re.ASCII)
_VERSION = re.compile(r"[A-Za-z0-9._\-]{1,64}", re.ASCII)
_TOP_LEVEL = {
    "schema_version",
    "source",
    "generated_at",
    "price_list_version",
    "coverage_gaps",
    HASH_KEY,
}
_CATALOGUE_KEYS = {"region", "currency", "storage_gp3_gb_month", "instance_types"}

_GENERIC = "pricing snapshot is not usable"


class SnapshotRefusedError(PricingDataError):
    """The snapshot was refused. The message is generic on purpose; it may reach a log."""


def canonical_bytes(document: Mapping[str, Any]) -> bytes:
    """Canonical JSON of the document without its hash: sorted keys, no whitespace, ASCII."""
    body = {key: value for key, value in document.items() if key != HASH_KEY}
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def content_hash(document: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(document)).hexdigest()


def seal(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the document with its content hash. Used by the snapshot builder."""
    sealed = {key: value for key, value in document.items() if key != HASH_KEY}
    sealed[HASH_KEY] = content_hash(sealed)
    return sealed


def _parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise SnapshotRefusedError(_GENERIC)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise SnapshotRefusedError(_GENERIC) from error


def _parse_gaps(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or len(value) > _MAX_GAPS:
        raise SnapshotRefusedError(_GENERIC)
    gaps: list[tuple[str, str]] = []
    for entry in value:
        if not isinstance(entry, Mapping) or set(entry) != {"item", "reason"}:
            raise SnapshotRefusedError(_GENERIC)
        item, reason = entry["item"], entry["reason"]
        if not isinstance(item, str) or not isinstance(reason, str):
            raise SnapshotRefusedError(_GENERIC)
        if not _SAFE_TEXT.fullmatch(item) or not _SAFE_TEXT.fullmatch(reason):
            raise SnapshotRefusedError(_GENERIC)
        gaps.append((item, reason))
    return tuple(gaps)


def days_until_refusal(generated_at: datetime, now: datetime) -> int:
    """Whole days left before a snapshot generated at `generated_at` is refused at `now`.

    Rounds down: 0 means it is refused within the next day (but is still accepted now), and a
    negative value means it is already older than MAX_SNAPSHOT_AGE. Pure: no clock, no I/O.
    """
    if generated_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("timezone-aware datetimes are required")
    return (generated_at + MAX_SNAPSHOT_AGE - now) // timedelta(days=1)


class SnapshotPricingProvider:
    """Prices from a verified snapshot. Construct it only through `load_snapshot`."""

    __slots__ = (
        "_gaps",
        "_generated_at",
        "_prices",
        "_storage",
        "_types",
        "price_list_version",
        "region",
    )

    def __init__(self, token: object, **fields: Any) -> None:
        if token is not _LOAD_TOKEN:
            raise TypeError("use load_snapshot")
        self.region: str = fields["region"]
        self.price_list_version: str = fields["price_list_version"]
        self._generated_at: datetime = fields["generated_at"]
        self._storage: Decimal = fields["storage"]
        self._types: tuple[InstanceType, ...] = fields["types"]
        self._prices: dict[tuple[str, OsFamily], InstancePrice] = fields["prices"]
        self._gaps: tuple[tuple[str, str], ...] = fields["gaps"]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("the snapshot provider cannot be subclassed")

    @property
    def source(self) -> str:
        return AWS_PRICE_LIST_SOURCE

    @property
    def presentable(self) -> bool:
        """True only for a verified snapshot that is still fresh right now."""
        try:
            self.assert_fresh()
        except SnapshotRefusedError:
            return False
        return True

    @property
    def generated_at(self) -> datetime:
        return self._generated_at

    def coverage_gaps(self) -> Sequence[tuple[str, str]]:
        """Instance types or prices the snapshot knows it does not cover (item, reason)."""
        return self._gaps

    def days_until_refusal(self, now: datetime) -> int:
        """Whole days before this snapshot is refused (see `days_until_refusal`)."""
        return days_until_refusal(self._generated_at, now)

    def assert_fresh(self, now: datetime | None = None) -> None:
        """Raise SnapshotRefusedError if older than MAX_SNAPSHOT_AGE or dated in the future."""
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            raise SnapshotRefusedError(_GENERIC)
        age = current - self._generated_at
        if age > MAX_SNAPSHOT_AGE or age < -_CLOCK_SKEW:
            raise SnapshotRefusedError("pricing snapshot is stale")

    # -- PricingProvider ----------------------------------------------------

    def instance_types(self) -> Sequence[InstanceType]:
        return self._types

    def instance_price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        return self._prices.get((name, os_family))

    def storage_gb_month(self) -> Decimal:
        return self._storage


_LOAD_TOKEN: Final = object()


def parse_snapshot(document: object, *, now: datetime | None = None) -> SnapshotPricingProvider:
    """Verify and parse a snapshot document. Every failure is a SnapshotRefusedError."""
    try:
        return _parse_snapshot(document, now)
    except SnapshotRefusedError:
        raise
    except (
        PricingDataError,
        TypeError,
        ValueError,
        KeyError,
        ArithmeticError,
        RecursionError,
    ) as error:
        raise SnapshotRefusedError(_GENERIC) from error


def _parse_snapshot(document: object, now: datetime | None) -> SnapshotPricingProvider:
    if not isinstance(document, dict):
        raise SnapshotRefusedError(_GENERIC)
    if set(document) != _TOP_LEVEL | _CATALOGUE_KEYS:
        raise SnapshotRefusedError(_GENERIC)

    # Integrity first, on the raw content, before anything is trusted.
    claimed = document[HASH_KEY]
    if not isinstance(claimed, str) or not _HEX64.fullmatch(claimed):
        raise SnapshotRefusedError(_GENERIC)
    if not hmac.compare_digest(claimed, content_hash(document)):
        raise SnapshotRefusedError("pricing snapshot hash mismatch")

    if document["schema_version"] != SCHEMA_VERSION or isinstance(document["schema_version"], bool):
        raise SnapshotRefusedError(_GENERIC)
    if document["source"] != AWS_PRICE_LIST_SOURCE:
        raise SnapshotRefusedError(_GENERIC)
    version = document["price_list_version"]
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise SnapshotRefusedError(_GENERIC)
    generated_at = _parse_timestamp(document["generated_at"])
    gaps = _parse_gaps(document["coverage_gaps"])

    catalogue = {key: document[key] for key in _CATALOGUE_KEYS}
    region, storage, types, prices = parse_catalogue(catalogue, optional=set())
    for instance in types:
        # An instance type with no Linux on-demand price is not offered: refuse the snapshot
        # rather than let a missing price turn into a zero or a silent skip.
        price = prices.get((instance.name, OsFamily.LINUX))
        if price is None or price.on_demand_hourly <= 0:
            raise SnapshotRefusedError(_GENERIC)
    if storage <= 0:
        raise SnapshotRefusedError(_GENERIC)

    provider = SnapshotPricingProvider(
        _LOAD_TOKEN,
        region=region,
        price_list_version=version,
        generated_at=generated_at,
        storage=storage,
        types=tuple(types),
        prices=prices,
        gaps=gaps,
    )
    provider.assert_fresh(now)
    return provider


def load_snapshot(path: Path | str, *, now: datetime | None = None) -> SnapshotPricingProvider:
    """Read, verify and age-check the snapshot at `path`. Missing or unreadable is a refusal."""
    try:
        file = Path(path)
        if file.stat().st_size > _MAX_BYTES:
            raise SnapshotRefusedError(_GENERIC)
        document = json.loads(file.read_text(encoding="utf-8"))
    except SnapshotRefusedError:
        raise
    except (OSError, ValueError, RecursionError) as error:
        raise SnapshotRefusedError("pricing snapshot is missing or unreadable") from error
    return parse_snapshot(document, now=now)
