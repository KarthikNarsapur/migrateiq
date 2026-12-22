"""The snapshot builder (a human-run script): its output must pass the production loader.

The rows are synthetic, in the shape of AWS's public price list CSV. No test uses the network.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import sys
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.price_snapshot import HASH_KEY, load_snapshot, parse_snapshot, seal
from migrateiq.core.regions import REGION_NAMES

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_price_snapshot.py"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def builder() -> Any:
    spec = importlib.util.spec_from_file_location("build_price_snapshot", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_price_snapshot"] = module
    spec.loader.exec_module(module)
    return module


VERSION = "20261201000000"


def product(name: str, os: str, usd: str, **extra: str) -> dict[str, str]:
    """An On-Demand compute row. `extra` overrides columns by their CSV name."""
    return {
        "SKU": "SYNTHETIC",
        "TermType": "OnDemand",
        "Unit": "Hrs",
        "PricePerUnit": usd,
        "Currency": "USD",
        "Location": "Asia Pacific (Mumbai)",
        "Location Type": "AWS Region",
        "Region Code": "ap-south-1",
        "Instance Type": name,
        "Current Generation": "Yes",
        "vCPU": "2",
        "Memory": "8 GiB",
        "Physical Processor": "SYNTHETIC",
        "Tenancy": "Shared",
        "Operating System": os,
        "License Model": "No License required",
        "CapacityStatus": "Used",
        "MarketOption": "OnDemand",
        "Pre Installed S/W": "NA",
        "Volume API Name": "",
        "EBS AZ Configuration": "",
        "usageType": f"APS3-BoxUsage:{name}",
        **extra,
    }


def gp3(usage: str = "APS3-EBS:VolumeUsage.gp3", usd: str = "0.0912", **extra: str):
    return product(
        "",
        "",
        usd,
        **{
            "Unit": "GB-Mo",
            "Tenancy": "",
            "Volume API Name": "gp3",
            "EBS AZ Configuration": "single-az",
            "usageType": usage,
            **extra,
        },
    )


def build(
    builder: Any,
    products: list[dict[str, str]],
    storage: list[dict[str, str]] | None = None,
    region: str = "ap-south-1",
) -> dict[str, Any]:
    rows = [*products, *([gp3()] if storage is None else storage)]
    return builder.build_document(rows, region=region, price_list_version="v1", now=NOW)


def names(document: dict[str, Any]) -> list[str]:
    return [t["name"] for t in document["instance_types"]]


def gaps(document: dict[str, Any]) -> dict[str, str]:
    return {g["item"]: g["reason"] for g in document["coverage_gaps"]}


def test_output_passes_the_production_loader(builder: Any) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1010000000"),
            product("m6i.large", "Windows", "0.2000000000"),
            product("c7g.large", "Linux", "0.07", **{"Physical Processor": "AWS Graviton3"}),
        ],
    )
    provider = parse_snapshot(json.loads(json.dumps(document)), now=NOW)
    assert provider.source == "aws-price-list"
    assert str(provider.storage_gb_month()) == "0.0912"
    arm = [t for t in provider.instance_types() if t.name == "c7g.large"][0]
    assert arm.architecture.value == "arm64"
    assert HASH_KEY in document
    (m6i,) = [t for t in document["instance_types"] if t["name"] == "m6i.large"]
    assert m6i["prices"] == {
        "linux": {"on_demand_hourly": "0.101"},
        "windows": {"on_demand_hourly": "0.2"},
    }


def test_gaps_are_recorded_not_silent(builder: Any) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1"),
            product("p4d.24xlarge", "Linux", "30"),  # unsupported family
            product("m6i.xlarge", "Windows", "0.4"),  # no Linux price
            product("r6i.large", "Linux", "0"),  # zero price
            product("c7i.metal-24xl", "Linux", "4"),  # a name that is not read
            product("m3.medium", "Linux", "0.01", **{"Current Generation": "No"}),
        ],
    )
    found = gaps(document)
    assert found["p4d.24xlarge"] == "family not supported by sizing"
    assert found["m6i.xlarge"] == "no Linux on-demand price in this Region"
    assert found["r6i.large"] == "no single on-demand price"
    assert found["c7i.metal-24xl"] == "unparseable product attributes"
    assert found["m3.medium"] == "previous generation"
    assert "savings_plan_rates" in found
    assert names(document) == ["m6i.large"]


@pytest.mark.parametrize(
    "other",
    [
        {"Tenancy": "Dedicated"},
        {"Pre Installed S/W": "SQL Std"},
        {"CapacityStatus": "AllocatedCapacityReservation"},
        {"License Model": "Bring your own license"},
        {"TermType": "Reserved"},
        {"MarketOption": "CapacityBlock"},
        {"Region Code": "us-east-1"},
        {"Region Code": ""},
        {"Location Type": "AWS Local Zone"},
        {"Location Type": "AWS Wavelength Zone"},
        {"Location Type": "AWS Outposts"},
        {"Operating System": "RHEL"},
    ],
)
def test_rows_that_are_not_plain_on_demand_in_the_region_are_ignored(
    builder: Any, other: dict[str, str]
) -> None:
    rows = [product("m6i.large", "Linux", "0.1"), product("m6i.xlarge", "Linux", "9", **other)]
    assert names(build(builder, rows)) == ["m6i.large"]
    # And such a row cannot make the real price of the same type ambiguous.
    rows = [product("m6i.large", "Linux", "0.1"), product("m6i.large", "Linux", "9", **other)]
    assert names(build(builder, rows)) == ["m6i.large"]


def test_nothing_is_built_when_prices_are_missing(builder: Any) -> None:
    with pytest.raises(builder.BuildError):
        build(builder, [product("m6i.large", "Linux", "0.1")], storage=[])
    with pytest.raises(builder.BuildError):
        build(builder, [])


@pytest.mark.parametrize(
    "wrong", [{"Unit": "Quantity"}, {"Currency": "CNY"}, {"PricePerUnit": "1e3"}]
)
def test_a_price_in_another_unit_or_currency_is_not_used(
    builder: Any, wrong: dict[str, str]
) -> None:
    rows = [product("m6i.large", "Linux", "0.1"), product("m6i.xlarge", "Linux", "1", **wrong)]
    assert names(build(builder, rows)) == ["m6i.large"]


@pytest.mark.parametrize("prefix", ["", "APS3-", "EUC1-", "USW2-"])
def test_gp3_is_the_single_az_price_whatever_the_regions_prefix(builder: Any, prefix: str) -> None:
    storage = [
        gp3(
            f"{prefix}EBS:VolumeUsage.MULTI_AZ_1.gp3",
            "0.16",
            **{"EBS AZ Configuration": "multi-az-1"},
        ),
        gp3(f"{prefix}EBS:VolumeUsage.gp3", "0.0800000000"),
        gp3(f"{prefix}EBS:VolumeP-IOPS.gp3", "0.005", Unit="IOPS-Mo"),
    ]
    document = build(builder, [product("m6i.large", "Linux", "0.1")], storage)
    assert document["storage_gp3_gb_month"] == "0.08"


def test_only_a_multi_az_gp3_price_or_two_prices_is_a_refusal(builder: Any) -> None:
    rows = [product("m6i.large", "Linux", "0.1")]
    for storage in (
        [gp3("EBS:VolumeUsage.MULTI_AZ_1.gp3")],
        [gp3("EBS:VolumeUsage.gp3", **{"EBS AZ Configuration": "multi-az-1"})],
        [gp3(usd="0.08"), gp3(usd="0.09")],
        [gp3(usd="0.08"), gp3(usd="free")],
    ):
        with pytest.raises(builder.BuildError, match="gp3"):
            build(builder, rows, storage)


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("u-6tb1.56xlarge", "u-6tb1"),
        ("u7i-12tb.224xlarge", "u7i-12tb"),
        ("u7in-16tb.224xlarge", "u7in-16tb"),
    ],
)
def test_high_memory_names_are_read(builder: Any, name: str, family: str) -> None:
    row = product(name, "Linux", "46.40391", vCPU="224", Memory="6,144 GiB")
    (entry,) = build(builder, [row])["instance_types"]
    assert (entry["family"], entry["category"]) == (family, "high_memory")
    assert (entry["vcpu"], entry["memory_gb"]) == (224, 6144.0)


def test_builder_output_is_sealed_by_the_production_seal(builder: Any) -> None:
    document = build(builder, [product("m6i.large", "Linux", "0.1")])
    assert seal(document) == document


def test_a_region_whose_name_differs_or_is_unknown_is_refused(builder: Any) -> None:
    row = product("m6i.large", "Linux", "0.1", Location="Asia Pacific (Elsewhere)")
    with pytest.raises(builder.BuildError, match="names this Region differently"):
        build(builder, [row])
    with pytest.raises(builder.BuildError, match="no name"):
        build(builder, [product("m6i.large", "Linux", "0.1")], region="zz-nowhere-1")
    # The price list still says "EU (...)" for some European Regions.
    europe = {"Region Code": "eu-west-1", "Location": "EU (Ireland)"}
    document = build(
        builder,
        [product("m6i.large", "Linux", "0.1", **europe)],
        [gp3("EU-EBS:VolumeUsage.gp3", **europe)],
        region="eu-west-1",
    )
    assert document["region"] == "eu-west-1"


def test_script_holds_no_secret_or_account_id() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    import re

    assert not re.search(r"\b[0-9]{12}\b", text)
    assert "AKIA" not in text and "aws_secret" not in text.lower()


def test_importing_the_script_does_not_import_boto3_or_touch_the_network() -> None:
    import subprocess

    code = (
        "import importlib.util, sys;"
        f"s=importlib.util.spec_from_file_location('b', {str(SCRIPT)!r});"
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m);"
        "print('boto3' in sys.modules)"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={
            "PYTHONPATH": str(SCRIPT.parents[1] / "backend" / "src"),
            # On a self-hosted runner the installed Python finds its own library through this.
            "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
        },
    )
    assert out.stdout.strip() == "False"


@pytest.mark.parametrize(
    "second",
    [{"PricePerUnit": "0.2"}, {"vCPU": "4"}, {"Memory": "16 GiB"}],
)
def test_conflicting_duplicates_become_a_gap_not_a_guess(
    builder: Any, second: dict[str, str]
) -> None:
    document = build(
        builder,
        [
            product("m6i.large", "Linux", "0.1"),
            {**product("m6i.large", "Linux", "0.1"), **second},
            product("m6i.xlarge", "Linux", "0.2"),
            product("m6i.xlarge", "Linux", "0.2"),  # identical duplicate is fine
        ],
    )
    assert names(document) == ["m6i.xlarge"]
    assert gaps(document)["m6i.large"] == "conflicting duplicate prices"


# -- The price file and the download ----------------------------------------------------------


def price_file(rows: list[dict[str, str]], *, version: str = VERSION, **metadata: str) -> bytes:
    lines = {
        "FormatVersion": "v1.0",
        "Disclaimer": 'SYNTHETIC, with a "quote"',
        "Publication Date": "2026-12-01T00:00:00Z",
        "Version": version,
        "OfferCode": "AmazonEC2",
        **metadata,
    }
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerows(lines.items())
    writer.writerow(rows[0])
    writer.writerows(row.values() for row in rows)
    return buffer.getvalue().encode()


def test_the_rows_of_a_price_file_are_read_after_its_metadata(builder: Any, tmp_path: Path) -> None:
    rows = [product("m6i.large", "Linux", "0.1"), gp3()]
    path = tmp_path / "index.csv"
    path.write_bytes(price_file(rows))
    assert list(builder.read_rows(path, version=VERSION)) == rows


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html>not a price list</html>",
        price_file([gp3()], version="20250101000000"),
        price_file([gp3()], OfferCode="AmazonRDS"),
        price_file([gp3()], FormatVersion="v2.0"),
        price_file([{k: v for k, v in gp3().items() if k != "MarketOption"}]),
        price_file([gp3()]) + b'"cut","off"\r\n',
        price_file([gp3()]) + b'"cut off',
        b'"stray" quote,"x"\n' + price_file([gp3()]),
        b'"\xff","x"\n' + price_file([gp3()]),
        b'"' + b"a" * 200_000 + b'","x"\n' + price_file([gp3()]),
    ],
)
def test_an_unexpected_or_cut_off_file_is_refused(
    builder: Any, tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "index.csv"
    path.write_bytes(content)
    with pytest.raises(builder.BuildError):
        list(builder.read_rows(path, version=VERSION))


def index(*codes: str) -> dict[str, Any]:
    url = "/offers/v1.0/aws/AmazonEC2/{}/{}/index.json"
    return {
        "regions": {
            c: {"regionCode": c, "currentVersionUrl": url.format(VERSION, c)} for c in codes
        }
    }


def test_only_commercial_regions_are_taken_from_the_index(builder: Any) -> None:
    listed = index(
        "ap-south-1", "us-east-1", "us-gov-east-1", "cn-north-1", "ap-south-1-del-1",
        "us-east-1-wl1-bos1", "us-east-1-wl1", "us-iso-east-1", "us-isob-east-1", "eu-isoe-west-1",
    )  # fmt: skip
    assert builder.region_versions(listed) == {"ap-south-1": VERSION, "us-east-1": VERSION}


@pytest.mark.parametrize(
    "url",
    [
        None,
        "https://example.com/index.json",
        f"/offers/v1.0/aws/AmazonEC2/{VERSION}/us-east-1/index.json",  # another Region
        f"/offers/v1.0/aws/AmazonEC2/{VERSION}/../ap-south-1/index.json",
        "/offers/v1.0/aws/AmazonEC2/latest/ap-south-1/index.json",
    ],
)
def test_an_index_with_an_unexpected_address_is_refused(builder: Any, url: object) -> None:
    with pytest.raises(builder.BuildError):
        builder.region_versions({"regions": {"ap-south-1": {"currentVersionUrl": url}}})


class FakeWeb:
    """Stands in for the opener: path to content. Records what was asked for."""

    def __init__(self, files: dict[str, bytes], cut: int = 0) -> None:
        self.files = files
        self.cut = cut
        self.asked: list[str] = []

    def open(self, url: str, timeout: float) -> Any:
        assert timeout > 0
        self.asked.append(url)
        path = url.removeprefix("https://pricing.us-east-1.amazonaws.com")
        if path not in self.files:
            raise urllib.error.URLError("not there")
        content = self.files[path]
        body = io.BytesIO(content[: len(content) - self.cut])
        body.headers = {"Content-Length": str(len(content))}  # type: ignore[attr-defined]
        return body


def web(builder: Any, monkeypatch: pytest.MonkeyPatch, regions: dict[str, bytes], **kw: int) -> Any:
    files = {builder.INDEX_PATH: json.dumps(index(*REGION_NAMES)).encode()}
    for region, content in regions.items():
        files[f"/offers/v1.0/aws/AmazonEC2/{VERSION}/{region}/index.csv"] = content
    fake = FakeWeb(files, **kw)
    monkeypatch.setattr(builder.urllib.request, "build_opener", lambda *_: fake)
    return fake


MUMBAI = [product("m6i.large", "Linux", "0.1"), gp3()]


def test_main_writes_the_good_regions_and_reports_the_others(
    builder: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    web(builder, monkeypatch, {"ap-south-1": price_file(MUMBAI)})
    out, work = tmp_path / "out", tmp_path / "work"
    out.mkdir()
    work.mkdir()
    (out / "us-east-1.json").write_text("the old one")
    code = builder.main(["--output-dir", str(out), "--work-dir", str(work)])
    assert code == 1  # the 34 others could not be downloaded
    assert load_snapshot(out / "ap-south-1.json").region == "ap-south-1"
    assert (out / "us-east-1.json").read_text() == "the old one"
    assert sorted(p.name for p in out.iterdir()) == ["ap-south-1.json", "us-east-1.json"]
    assert list(work.iterdir()) == []  # the downloads are gone
    captured = capsys.readouterr()
    assert "Wrote 1 of 35 snapshots." in captured.out
    assert captured.err.count("NOT WRITTEN") == 34
    assert "\n" not in (out / "ap-south-1.json").read_text().rstrip("\n")  # compact


def test_main_can_build_one_region(
    builder: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = web(builder, monkeypatch, {"ap-south-1": price_file(MUMBAI)})
    args = ["--output-dir", str(tmp_path), "--region", "ap-south-1"]
    assert builder.main(args) == 0
    assert len(fake.asked) == 2
    assert builder.main([*args, "--region", "us-gov-east-1"]) == 1


def test_a_cut_off_download_writes_nothing(
    builder: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web(builder, monkeypatch, {"ap-south-1": price_file(MUMBAI)}, cut=1)
    with pytest.raises(builder.BuildError, match="incomplete"):
        builder._download(builder.INDEX_PATH, tmp_path / "x", 1_000_000)
    with pytest.raises(builder.BuildError, match="size"):
        builder._download(builder.INDEX_PATH, tmp_path / "y", 10)
    assert builder.main(["--output-dir", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()


def test_a_snapshot_that_fails_its_check_does_not_replace_the_old_file(
    builder: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = build(builder, [product("m6i.large", "Linux", "0.1")])
    document["generated_at"] = "2020-01-01T00:00:00Z"  # stale, and no longer sealed
    web(builder, monkeypatch, {})
    monkeypatch.setattr(builder, "fetch_and_build", lambda *_: document)
    old = tmp_path / "ap-south-1.json"
    old.write_text("the old one")
    assert builder.main(["--output-dir", str(tmp_path), "--region", "ap-south-1"]) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["ap-south-1.json"]
    assert old.read_text() == "the old one"


def test_redirects_are_not_followed(builder: Any) -> None:
    assert builder._NoRedirect().redirect_request(None, None, 302, "", {}, "https://x") is None
