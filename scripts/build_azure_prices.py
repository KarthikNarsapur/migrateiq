#!/usr/bin/env python3
"""Build the Azure list price files, one per Azure region, from Microsoft's public price API.

It writes backend/src/migrateiq/core/azure_prices/<region>.json. core/azure_prices.py says what is
in them, and docs/azure-move.md what they are for. It needs no Azure account.

    python3 scripts/build_azure_prices.py

It takes about ten minutes. `--region <name>` (repeatable) builds only some regions. A region that
cannot be built is named with the reason, its existing file is left alone, and the exit code is 1.

A price that is missing or has two different values is never guessed: it is left out, and one with
two values or a missing size step is listed in `coverage_gaps`. The files expire after 35 days, like
the AWS prices. Never edit one by hand.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend" / "src"))

from migrateiq.core.azure_prices import (  # noqa: E402
    FLAT_GROUPS,
    STEPS,
    TIERED_GROUPS,
    parse_azure_prices,
)
from migrateiq.core.price_snapshot import SCHEMA_VERSION, SnapshotRefusedError, seal  # noqa: E402
from migrateiq.core.pricing import AZURE_RETAIL_SOURCE  # noqa: E402

OUTPUT_DIR = ROOT / "backend" / "src" / "migrateiq" / "core" / "azure_prices"
HOST = "https://prices.azure.com/"
API_VERSION = "2023-01-01-preview"
API = f"{HOST}api/retail/prices?api-version={API_VERSION}&currencyCode=USD&$filter="
WORKERS = 4
MAX_PAGES = 100
MAX_BYTES = 20_000_000
TRIES = 5
SERVICES = (
    "Virtual Machines",
    "Storage",
    "SQL Database",
    "SQL Managed Instance",
    "Azure Database for PostgreSQL",
    "Azure Database for MySQL",
)
# Not public regions: networks of mobile operators and of governments.
NOT_PUBLIC = re.compile(r"(?:att|sgx|usgov|usdod|ussec|usnat)[a-z0-9]*")
REGION = re.compile(r"[a-z][a-z0-9]{1,31}")

Row = Mapping[str, Any]
Found = tuple[str, str]  # group and key

_DISKS = {
    "Premium SSD Managed Disks": "P",
    "Standard SSD Managed Disks": "E",
    "Standard HDD Managed Disks": "S",
}
_DISK = re.compile(r"([PES][0-9]{1,2}) (LRS|ZRS)")
_BLOBS = {
    "General Block Blob v2": "blob",
    "General Block Blob v2 Hierarchical Namespace": "lake",
}
_BLOB = re.compile(r"(?:Hot|Cool|Cold|Archive) (?:LRS|ZRS|GRS|RA-GRS|GZRS|RA-GZRS)")
_FLEXIBLE = {
    "Azure Database for PostgreSQL": ("postgresql", "Azure Database for PostgreSQL Flex"),
    "Azure Database for MySQL": ("mysql", "Azure Database for MySQL Flex"),
}
_SERIES = re.compile(
    r".* Flexible Server (?:General Purpose|Memory Optimized) ([DE][a-z]*v[0-9]) Series Compute"
)
_BURSTABLE = re.compile(r"(B[0-9]{1,2}m?s)(?: vCore)?", re.IGNORECASE)
_SQL_COMPUTE = {
    "SQL Database Single/Elastic Pool General Purpose - Compute Gen5": "database gp",
    "SQL Database Single/Elastic Pool Business Critical - Compute Gen5": "database bc",
    "SQL Managed Instance General Purpose - Compute Gen5": "instance gp",
    "SQL Managed Instance Business Critical - Compute Gen5": "instance bc",
}
_SQL_STORAGE = {
    "SQL Database Single/Elastic Pool General Purpose - Storage": "database gp",
    "SQL Database Single/Elastic Pool Business Critical - Storage": "database bc",
    "SQL Managed Instance General Purpose - Storage": "instance gp",
    "SQL Managed Instance Business Critical - Storage": "instance bc",
}
_SQL_LICENCE = {
    "SQL Database Single/Elastic Pool General Purpose - SQL License": "database gp",
    "SQL Database Single/Elastic Pool Business Critical - SQL License": "database bc",
    "SQL Managed Instance General Purpose - SQL License": "instance gp",
    "SQL Managed Instance Business Critical - SQL License": "instance bc",
}
_SQL_DTU = {
    "SQL Database Single Basic": {"B": "basic 5"},
    "SQL Database Single Standard": {
        "S0": "standard 10",
        "S1": "standard 20",
        "S2": "standard 50",
        "S3": "standard 100",
        "S4": "standard 200",
        "S6": "standard 400",
        "S7": "standard 800",
        "S9": "standard 1600",
        "S12": "standard 3000",
    },
    "SQL Database Single Premium": {
        "P1": "premium 125",
        "P2": "premium 250",
        "P4": "premium 500",
        "P6": "premium 1000",
        "P11": "premium 1750",
        "P15": "premium 4000",
    },
}


class BuildError(Exception):
    """A region cannot be built. The message names the reason."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None  # an unexpected redirect becomes an HTTPError


