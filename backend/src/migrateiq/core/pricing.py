"""Pricing interface and a validating file-backed provider.

`PricingProvider` is the seam where the real AWS Price List provider will plug in later.
`JsonPricingProvider` reads a JSON document and exists only for tests and development: its
`source` is always "fixture". CLAUDE.md rule 13: no figure derived from a fixture may be shown
to a customer, and `tco.TcoResult.customer_presentable` is true only for "aws-price-list".
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

AWS_PRICE_LIST_SOURCE = "aws-price-list"
# The cost source of an AWS account assessment: the customer's own bill, not a price list.
COST_EXPLORER_SOURCE = "aws-cost-explorer"
AZURE_COST_SOURCE = "azure-cost-management"  # the same for Azure
GCP_COST_SOURCE = "gcp-billing-export"  # and for Google Cloud
AZURE_RETAIL_SOURCE = "azure-retail-prices"  # Microsoft's public list prices, only for an estimate
FIXTURE_SOURCE = "fixture"

_PRICE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,8})?", re.ASCII)
_NAME = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}", re.ASCII)
_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]", re.ASCII)
_MAX_VCPU = 1024
_MAX_MEMORY_GB = 100_000


class OsFamily(StrEnum):
    LINUX = "linux"
    WINDOWS = "windows"


class Architecture(StrEnum):
    X86_64 = "x86_64"
    ARM64 = "arm64"


class Category(StrEnum):
    BURSTABLE = "burstable"
    COMPUTE = "compute"
    GENERAL = "general"
    MEMORY = "memory"
    HIGH_MEMORY = "high_memory"


@dataclass(frozen=True, slots=True)
class InstanceType:
    name: str
    family: str
    category: Category
    architecture: Architecture
    vcpu: int
    memory_gb: float


@dataclass(frozen=True, slots=True)
class InstancePrice:
    on_demand_hourly: Decimal
    savings_plan_1yr_hourly: Decimal | None = None


@runtime_checkable
class PricingProvider(Protocol):
    """What sizing and TCO need from a price source."""

    source: str
    region: str

    def instance_types(self) -> Sequence[InstanceType]: ...

    def instance_price(self, name: str, os_family: OsFamily) -> InstancePrice | None: ...

    def storage_gb_month(self) -> Decimal: ...


class PricingDataError(ValueError):
    """The pricing data is malformed. This is a configuration error, not user input."""


def _require_keys(
    mapping: Mapping[str, Any], required: set[str], optional: set[str], where: str
) -> None:
    keys = set(mapping)
    missing = required - keys
    unknown = keys - required - optional
    if missing or unknown:
        raise PricingDataError(f"{where}: missing={sorted(missing)} unknown={sorted(unknown)}")


def _price(value: object, where: str) -> Decimal:
    if not isinstance(value, str) or not _PRICE.fullmatch(value):
        raise PricingDataError(f"{where}: price must be a plain decimal string")
    return Decimal(value)


def _positive_number(value: object, where: str, maximum: int) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= maximum:
        raise PricingDataError(f"{where}: must be a number between 0 and {maximum}")
    return float(value)


def parse_catalogue(
    document: Mapping[str, Any], *, optional: set[str]
) -> tuple[str, Decimal, list[InstanceType], dict[tuple[str, OsFamily], InstancePrice]]:
    """Strictly validate a price document. `optional` names extra top-level keys the caller owns."""
    if not isinstance(document, Mapping):
        raise PricingDataError("pricing document must be an object")
    _require_keys(
        document,
        {"region", "currency", "storage_gp3_gb_month", "instance_types"},
        optional,
        "document",
    )
    region = document["region"]
    if not isinstance(region, str) or not _REGION.fullmatch(region):
        raise PricingDataError("region is invalid")
    if document["currency"] != "USD":
        raise PricingDataError("currency must be USD")
    storage = _price(document["storage_gp3_gb_month"], "storage_gp3_gb_month")

    entries = document["instance_types"]
    if not isinstance(entries, list) or not entries:
        raise PricingDataError("instance_types must be a non-empty list")

    types: list[InstanceType] = []
    prices: dict[tuple[str, OsFamily], InstancePrice] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise PricingDataError("instance entry must be an object")
        _require_keys(
            entry,
            {"name", "family", "category", "architecture", "vcpu", "memory_gb", "prices"},
            set(),
            "instance",
        )
        name = entry["name"]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise PricingDataError("instance name is invalid")
        if any(t.name == name for t in types):
            raise PricingDataError("duplicate instance name")
        family = entry["family"]
        if not isinstance(family, str) or not _NAME.fullmatch(family):
            raise PricingDataError("instance family is invalid")
        try:
            category = Category(entry["category"])
            architecture = Architecture(entry["architecture"])
        except ValueError as error:
            raise PricingDataError("unknown category or architecture") from error
        vcpu = entry["vcpu"]
        if isinstance(vcpu, bool) or not isinstance(vcpu, int) or not 0 < vcpu <= _MAX_VCPU:
            raise PricingDataError("vcpu must be a positive integer")
        memory = _positive_number(entry["memory_gb"], "memory_gb", _MAX_MEMORY_GB)
        types.append(InstanceType(name, family, category, architecture, vcpu, memory))

        raw_prices = entry["prices"]
        if not isinstance(raw_prices, Mapping) or not raw_prices:
            raise PricingDataError("an instance needs at least one price")
        for os_name, raw in raw_prices.items():
            try:
                os_family = OsFamily(os_name)
            except ValueError as error:
                raise PricingDataError("unknown operating system key") from error
            if not isinstance(raw, Mapping):
                raise PricingDataError("price entry must be an object")
            _require_keys(raw, {"on_demand_hourly"}, {"savings_plan_1yr_hourly"}, "price")
            on_demand = _price(raw["on_demand_hourly"], "on_demand_hourly")
            savings = None
            if "savings_plan_1yr_hourly" in raw:
                savings = _price(raw["savings_plan_1yr_hourly"], "savings_plan_1yr_hourly")
                if savings > on_demand:
                    raise PricingDataError("savings plan price exceeds on-demand price")
            prices[(name, os_family)] = InstancePrice(on_demand, savings)
    return region, storage, types, prices


class JsonPricingProvider:
    """Prices loaded from a JSON document. Fails closed on anything unexpected."""

    # Structural rule 13 guard: the source is a read-only property, not an attribute, and a
    # subclass may not replace it, so this provider can never report the real price source.
    __slots__ = ("_prices", "_storage", "_types", "region")

    @property
    def source(self) -> str:
        return FIXTURE_SOURCE

    @property
    def presentable(self) -> bool:
        """Fixture prices are never customer-presentable, whatever a caller does."""
        return False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "source" in cls.__dict__ or "presentable" in cls.__dict__:
            raise TypeError("the fixture provider's source cannot be overridden")

    def __init__(
        self,
        region: str,
        storage_gb_month: Decimal,
        instance_types: Sequence[InstanceType],
        prices: Mapping[tuple[str, OsFamily], InstancePrice],
    ) -> None:
        self.region = region
        self._storage = storage_gb_month
        self._types = tuple(instance_types)
        self._prices = dict(prices)

    # -- loading ------------------------------------------------------------

    @classmethod
    def from_path(cls, path: Path | str) -> JsonPricingProvider:
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise PricingDataError("pricing file could not be read") from error
        return cls.from_mapping(document)

    @classmethod
    def from_mapping(cls, document: Mapping[str, Any]) -> JsonPricingProvider:
        region, storage, types, prices = parse_catalogue(document, optional={"notice"})
        return cls(region, storage, types, prices)

    # -- PricingProvider ----------------------------------------------------

    def instance_types(self) -> Sequence[InstanceType]:
        return self._types

    def instance_price(self, name: str, os_family: OsFamily) -> InstancePrice | None:
        return self._prices.get((name, os_family))

    def storage_gb_month(self) -> Decimal:
        return self._storage
