#!/usr/bin/env python3
"""Build the AWS price snapshots that the backend prices assessments from, one per AWS Region.

It reads AWS's public price list, which needs no AWS account and no credentials, with the standard
library only. It writes backend/src/migrateiq/core/price_snapshots/<region>.json for every
commercial Region: EC2 On-Demand Linux and Windows, shared tenancy, plus the EBS gp3 price.

    python3 scripts/build_price_snapshot.py
    git switch -c chore/price-snapshot origin/main
    git add backend/src/migrateiq/core/price_snapshots
    git commit -m "chore: refresh AWS price snapshots"
    # then ship it as usual (scripts/ship.sh)

It downloads about 6 GB, one Region's file (16 to 310 MB) at a time, into a new temporary
directory and deletes each file after use. `--region <code>` (repeatable) builds only some
Regions. A Region that cannot be built is named with the reason, its existing file is left alone,
and the exit code is 1.

The snapshots expire after 35 days (see MAX_SNAPSHOT_AGE in core/price_snapshot.py): refresh them
at least monthly or deployed pricing returns 503. Never edit a snapshot by hand.

Savings Plan rates are NOT in this price list and are not in the snapshots; the TCO reports
servers without a Savings Plan rate and withholds the Savings Plan figures.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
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
from migrateiq.core.regions import REGION_NAMES  # noqa: E402

OUTPUT_DIR = ROOT / "backend" / "src" / "migrateiq" / "core" / "price_snapshots"
PRICE_LIST_HOST = "https://pricing.us-east-1.amazonaws.com"
EC2_BASE = "/offers/v1.0/aws/AmazonEC2"
INDEX_PATH = f"{EC2_BASE}/current/region_index.json"
TIMEOUT_SECONDS = 120
MAX_INDEX_BYTES = 5_000_000
MAX_PRICE_FILE_BYTES = 1_000_000_000

# Commercial Regions only: Local and Wavelength Zones have a longer code, and GovCloud and China
# are separate partitions.
_REGION_CODE = re.compile(r"(?!us-gov-|us-iso|eu-isoe|cn-)[a-z]{2}(?:-[a-z]+)+-[0-9]", re.ASCII)
_VERSION_PATH = re.compile(r"(.+)/([0-9]{14})/([a-z0-9-]+)/index\.json", re.ASCII)
_FAMILY_CATEGORY = {
    "t": "burstable",
    "c": "compute",
    "m": "general",
    "r": "memory",
    "x": "high_memory",
    "u": "high_memory",
}
# "m7i.large", "u7i-6tb.112xlarge" and the older "u-6tb1.56xlarge", whose digits follow a hyphen.
_NAME = re.compile(r"([a-z]+)-?[0-9]+[a-z0-9\-]*\.[a-z0-9]+", re.ASCII)
_MEMORY = re.compile(r"([0-9]+(?:\.[0-9]+)?) GiB", re.ASCII)
_PRICE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,10})?", re.ASCII)
# The usage type of single-AZ gp3 storage. The prefix ("APS3-", "EUC1-") varies by Region and
# us-east-1 has none. The multi-AZ one ("...VolumeUsage.MULTI_AZ_1.gp3") costs twice as much.
_GP3_USAGE = re.compile(r"(?:[A-Z0-9]+-)?EBS:VolumeUsage\.gp3", re.ASCII)

_COLUMNS = frozenset(
    {
        "TermType",
        "Unit",
        "PricePerUnit",
        "Currency",
        "Location",
        "Location Type",
        "Region Code",
        "Instance Type",
        "Current Generation",
        "vCPU",
        "Memory",
        "Physical Processor",
        "Tenancy",
        "Operating System",
        "License Model",
        "CapacityStatus",
        "MarketOption",
        "Pre Installed S/W",
        "Volume API Name",
        "EBS AZ Configuration",
        "usageType",
    }
)
Row = Mapping[str, str]


class BuildError(Exception):
    """A Region cannot be built. Nothing is written for it."""


# -- Rows to a snapshot (pure) ----------------------------------------------------------------


def _usd(row: Row) -> str | None:
    price = row["PricePerUnit"]
    if row["Currency"] != "USD" or not _PRICE.fullmatch(price):
        return None
    return _normalise(price)


def _normalise(price: str) -> str:
    text = price.rstrip("0").rstrip(".") if "." in price else price
    return text or "0"


def build_document(
    rows: Iterable[Row], *, region: str, price_list_version: str, now: datetime
) -> dict[str, Any]:
    """Turn price list rows into a sealed, loader-verified snapshot document.

    This is the only supported path to a presentable snapshot: it stamps the real source, seals
    the content hash and then runs the production loader over the result before returning.
    """
    if region not in REGION_NAMES:
        raise BuildError("the Region has no name in core/regions.py")
    instances: dict[str, dict[str, Any]] = {}
    gaps: dict[str, str] = {}
    conflicts: set[str] = set()
    storage: set[str | None] = set()
    for row in rows:
        if not _in_region(row, region):
            continue
        if _location_name(row["Location"]) != REGION_NAMES[region]:
            raise BuildError("the price list names this Region differently from core/regions.py")
        if _is_single_az_gp3(row):
            storage.add(_usd(row))
            continue
        if not _is_plain_shared_ec2(row):
            continue
        name = row["Instance Type"]
        match = _NAME.fullmatch(name)
        memory = _MEMORY.fullmatch(row["Memory"].replace(",", ""))
        vcpu = row["vCPU"]
        if not match or not memory or not vcpu.isdecimal():
            gaps.setdefault(_safe(name), "unparseable product attributes")
            continue
        category = _FAMILY_CATEGORY.get(match.group(1))
        if category is None:
            gaps.setdefault(_safe(name), "family not supported by sizing")
            continue
        if row["Current Generation"] == "No":
            # Older Regions still price types such as m1, c3 and m3, and some are the cheapest.
            gaps.setdefault(_safe(name), "previous generation")
            continue
        usd = _usd(row)
        if row["Unit"] != "Hrs" or usd is None or float(usd) <= 0:
            gaps.setdefault(_safe(name), "no single on-demand price")
            continue
        shape = {
            "name": name,
            "family": name.split(".")[0],
            "category": category,
            "architecture": "arm64" if "Graviton" in row["Physical Processor"] else "x86_64",
            "vcpu": int(vcpu),
            "memory_gb": float(memory.group(1)),
        }
        entry = instances.setdefault(name, {**shape, "prices": {}})
        if any(entry[key] != value for key, value in shape.items()):
            conflicts.add(name)
        previous = entry["prices"].setdefault(
            row["Operating System"].lower(), {"on_demand_hourly": usd}
        )
        if previous["on_demand_hourly"] != usd:
            conflicts.add(name)

    for name in sorted(conflicts):
        # Conflicting duplicate products: do not guess which one is right.
        gaps[name] = "conflicting duplicate prices"
        del instances[name]

    for name in sorted(instances):
        if "linux" not in instances[name]["prices"]:
            gaps[name] = "no Linux on-demand price in this Region"
            del instances[name]

    gp3 = storage.pop() if len(storage) == 1 else None
    if gp3 is None:
        raise BuildError("no single gp3 storage price")
    if not instances:
        raise BuildError("no usable EC2 prices")
    gaps["savings_plan_rates"] = "not in the Price List API so not included"

    document = seal(
        {
            "schema_version": SCHEMA_VERSION,
            "source": AWS_PRICE_LIST_SOURCE,
            "region": region,
            "currency": "USD",
            "generated_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "price_list_version": price_list_version,
            "storage_gp3_gb_month": gp3,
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


def _location_name(location: str) -> str:
    return f"Europe{location[2:]}" if location.startswith("EU (") else location


def _in_region(row: Row, region: str) -> bool:
    """An On-Demand row of the Region itself, not of an Outpost or a Local or Wavelength Zone."""
    return (
        row["TermType"] == "OnDemand"
        and row["Region Code"] == region
        and row["Location Type"] == "AWS Region"
    )


def _is_plain_shared_ec2(row: Row) -> bool:
    return (
        row["Tenancy"] == "Shared"
        and row["Pre Installed S/W"] == "NA"
        and row["CapacityStatus"] == "Used"
        and row["Operating System"] in {"Linux", "Windows"}
        and row["License Model"] == "No License required"
        and row["MarketOption"] == "OnDemand"  # not a prepaid Capacity Block, listed at 0
    )


def _is_single_az_gp3(row: Row) -> bool:
    return (
        row["Volume API Name"] == "gp3"
        and row["Unit"] == "GB-Mo"
        and row["EBS AZ Configuration"] in {"", "single-az"}
        and _GP3_USAGE.fullmatch(row["usageType"]) is not None
    )


# -- The price file ---------------------------------------------------------------------------


def read_rows(
    path: Path,
    *,
    version: str,
    offer: str = "AmazonEC2",
    columns: Collection[str] = _COLUMNS,
) -> Iterator[Row]:
    """Stream the rows of a price file, checking that it is the file we asked for.

    A few `"Name","value"` lines come before the header, whose first column is SKU.
    """
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        metadata: dict[str, str] = {}
        header: list[str] = []
        try:
            for line in reader:
                if line and line[0] == "SKU":
                    header = line
                    break
                if len(line) != 2 or len(metadata) >= 20:
                    break
                metadata[line[0]] = line[1]
        except (csv.Error, ValueError) as error:
            raise BuildError("the price file has a malformed header") from error
        if (
            metadata.get("FormatVersion") != "v1.0"
            or metadata.get("OfferCode") != offer
            or metadata.get("Version") != version
            or not set(columns).issubset(header)
            or len(set(header)) != len(header)
        ):
            raise BuildError("the price file is not in the expected format")
        try:
            for line in reader:
                yield dict(zip(header, line, strict=True))
        except (csv.Error, ValueError) as error:
            raise BuildError("the price file has a malformed row") from error


# -- Download (public files, no credentials) --------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None  # an unexpected redirect becomes an HTTPError


def _download(path: str, target: Path, limit: int) -> None:
    """Save PRICE_LIST_HOST + path. A short, oversize or redirected answer is an error."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(PRICE_LIST_HOST + path, timeout=TIMEOUT_SECONDS) as response:
            length = int(response.headers["Content-Length"])
            if not 0 < length <= limit:
                raise BuildError("the download has an unexpected size")
            with target.open("xb") as handle:
                shutil.copyfileobj(response, handle, 1 << 20)
    except (OSError, TypeError, ValueError) as error:
        raise BuildError(f"the download failed ({type(error).__name__})") from error
    if target.stat().st_size != length:
        raise BuildError("the download is incomplete")


