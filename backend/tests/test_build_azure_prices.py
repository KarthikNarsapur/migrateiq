"""The builder of the Azure list price files. The rows are invented, in the shape of the API.

No test uses the network: a request that a test does not expect fails.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.azure_prices import load_azure_prices, parse_azure_prices

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_azure_prices.py"
PAGE = "https://prices.azure.com/api/retail/prices?page=1"


@pytest.fixture(scope="module")
def builder() -> Any:
    spec = importlib.util.spec_from_file_location("build_azure_prices", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_azure_prices"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test must not use the network")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refuse)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)


def row(service: str, product: str, name: str, price: str, **extra: Any) -> dict[str, Any]:
    return {
        "serviceName": service,
        "productName": product,
        "skuName": name,
        "meterName": name,
        "armSkuName": "",
        "unitOfMeasure": "1 Hour",
        "retailPrice": Decimal(price),
        "tierMinimumUnits": Decimal("0.0"),
        "type": "Consumption",
        "currencyCode": "USD",
        **extra,
    }


def server(price: str = "0.2", system: str = "", **extra: Any) -> dict[str, Any]:
    product = f"Virtual Machines Dsv5 Series{system}"
    return row(
        "Virtual Machines", product, "D4s v5", price, **{"armSkuName": "Standard_D4s_v5", **extra}
    )


def disk(name: str = "P10 LRS", price: str = "20", **extra: Any) -> dict[str, Any]:
    kind = {"P": "Premium SSD", "E": "Standard SSD", "S": "Standard HDD"}[name[0]]
    fields = {"meterName": f"{name} Disk", "unitOfMeasure": "1/Month", **extra}
    return row("Storage", f"{kind} Managed Disks", name, price, **fields)


def blob(name: str, price: str, start: int = 0, product: str = "", **extra: Any) -> dict[str, Any]:
    fields = {
        "meterName": f"{name} Data Stored",
        "unitOfMeasure": "1 GB/Month",
        "tierMinimumUnits": Decimal(f"{start}.0"),
        **extra,
    }
    return row("Storage", f"General Block Blob v2{product}", name, price, **fields)


def build(builder: Any, *rows: dict[str, Any]) -> dict[str, Any]:
    """The file of a server, a disk and `rows`, as the reader gets it."""
    now = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    base = [server(armSkuName="Standard_Base"), disk("S4 LRS", "1.5")]
    document = json.loads(json.dumps(builder.build_document("eastus", [*base, *rows], now)))
    parse_azure_prices(document)
    return document


def picked(builder: Any, *rows: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The prices that come from `rows`, by group."""
    prices = build(builder, *rows)["prices"]
    del prices["vm_linux"]["standard_base"], prices["disk"]["s4 lrs"]
    return {group: one for group, one in prices.items() if one}


def test_servers_are_picked_by_system(builder: Any) -> None:
    rows = [server("0.200"), server("0.4", " Windows")]
    assert picked(builder, *rows) == {
        "vm_linux": {"standard_d4s_v5": "0.2"},
        "vm_windows": {"standard_d4s_v5": "0.4"},
    }


def test_a_product_that_ends_in_win_is_windows(builder: Any) -> None:
    size = {"armSkuName": "Standard_NCC40ads_H100_v5"}
    rows = [
        server("8.9", productName="Virtual Machines NCCadsv5 Srs", **size),
        server("10.74", productName="Virtual Machines NCCadsv5 Srs Win", **size),
    ]
    assert picked(builder, *rows) == {
        "vm_linux": {"standard_ncc40ads_h100_v5": "8.9"},
        "vm_windows": {"standard_ncc40ads_h100_v5": "10.74"},
    }
    assert "vm_linux" not in picked(builder, rows[1])


