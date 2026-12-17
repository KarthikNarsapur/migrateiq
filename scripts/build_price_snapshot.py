#!/usr/bin/env python3
"""Build the AWS Price List snapshot that the backend prices assessments from.

A HUMAN runs this, because it needs AWS credentials (read-only: pricing:GetProducts and
pricing:DescribeServices). It writes backend/src/migrateiq/core/price_snapshot.json for
ap-south-1 (Mumbai): EC2 on-demand Linux and Windows, shared tenancy, plus the EBS gp3 price.

    python3 -m pip install boto3
    AWS_PROFILE=<your-profile> python3 scripts/build_price_snapshot.py
    git switch -c chore/price-snapshot origin/main
    git add backend/src/migrateiq/core/price_snapshot.json
    git commit -m "chore: refresh AWS price snapshot"
    # then ship it as usual (scripts/ship.sh)

The Pricing API only lives in us-east-1 and ap-south-1; this script uses us-east-1 for the API
endpoint and filters on the Mumbai location. The snapshot expires after 35 days (see
MAX_SNAPSHOT_AGE in core/price_snapshot.py): refresh it at least monthly or deployed pricing
returns 503. Nothing here prints credentials or account IDs, and none are written to the output.

Savings Plan rates are NOT in the Price List API and are not in the snapshot; the TCO reports
servers without a Savings Plan rate and falls back to on-demand for them.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from migrateiq.core.price_snapshot import (  # noqa: E402
    SCHEMA_VERSION,
    SnapshotRefusedError,
    load_snapshot,
    parse_snapshot,
    seal,
)
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE  # noqa: E402

OUTPUT = ROOT / "backend" / "src" / "migrateiq" / "core" / "price_snapshot.json"
REGION = "ap-south-1"
LOCATION = "Asia Pacific (Mumbai)"
PRICING_ENDPOINT_REGION = "us-east-1"

_FAMILY_CATEGORY = {
    "t": "burstable",
    "c": "compute",
    "m": "general",
    "r": "memory",
    "x": "high_memory",
    "u": "high_memory",
}
_NAME = re.compile(r"([a-z]+)([0-9]+)[a-z0-9\-]*\.[a-z0-9]+", re.ASCII)
_MEMORY = re.compile(r"([0-9]+(?:\.[0-9]+)?) GiB", re.ASCII)
_PRICE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,10})?", re.ASCII)


def _on_demand_usd(product: Mapping[str, Any]) -> str | None:
    """The single on-demand hourly USD price of a product, or None if absent or ambiguous."""
    prices: set[str] = set()
    terms = product.get("terms", {}).get("OnDemand", {})
    for term in terms.values():
        for dimension in term.get("priceDimensions", {}).values():
            usd = dimension.get("pricePerUnit", {}).get("USD")
            if isinstance(usd, str) and _PRICE.fullmatch(usd):
                prices.add(_normalise(usd))
    return prices.pop() if len(prices) == 1 else None


def _normalise(price: str) -> str:
    text = price.rstrip("0").rstrip(".") if "." in price else price
    return text or "0"


def build_document(
    products: Iterable[Mapping[str, Any]],
    storage_products: Iterable[Mapping[str, Any]],
    *,
    price_list_version: str,
    now: datetime,
) -> dict[str, Any]:
    """Turn raw Price List products into a sealed, loader-verified snapshot document.

    This is the only supported path to a presentable snapshot: it stamps the real source, seals
    the content hash and then runs the production loader over the result before returning.
    """
    instances: dict[str, dict[str, Any]] = {}
    gaps: dict[str, str] = {}
    conflicts: set[tuple[str, str]] = set()
    for product in products:
        attributes = product.get("product", {}).get("attributes", {})
        if not _is_plain_shared_ec2(attributes):
            continue
        name = attributes.get("instanceType", "")
        match = _NAME.fullmatch(name)
        memory = _MEMORY.fullmatch(attributes.get("memory", "").replace(",", ""))
        vcpu = attributes.get("vcpu", "")
        if not match or not memory or not vcpu.isdigit():
            gaps.setdefault(_safe(name), "unparseable product attributes")
            continue
        category = _FAMILY_CATEGORY.get(match.group(1))
        if category is None:
            gaps.setdefault(_safe(name), "family not supported by sizing")
            continue
        os_key = {"Linux": "linux", "Windows": "windows"}.get(attributes.get("operatingSystem"))
        usd = _on_demand_usd(product)
        if os_key is None or usd is None or float(usd) <= 0:
            gaps.setdefault(_safe(name), "no single on-demand price")
            continue
        arch = "arm64" if "Graviton" in attributes.get("physicalProcessor", "") else "x86_64"
        entry = instances.setdefault(
            name,
            {
                "name": name,
                "family": name.split(".")[0],
                "category": category,
                "architecture": arch,
                "vcpu": int(vcpu),
                "memory_gb": float(memory.group(1)),
                "prices": {},
            },
        )
        previous = entry["prices"].get(os_key)
        if previous is not None and previous["on_demand_hourly"] != usd:
            conflicts.add((name, os_key))
        entry["prices"][os_key] = {"on_demand_hourly": usd}

    for name, _os_key in sorted(conflicts):
        # Conflicting duplicate products: do not guess which one is right.
        gaps[name] = "conflicting duplicate prices"
        instances.pop(name, None)

    for name in sorted(instances):
        if "linux" not in instances[name]["prices"]:
            gaps[name] = "no Linux on-demand price in Mumbai"
            del instances[name]

    storage = _storage_price(storage_products)
    if storage is None or not instances:
        raise SystemExit(
            "The Price List returned no usable EC2 or gp3 prices; nothing was written."
        )
    gaps["savings_plan_rates"] = "not in the Price List API so not included"

    document = seal(
        {
            "schema_version": SCHEMA_VERSION,
            "source": AWS_PRICE_LIST_SOURCE,
            "region": REGION,
            "currency": "USD",
            "generated_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "price_list_version": price_list_version,
            "storage_gp3_gb_month": storage,
            "coverage_gaps": [
                {"item": item, "reason": reason} for item, reason in sorted(gaps.items())
            ],
            "instance_types": [instances[name] for name in sorted(instances)],
        }
    )
    parse_snapshot(document, now=now)  # the production loader must accept what we wrote
    return document


def _safe(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9 ._:/\-]", "_", text)[:120]
    return cleaned or "unknown"


def _is_plain_shared_ec2(attributes: Mapping[str, Any]) -> bool:
    return (
        attributes.get("regionCode", REGION) == REGION
        and attributes.get("tenancy") == "Shared"
        and attributes.get("preInstalledSw") == "NA"
        and attributes.get("capacitystatus") == "Used"
        and attributes.get("operatingSystem") in {"Linux", "Windows"}
        and attributes.get("licenseModel", "No License required") == "No License required"
    )


def _storage_price(products: Iterable[Mapping[str, Any]]) -> str | None:
    found: set[str] = set()
    for product in products:
        attributes = product.get("product", {}).get("attributes", {})
        if attributes.get("volumeApiName") == "gp3" and attributes.get("usagetype", "").endswith(
            "VolumeUsage.gp3"
        ):
            usd = _on_demand_usd(product)
            if usd is not None:
                found.add(usd)
    return found.pop() if len(found) == 1 else None


# -- AWS access (only here; imported lazily so tests and the loader never need boto3) ----------


def _paged(client: Any, filters: list[dict[str, str]]) -> Iterator[dict[str, Any]]:
    paginator = client.get_paginator("get_products")
    for page in paginator.paginate(
        ServiceCode="AmazonEC2", Filters=filters, FormatVersion="aws_v1"
    ):
        for item in page["PriceList"]:
            yield json.loads(item)


def _filter(field: str, value: str) -> dict[str, str]:
    return {"Type": "TERM_MATCH", "Field": field, "Value": value}


def fetch_and_build(profile: str | None) -> dict[str, Any]:
    import boto3  # noqa: PLC0415 - only the human-run script needs it

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    client = session.client("pricing", region_name=PRICING_ENDPOINT_REGION)
    base = [_filter("location", LOCATION)]
    compute = base + [
        _filter("tenancy", "Shared"),
        _filter("preInstalledSw", "NA"),
        _filter("capacitystatus", "Used"),
    ]
    products: list[dict[str, Any]] = []
    for os_name in ("Linux", "Windows"):
        products.extend(_paged(client, [*compute, _filter("operatingSystem", os_name)]))
    storage = list(
        _paged(
            client, [*base, _filter("productFamily", "Storage"), _filter("volumeApiName", "gp3")]
        )
    )
    versions = {p.get("version", "") for p in products if p.get("version")}
    version = sorted(versions)[-1] if versions else "unknown"
    return build_document(
        products,
        storage,
        price_list_version=_safe(version).replace(" ", "_"),
        now=datetime.now(UTC),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", help="AWS CLI profile name (read-only pricing access)")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    try:
        document = fetch_and_build(args.profile)
    except SnapshotRefusedError:
        print("The snapshot failed its own verification; nothing was written.", file=sys.stderr)
        return 1
    args.output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        load_snapshot(args.output)  # what was written must load exactly as production loads it
    except SnapshotRefusedError:
        args.output.unlink(missing_ok=True)
        print("The written snapshot failed verification and was removed.", file=sys.stderr)
        return 1
    shown = args.output.relative_to(ROOT) if args.output.is_relative_to(ROOT) else args.output
    print(f"Wrote {shown}")
    print(f"  instance types: {len(document['instance_types'])}")
    print(f"  coverage gaps:  {len(document['coverage_gaps'])} (see coverage_gaps in the file)")
    print("Next, review and ship it:")
    print("  git switch -c chore/price-snapshot origin/main")
    print("  git add backend/src/migrateiq/core/price_snapshot.json")
    print('  git commit -m "chore: refresh AWS price snapshot"')
    print("  scripts/ship.sh")
    print("Refresh at least every 30 days; the backend refuses snapshots older than 35 days.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