def region_versions(index: object, base: str = EC2_BASE) -> dict[str, str]:
    """The commercial Regions of the public Region index, each with its price list version."""
    regions = index.get("regions") if isinstance(index, dict) else None
    if isinstance(regions, list) and all(isinstance(entry, dict) for entry in regions):
        # The Savings Plans index is a list, and names the address differently.
        regions = {
            str(entry.get("regionCode")): {"currentVersionUrl": entry.get("versionUrl")}
            for entry in regions
        }
    if not isinstance(regions, dict):
        raise BuildError("the Region index is not in the expected format")
    found: dict[str, str] = {}
    for code, entry in regions.items():
        if not _REGION_CODE.fullmatch(code):
            continue
        url = entry.get("currentVersionUrl") if isinstance(entry, dict) else None
        match = _VERSION_PATH.fullmatch(url) if isinstance(url, str) else None
        if match is None or match.group(1) != base or match.group(3) != code:
            raise BuildError("the Region index is not in the expected format")
        found[code] = match.group(2)
    return found


def fetch_versions(work: Path, base: str = EC2_BASE) -> dict[str, str]:
    target = work / "region_index.json"
    try:
        _download(f"{base}/current/region_index.json", target, MAX_INDEX_BYTES)
        return region_versions(json.loads(target.read_text(encoding="utf-8")), base)
    except ValueError as error:
        raise BuildError("the Region index is not JSON") from error
    finally:
        target.unlink(missing_ok=True)