@pytest.mark.parametrize(
    "other",
    [
        {"skuName": "D4s v5 Spot"},
        {"skuName": "D4s v5 Low Priority"},
        {"productName": "Dsv5 Series Cloud Services"},
        {"productName": "Dsv5 Series CloudServices"},
        {"meterName": "D4s v5 - Expired"},
        {"unitOfMeasure": "1/Month"},
        {"armSkuName": ""},
        {"type": "Reservation"},
        {"type": "DevTestConsumption"},
        {"currencyCode": "EUR"},
        {"retailPrice": Decimal("0.0")},
    ],
)
def test_other_server_rows_are_not_used(builder: Any, other: dict[str, Any]) -> None:
    assert picked(builder, server("9", **other)) == {}
    # And such a row does not make the real price unclear.
    both = picked(builder, server(), server("9", **other))
    assert both == {"vm_linux": {"standard_d4s_v5": "0.2"}}


def test_disks(builder: Any) -> None:
    rows = [
        disk("P10 LRS", "20"),
        disk("P10 ZRS", "30"),
        disk("E10 LRS", "9.6"),
        disk("S20 LRS", "21.76"),
        disk("P20 LRS", "3", meterName="P20 LRS Disk Mount"),
        disk("P30 LRS", "3", unitOfMeasure="1/Hour"),
        disk("P40 LRS", "3", productName="Standard SSD Managed Disks"),
        disk("P50 LRS", "3", productName="Azure Premium SSD v2"),
        disk("P60 LRS", "0"),
    ]
    assert picked(builder, *rows) == {
        "disk": {"p10 lrs": "20", "p10 zrs": "30", "e10 lrs": "9.6", "s20 lrs": "21.76"}
    }


def test_blobs_with_and_without_steps(builder: Any) -> None:
    lake = " Hierarchical Namespace"
    rows = [
        # The API gives them in any order.
        blob("Hot LRS", "0.018", 512000),
        blob("Hot LRS", "0.02"),
        blob("Hot LRS", "0.019", 51200),
        blob("Cool RA-GZRS", "0.03"),
        blob("Archive GRS", "0.003", product=lake),
        blob("Hot ZRS", "9", meterName="Hot ZRS Write Operations"),
        blob("Hot ZRS", "9", unitOfMeasure="10K"),
        blob("Premium LRS", "9"),
        blob("Hot ZRS", "9", productName="Blob Storage"),
    ]
    assert picked(builder, *rows) == {
        "blob": {
            "cool ra-gzrs": [[0, "0.03"]],
            "hot lrs": [[0, "0.02"], [51200, "0.019"], [512000, "0.018"]],
        },
        "lake": {"archive grs": [[0, "0.003"]]},
    }


@pytest.mark.parametrize(
    "steps",
    [
        {51200: "0.019", 512000: "0.018"},  # no first step
        {0: "0", 51200: "0.019", 512000: "0.018"},
        {0: "0.02", 512000: "0.018"},  # a gap
        {0: "0.02", 51200: "0", 512000: "0.018"},
        {0: "0.02", 51200: "0.019"},  # no last step
        {0: "0.02", 1000: "0.019"},
    ],
)
def test_a_price_with_a_missing_step_is_left_out_and_listed(
    builder: Any, steps: dict[int, str]
) -> None:
    rows = [blob("Hot LRS", price, start) for start, price in steps.items()]
    document = build(builder, *rows, blob("Hot ZRS", "0.03"))
    assert document["prices"]["blob"] == {"hot zrs": [[0, "0.03"]]}
    assert document["coverage_gaps"] == [
        {"item": "blob hot lrs", "reason": "unexpected price steps"}
    ]


def test_a_flat_price_that_starts_at_a_size_is_left_out_and_listed(builder: Any) -> None:
    document = build(builder, disk(tierMinimumUnits=Decimal("32.0")))
    assert "p10 lrs" not in document["prices"]["disk"]
    assert document["coverage_gaps"] == [
        {"item": "disk p10 lrs", "reason": "unexpected price steps"}
    ]