def fetch(url: str) -> Any:
    # The addresses of further pages name the port.
    if not url.startswith((HOST, "https://prices.azure.com:443/")):
        raise BuildError("the price API named an address outside its own host")
    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(TRIES):
        try:
            with opener.open(url, timeout=60) as answer:
                body = answer.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise BuildError("an answer of the price API is too large")
            return json.loads(body, parse_float=Decimal)
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as error:
            if attempt == TRIES - 1:
                raise BuildError(f"the price API did not answer: {type(error).__name__}") from error
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def rows(query: str) -> list[Row]:
    """All pages. An unfinished list is an error, because it would look like missing prices."""
    found: list[Row] = []
    url: str | None = API + urllib.parse.quote(query)
    for _ in range(MAX_PAGES):
        if not url:
            return found
        page = fetch(url)
        found += page["Items"]
        url = page["NextPageLink"]
    raise BuildError("the price API has more pages than expected")


def _virtual_machine(row: Row) -> Found | None:
    name, product = row["skuName"], row["productName"]
    if "Spot" in name or "Low Priority" in name or "CloudServices" in product.replace(" ", ""):
        return None
    if row["unitOfMeasure"] != "1 Hour" or not row["armSkuName"]:
        return None
    if row["meterName"].endswith("Expired"):  # an offer that has ended
        return None
    # Some products end in "Win".
    group = "vm_windows" if "Win" in product else "vm_linux"
    return group, row["armSkuName"]


def _storage(row: Row) -> Found | None:
    product, name, meter = row["productName"], row["skuName"], row["meterName"]
    if product in _DISKS and (disk := _DISK.fullmatch(name)) and disk[1][0] == _DISKS[product]:
        ours = meter == f"{name} Disk" and row["unitOfMeasure"] == "1/Month"
        return ("disk", name) if ours else None
    if product in _BLOBS and _BLOB.fullmatch(name):
        ours = meter == f"{name} Data Stored" and row["unitOfMeasure"] == "1 GB/Month"
        return (_BLOBS[product], name) if ours else None
    return None


# This series of MySQL has a price for each size, whose name lacks the "s" of the real one.
_BY_SIZE = "Azure Database for MySQL Flexible Server Memory Optimized Edsv5 Series Compute"
_SIZE = re.compile(r"Standard_(E[0-9]{1,3}d)_v5")


def _flexible(row: Row) -> Found | None:
    """PostgreSQL and MySQL. The price of a size is that of its vCores, but for burstable ones."""
    group, start = _FLEXIBLE[row["serviceName"]]
    product, name, unit = row["productName"], row["skuName"], row["unitOfMeasure"]
    if not product.startswith(start):
        return None
    if product.endswith("Storage") and name == "Storage":
        ours = row["meterName"] == "Storage Data Stored" and unit == "1 GB/Month"
        return ("storage", group) if ours else None
    if unit != "1 Hour":
        return None
    if product.endswith("Burstable BS Series Compute"):
        size = _BURSTABLE.fullmatch(row["meterName"])
        return (group, size[1]) if size else None
    if product == _BY_SIZE:
        size = _SIZE.fullmatch(name)
        return (group, f"{size[1]}s_v5") if size else None
    series = _SERIES.fullmatch(product)
    # Some series have the price of one vCore under two names.
    return (group, series[1]) if series and name in ("vCore", "1 vCore") else None


def _sql(row: Row) -> Found | None:
    product, name, meter = row["productName"], row["skuName"], row["meterName"]
    unit = row["unitOfMeasure"]
    if unit == "1 Hour" and name in ("vCore", "1 vCore") and meter == "vCore":
        if product in _SQL_COMPUTE:
            return "sql", _SQL_COMPUTE[product]
        if product in _SQL_LICENCE:
            return "sql_licence", _SQL_LICENCE[product]
    if unit == "1 GB/Month" and product in _SQL_STORAGE and meter == f"{name} Data Stored":
        plain = name in ("General Purpose", "Business Critical")
        return ("storage", _SQL_STORAGE[product]) if plain else None
    if unit == "1/Day" and name in _SQL_DTU.get(product, {}):
        return "sql_dtu", _SQL_DTU[product][name]
    return None