def fetch_and_build(region: str, version: str, work: Path) -> dict[str, Any]:
    target = work / f"{region}.csv"
    try:
        _download(
            f"/offers/v1.0/aws/AmazonEC2/{version}/{region}/index.csv",
            target,
            MAX_PRICE_FILE_BYTES,
        )
        return build_document(
            read_rows(target, version=version),
            region=region,
            price_list_version=version,
            now=datetime.now(UTC),
        )
    finally:
        target.unlink(missing_ok=True)


def write_snapshot(
    document: Mapping[str, Any], output: Path, load: Callable[[Path], object] = load_snapshot
) -> None:
    """Write next to the old file, load it exactly as production does, then replace the old one."""
    temporary = output.with_name(output.name + ".partial")
    text = json.dumps(document, separators=(",", ":"), sort_keys=True)
    try:
        temporary.write_text(text + "\n", encoding="utf-8")
        load(temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--region", action="append", help="only this Region (repeatable)")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--work-dir", type=Path, help="where the temporary directory is made")
    args = parser.parse_args(argv)

    failed: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="price-list-", dir=args.work_dir) as name:
        work = Path(name)
        try:
            versions = fetch_versions(work)
        except BuildError as error:
            print(f"ERROR: {error}; nothing was written.", file=sys.stderr)
            return 1
        # A Region that we offer but the index no longer lists is reported, not skipped.
        wanted = sorted(set(args.region or versions.keys() | REGION_NAMES.keys()))
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for region in wanted:
            if region not in versions:
                failed[region] = "not a commercial Region of the price list"
                continue
            try:
                document = fetch_and_build(region, versions[region], work)
                write_snapshot(document, args.output_dir / f"{region}.json")
            except BuildError as error:
                failed[region] = str(error)
                continue
            except SnapshotRefusedError:
                failed[region] = "the snapshot failed its own verification"
                continue
            print(
                f"{region}: {len(document['instance_types'])} instance types, "
                f"{len(document['coverage_gaps'])} coverage gaps, version {versions[region]}",
                flush=True,
            )

    print(f"Wrote {len(wanted) - len(failed)} of {len(wanted)} snapshots.")
    for region, reason in failed.items():
        print(f"NOT WRITTEN {region}: {reason}", file=sys.stderr)
    print("Next, review and ship them (see the top of this script).")
    print("Refresh at least every 30 days; the backend refuses snapshots older than 35 days.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