def test_two_values_are_left_out_and_listed(builder: Any) -> None:
    rows = [
        server("0.2"),
        server("0.3"),
        blob("Hot LRS", "0.02"),
        blob("Hot LRS", "0.019", 51200),
        blob("Hot LRS", "0.0195", 51200),
        blob("Hot LRS", "0.018", 512000),
        disk("P10 LRS", "20"),
        disk("P10 LRS", "20.0"),  # the same value twice is clear
    ]
    document = build(builder, *rows)
    assert "standard_d4s_v5" not in document["prices"]["vm_linux"]
    assert document["prices"]["blob"] == {}
    assert document["prices"]["disk"]["p10 lrs"] == "20"
    assert document["coverage_gaps"] == [
        {"item": "blob hot lrs", "reason": "several prices"},
        {"item": "vm_linux standard_d4s_v5", "reason": "several prices"},
    ]


@pytest.mark.parametrize(("name", "group"), [("PostgreSQL", "postgresql"), ("MySQL", "mysql")])
def test_flexible_servers(builder: Any, name: str, group: str) -> None:
    service = f"Azure Database for {name}"
    general = f"{service} Flexible Server General Purpose Ddsv5 Series Compute"
    memory = f"{service} Flexible Server Memory Optimized Eadsv5 Series Compute"
    burstable = f"{service} Flexible Server Burstable BS Series Compute"
    storage = f"{service} Flexible Server Storage"
    data = {"meterName": "Storage Data Stored", "unitOfMeasure": "1 GB/Month"}
    rows = [
        row(service, general, "vCore", "0.1"),
        row(service, general, "1 vCore", "0.1"),
        row(service, general, "2 vCore", "0.2", meterName="vCore"),
        row(service, memory, "vCore", "0.13"),
        row(service, burstable, "Standard_B2ms2", "0.14", meterName="B2MS"),
        row(service, burstable, "B1MS", "0.017"),
        row(service, burstable, "B4ms", "0.28", meterName="B4ms vCore"),
        row(service, burstable, "Basic", "0.0085"),
        row(service, storage, "Storage", "0.115", **data),
        row(service, storage, "Storage ZRS", "9", **data),
        row(service, storage, "Storage", "9", meterName="Paid IO", unitOfMeasure="1M"),
        row(service, f"{service} Single Server General Purpose - Compute Gen5", "vCore", "9"),
        row(service, f"{service} Extended Support", "vCore", "9"),
        row(service, general, "vCore", "9", unitOfMeasure="1/Month"),
    ]
    assert picked(builder, *rows) == {
        group: {"b1ms": "0.017", "b2ms": "0.14", "b4ms": "0.28", "ddsv5": "0.1", "eadsv5": "0.13"},
        "storage": {group: "0.115"},
    }


def test_sql_compute_licence_storage_and_dtu(builder: Any) -> None:
    pool = "SQL Database Single/Elastic Pool General Purpose"
    managed = "SQL Managed Instance Business Critical"
    data = {"unitOfMeasure": "1 GB/Month"}
    day = {"unitOfMeasure": "1/Day"}
    database, instance = "SQL Database", "SQL Managed Instance"
    zone = "General Purpose Zone Redundancy"
    rows = [
        row(database, f"{pool} - Compute Gen5", "1 vCore", "0.15", meterName="vCore"),
        row(database, f"{pool} - Compute Gen5", "vCore", "0.15"),
        row(database, f"{pool} - Compute Gen5", "2 vCore", "0.3", meterName="vCore"),
        row(
            database,
            f"{pool} - Compute Gen5",
            "1 vCore Zone Redundancy",
            "0.09",
            meterName="Zone Redundancy vCore",
        ),
        row(database, f"{pool} - Compute Gen4", "vCore", "9"),
        row(database, "SQL Database General Purpose - Serverless - Compute Gen5", "vCore", "9"),
        row(instance, f"{managed} - Compute Gen5", "vCore", "0.3"),
        row(database, f"{pool} - SQL License", "vCore", "0.1"),
        row(instance, f"{managed} - SQL License", "vCore", "0.375"),
        row(
            database,
            f"{pool} - Storage",
            "General Purpose",
            "0.115",
            meterName="General Purpose Data Stored",
            **data,
        ),
        row(
            database,
            f"{pool} - Storage",
            "General Purpose",
            "9",
            meterName="General Purpose Data Stored - Free",
            **data,
        ),
        row(database, f"{pool} - Storage", zone, "0.23", meterName=f"{zone} Data Stored", **data),
        row(database, "SQL Database Single Standard", "S2", "2.42", meterName="S2 DTUs", **day),
        # From S4 on, the meter is that of 10 DTUs, but the price is that of the whole size.
        row(database, "SQL Database Single Standard", "S4", "9.678", meterName="10 DTUs", **day),
        row(database, "SQL Database Single Standard", "10 DTU", "9", meterName="10 DTUs", **day),
        row(database, "SQL Database Single Standard", "S2 Secondary", "9", **day),
        row(database, "SQL Database Single Premium", "P1", "15", meterName="P1 DTU", **day),
        row(database, "SQL Database Single Basic", "B", "0.161", meterName="B DTU"),  # by the hour
    ]
    assert picked(builder, *rows) == {
        "sql": {"database gp": "0.15", "instance bc": "0.3"},
        "sql_licence": {"database gp": "0.1", "instance bc": "0.375"},
        "sql_dtu": {"premium 125": "15", "standard 200": "9.678", "standard 50": "2.42"},
        "storage": {"database gp": "0.115"},
    }