_READERS = {
    "Virtual Machines": _virtual_machine,
    "Storage": _storage,
    "SQL Database": _sql,
    "SQL Managed Instance": _sql,
    "Azure Database for PostgreSQL": _flexible,
    "Azure Database for MySQL": _flexible,
}


ROUNDED = Decimal("1.01")


def _text(price: Decimal) -> str:
    """Up to nine decimals, without an exponent. Not rounded further: more is a refusal."""
    return format(price.normalize(), "f")


def build_document(region: str, found: Iterable[Row], generated_at: str) -> dict[str, Any]:
    """The sealed file of a region from the rows of the API. Pure."""
    # By the size where a price step starts.
    values: dict[Found, dict[Any, set[Decimal]]] = defaultdict(lambda: defaultdict(set))
    for row in found:
        if row["type"] != "Consumption" or row["currencyCode"] != "USD":
            continue
        where = _READERS[row["serviceName"]](row)
        price = Decimal(row["retailPrice"])
        if where is not None and price > 0:
            group, key = where
            values[group, key.lower()][row["tierMinimumUnits"]].add(price)
    gaps: list[dict[str, str]] = []
    prices: dict[str, dict[str, Any]] = {name: {} for name in (*FLAT_GROUPS, *TIERED_GROUPS)}
    for (group, key), steps in sorted(values.items()):
        tiered = group in TIERED_GROUPS
        # Some prices are there twice, once rounded. The lower one is not too dear.
        if any(max(one) > min(one) * ROUNDED for one in steps.values()):
            gaps.append({"item": f"{group} {key}", "reason": "several prices"})
        elif tuple(sorted(steps)) not in (STEPS if tiered else ((0,),)):
            gaps.append({"item": f"{group} {key}", "reason": "unexpected price steps"})
        else:
            table = [[int(start), _text(min(both))] for start, both in sorted(steps.items())]
            prices[group][key] = table if tiered else table[0][1]
    if not prices["vm_linux"] or not prices["disk"]:
        raise BuildError("there are no prices for servers or for disks")
    document = seal(
        {
            "schema_version": SCHEMA_VERSION,
            "source": AZURE_RETAIL_SOURCE,
            "generated_at": generated_at,
            "price_list_version": API_VERSION,
            "coverage_gaps": gaps,
            "region": region,
            "currency": "USD",
            "prices": prices,
        }
    )
    try:
        parse_azure_prices(document)
    except SnapshotRefusedError as error:
        raise BuildError("the new file does not pass its own checks") from error
    return document


def licences() -> list[Row]:
    """One price for all public regions. The API gives it no region, only a place."""
    names = " or ".join(f"productName eq '{name}'" for name in _SQL_LICENCE)
    found = [
        row
        for row in rows(f"priceType eq 'Consumption' and ({names})")
        if row["location"] == "Global"
    ]
    if {row["productName"] for row in found} != set(_SQL_LICENCE):
        raise BuildError("the licence price of SQL Server is missing")
    return found


def regions() -> list[str]:
    """Those with a server size that every region has."""
    found = rows(
        "priceType eq 'Consumption' and serviceName eq 'Virtual Machines'"
        " and armSkuName eq 'Standard_D2s_v3'"
    )
    names = {row["armRegionName"] for row in found}
    return sorted(n for n in names if REGION.fullmatch(n) and not NOT_PUBLIC.fullmatch(n))


def build(region: str, common: list[Row]) -> Path:
    found = [
        row
        for service in SERVICES
        for row in rows(
            f"priceType eq 'Consumption' and armRegionName eq '{region}'"
            f" and serviceName eq '{service}'"
        )
    ]
    document = build_document(region, [*found, *common], f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}")
    path = OUTPUT_DIR / f"{region}.json"
    # Keys are not sorted: the steps and groups are already in order, and the hash sorts them.
    path.write_text(json.dumps(document, indent=0, ensure_ascii=True) + "\n", encoding="ascii")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--region", action="append", help="an Azure region (default: all)")
    wanted = parser.parse_args().region
    if wanted and not all(REGION.fullmatch(one) for one in wanted):
        parser.error("a region is lower-case letters and digits, such as centralindia")
    OUTPUT_DIR.mkdir(exist_ok=True)
    failed = 0
    try:
        names, common = wanted or regions(), licences()
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    with ThreadPoolExecutor(WORKERS) as pool:
        for region, job in [(name, pool.submit(build, name, common)) for name in names]:
            try:
                path = job.result()
                print(f"{region}: {path.stat().st_size:,} bytes", flush=True)
            except BuildError as error:
                failed += 1
                print(f"error: {region}: {error}", file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
