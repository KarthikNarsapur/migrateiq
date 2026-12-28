"""Microsoft's public list prices for one Azure region, from a build-time file.

Only for an inventory without any cost (docs/azure-move.md). `scripts/build_azure_prices.py` makes
the files (`azure_prices/<region>.json`) from the public retail price API, which needs no account.
This module only reads one: no network, standard library only. The checks of the file and its age
are those of the AWS prices (price_snapshot.py).

A price that is missing is None and never zero. All amounts are USD, before tax and discounts.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from migrateiq.core.price_snapshot import (
    LOAD_TOKEN,
    SnapshotRefusedError,
    VerifiedSnapshot,
    read_document,
    refusing,
    verify_envelope,
)
from migrateiq.core.pricing import AZURE_RETAIL_SOURCE

# A flat list of prices by group and key. What each key looks like:
#   vm_linux, vm_windows     an hour          "standard_d4s_v5"
#   disk                     a month          "p10 lrs"
#   blob, lake               a GB and month   "hot ra-grs", with the size in GB where a step starts
#   postgresql, mysql        an hour          "b2ms", "e4ds_v5", or "ddsv5": a vCore of the series
#   sql                      an hour          "database gp" or "instance bc": one vCore, Gen5
#   sql_licence              an hour          the same keys: one vCore
#   sql_dtu                  a day            "standard 50"
#   storage                  a GB and month   "postgresql", "mysql", and the keys of sql
FLAT_GROUPS: Final = (
    "vm_linux",
    "vm_windows",
    "disk",
    "postgresql",
    "mysql",
    "sql",
    "sql_licence",
    "sql_dtu",
    "storage",
)
TIERED_GROUPS: Final = ("blob", "lake")
# Where the prices of a tiered group change, in GB: never, or at 50 TB and at 500 TB. Any other
# table has a step missing, or Microsoft has changed them.
STEPS: Final = ((0,), (0, 51_200, 512_000))
BODY_KEYS: Final = {"region", "currency", "prices"}

_REGION = re.compile(r"[a-z][a-z0-9]{1,31}", re.ASCII)
_KEY = re.compile(r"[a-z0-9][a-z0-9 _\-]{0,79}", re.ASCII)
_PRICE = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,9})?", re.ASCII)
_MAX_KEYS = 10_000


class AzurePrices(VerifiedSnapshot):
    """Prices from a verified file. Construct it only through the loader."""

    __slots__ = ("_flat", "_tiered")

    def __init__(self, token: object, **fields: Any) -> None:
        super().__init__(token, **fields)
        self._flat: Mapping[str, Mapping[str, Decimal]] = fields["flat"]
        self._tiered: Mapping[str, Mapping[str, tuple[tuple[Decimal, Decimal], ...]]] = fields[
            "tiered"
        ]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("the Azure prices cannot be subclassed")

    @property
    def source(self) -> str:
        return AZURE_RETAIL_SOURCE

    def price(self, group: str, key: str) -> Decimal | None:
        return self._flat[group].get(key)

    def stored(self, group: str, key: str, gigabytes: Decimal) -> Decimal | None:
        """A month of `gigabytes` in one account: each step has the price for what is in it."""
        steps = self._tiered[group].get(key)
        if steps is None:
            return None
        ends = [start for start, _ in steps[1:]]
        total = Decimal(0)
        for (start, price), end in zip(steps, [*ends, None], strict=True):
            top = gigabytes if end is None else min(gigabytes, end)
            total += max(top - start, Decimal(0)) * price
        return total


def _price(value: object) -> Decimal:
    """Above zero: Microsoft lists free offers and unfinished entries with a price of zero."""
    if not isinstance(value, str) or not _PRICE.fullmatch(value) or not Decimal(value):
        raise SnapshotRefusedError("Azure price is not usable")
    return Decimal(value)


def _steps(value: object) -> tuple[tuple[Decimal, Decimal], ...]:
    if not isinstance(value, list):
        raise SnapshotRefusedError("Azure price is not usable")
    steps = []
    for start, price in value:
        if type(start) is not int:
            raise SnapshotRefusedError("Azure price is not usable")
        steps.append((Decimal(start), _price(price)))
    if tuple(start for start, _ in steps) not in STEPS:
        raise SnapshotRefusedError("Azure price is not usable")
    return tuple(steps)


def _group[T](value: object, read: Callable[[object], T]) -> dict[str, T]:
    if not isinstance(value, dict) or len(value) > _MAX_KEYS:
        raise SnapshotRefusedError("Azure price is not usable")
    if not all(_KEY.fullmatch(key) for key in value):
        raise SnapshotRefusedError("Azure price is not usable")
    return {key: read(one) for key, one in value.items()}


def _parse(raw: object, now: datetime | None) -> AzurePrices:
    document, envelope = verify_envelope(raw, BODY_KEYS, now, AZURE_RETAIL_SOURCE)
    region, prices = document["region"], document["prices"]
    if (
        not isinstance(region, str)
        or not _REGION.fullmatch(region)
        or document["currency"] != "USD"
        or not isinstance(prices, dict)
        or set(prices) != {*FLAT_GROUPS, *TIERED_GROUPS}
    ):
        raise SnapshotRefusedError("Azure price is not usable")
    return AzurePrices(
        LOAD_TOKEN,
        region=region,
        flat={name: _group(prices[name], _price) for name in FLAT_GROUPS},
        tiered={name: _group(prices[name], _steps) for name in TIERED_GROUPS},
        **envelope,
    )


def parse_azure_prices(document: object, *, now: datetime | None = None) -> AzurePrices:
    """Verify and parse a price file. Every failure is a SnapshotRefusedError."""
    return refusing(_parse, document, now)


def load_azure_prices(path: Path | str, *, now: datetime | None = None) -> AzurePrices:
    return parse_azure_prices(read_document(path), now=now)