def test_small_and_large_prices_are_written_without_an_exponent(builder: Any) -> None:
    rows = [disk("P10 LRS", "1E+3"), disk("P20 LRS", "0.00000001")]
    assert picked(builder, *rows) == {"disk": {"p10 lrs": "1000", "p20 lrs": "0.00000001"}}


def test_no_file_without_servers_or_disks_or_with_a_price_that_cannot_be_written(
    builder: Any,
) -> None:
    now = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    for rows in ([], [server()], [disk()]):
        with pytest.raises(builder.BuildError, match="no prices"):
            builder.build_document("eastus", rows, now)
    with pytest.raises(builder.BuildError, match="own checks"):
        builder.build_document("eastus", [server(), disk(price="0.00000000001")], now)


# -- The requests ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://prices.azure.com/api",
        "https://prices.azure.com.example.com/api",
        "https://prices.azure.com:444/api",
        "https://prices.azure.com@example.com/api",
        "https://example.com/https://prices.azure.com/",
        "file:///etc/passwd",
    ],
)
def test_an_address_outside_the_host_is_not_asked(builder: Any, url: str) -> None:
    with pytest.raises(builder.BuildError, match="outside its own host"):
        builder.fetch(url)


def test_a_redirect_is_not_followed(builder: Any) -> None:
    assert builder._NoRedirect().redirect_request(None, None, 302, "", {}, "https://x.test") is None


def answer(monkeypatch: pytest.MonkeyPatch, *answers: bytes | Exception) -> list[tuple[Any, ...]]:
    """Give `answers` one after the other. The list gets what was asked."""
    asked: list[tuple[Any, ...]] = []
    left = iter(answers)

    def give(_self: object, *args: Any, **_kwargs: Any) -> BytesIO:
        asked.append(args)
        one = next(left)
        if isinstance(one, Exception):
            raise one
        return BytesIO(one)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", give)
    return asked


def test_a_failed_request_is_tried_again_and_carries_nothing_but_its_address(
    builder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = urllib.error.URLError("x")
    asked = answer(monkeypatch, failed, b"<html>", b'{"price": 0.1}')
    assert builder.fetch(PAGE) == {"price": Decimal("0.1")}
    assert asked == [(PAGE,)] * 3  # no header, so no key and no account


def test_no_usable_answer_is_an_error(builder: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, *[TimeoutError()] * builder.TRIES)
    with pytest.raises(builder.BuildError, match="did not answer: TimeoutError"):
        builder.fetch(PAGE)
    monkeypatch.setattr(builder, "MAX_BYTES", 5)
    answer(monkeypatch, b"[1, 2, 3]")
    with pytest.raises(builder.BuildError, match="too large"):
        builder.fetch(PAGE)


def test_all_pages_are_read(builder: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [{"Items": [1], "NextPageLink": PAGE}, {"Items": [2], "NextPageLink": None}]
    monkeypatch.setattr(builder, "fetch", lambda _url: pages.pop(0))
    assert builder.rows("x eq 'y'") == [1, 2]


def test_unfinished_pages_are_an_error(builder: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builder, "fetch", lambda _url: {"Items": [1], "NextPageLink": PAGE})
    with pytest.raises(builder.BuildError, match="more pages"):
        builder.rows("x")


def test_only_public_regions_are_built(builder: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["westeurope", "eastus", "eastus", "usgovvirginia", "attdallas1", "", "Global", "a/b"]
    monkeypatch.setattr(builder, "rows", lambda _query: [{"armRegionName": n} for n in names])
    assert builder.regions() == ["eastus", "westeurope"]


def test_the_licence_is_the_global_one_and_all_must_be_there(
    builder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    everywhere = [{"location": "Global", "productName": name} for name in builder._SQL_LICENCE]
    government = {"location": "US Gov", "productName": everywhere[0]["productName"]}
    monkeypatch.setattr(builder, "rows", lambda _query: [*everywhere, government])
    assert builder.licences() == everywhere
    monkeypatch.setattr(builder, "rows", lambda _query: [*everywhere[1:], government])
    with pytest.raises(builder.BuildError):
        builder.licences()


def test_one_series_of_mysql_has_a_price_for_each_size(builder: Any) -> None:
    service = "Azure Database for MySQL"
    product = f"{service} Flexible Server Memory Optimized Edsv5 Series Compute"
    rows = [
        row(service, product, "Standard_E4d_v5", "0.539", meterName="4 vCore"),
        row(service, product, "Standard_E104id_v5", "9", meterName="104 vCore"),
    ]
    assert picked(builder, *rows) == {"mysql": {"e4ds_v5": "0.539"}}


def test_a_price_that_is_there_twice_once_rounded_is_the_lower_one(builder: Any) -> None:
    service = "Azure Database for PostgreSQL"
    product = f"{service} Flexible Server General Purpose Ddsv5 Series Compute"
    rounded = [row(service, product, "vCore", "0.133"), row(service, product, "1 vCore", "0.1325")]
    assert picked(builder, *rounded) == {"postgresql": {"ddsv5": "0.1325"}}
    different = [
        row(service, product, "vCore", "0.135"),
        row(service, product, "1 vCore", "0.1325"),
    ]
    assert picked(builder, *different) == {}


def test_a_region_that_fails_keeps_its_file_and_the_others_are_written(
    builder: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    licences = [
        row("SQL Database", name, "vCore", "0.1", location="Global")
        for name in builder._SQL_LICENCE
    ]

    def rows(query: str) -> list[dict[str, Any]]:
        if "SQL License" in query:
            return licences
        if "'westeurope'" in query:
            raise builder.BuildError("the price API did not answer: TimeoutError")
        return {"Virtual Machines": [server()], "Storage": [disk()]}.get(query.split("'")[-2], [])

    monkeypatch.setattr(builder, "rows", rows)
    monkeypatch.setattr(builder, "OUTPUT_DIR", tmp_path)
    (tmp_path / "westeurope.json").write_text("before", encoding="ascii")
    arguments = ["build_azure_prices.py", "--region", "eastus", "--region", "westeurope"]
    monkeypatch.setattr(sys, "argv", arguments)
    assert builder.main() == 1
    assert "error: westeurope" in capsys.readouterr().err
    assert (tmp_path / "westeurope.json").read_text(encoding="ascii") == "before"
    prices = load_azure_prices(tmp_path / "eastus.json")
    assert prices.price("vm_linux", "standard_d4s_v5") == Decimal("0.2")
    assert prices.price("sql_licence", "database gp") == Decimal("0.1")


def test_a_region_name_that_is_a_path_is_refused(
    builder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["build_azure_prices.py", "--region", "../x"])
    with pytest.raises(SystemExit):
        builder.main()


def test_the_script_names_no_key_and_no_other_host() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "environ" not in text and "Authorization" not in text
    hosts = {part.split("/")[0].split('"')[0] for part in text.split("https://")[1:]}
    assert hosts == {"prices.azure.com", "prices.azure.com:443"}
