"""An Azure estate without any cost in its file: the Azure side is an estimate at list prices."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core.azure_move import AzureMovePlan, Kind, NoSaving, Note, Reason, plan_azure_move
from migrateiq.core.azure_prices import FLAT_GROUPS, TIERED_GROUPS, AzurePrices, parse_azure_prices
from migrateiq.core.price_snapshot import seal
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, AZURE_RETAIL_SOURCE
from migrateiq.core.sizing import Confidence
from migrateiq.services import pricing_source, results
from migrateiq.services.azure_estate import azure_document
from test_azure_inventory import accept, scale_set, valid
from test_azure_move import (
    EMPTY,
    GIB,
    MUMBAI,
    PRICES,
    SIZES,
    account,
    blobs,
    check,
    costs,
    db,
    flexible,
    managed,
    member,
    only,
    paid,
    pool,
    subscription,
    vm,
    volume,
)

REGION = "centralindia"
HOURS = Decimal(730)
LISTED: dict[str, dict[str, Any]] = {
    "vm_linux": {"standard_d4s_v5": "0.2"},
    "vm_windows": {"standard_d4s_v5": "0.4"},
    "disk": {"p10 lrs": "20", "p30 lrs": "140", "e10 lrs": "10", "s4 lrs": "1.5", "p10 zrs": "30"},
    "postgresql": {"ddsv5": "0.125", "b2ms": "0.196"},
    "mysql": {"ddsv5": "0.12", "e4ds_v5": "0.5"},
    "sql": {"database gp": "0.17", "database bc": "0.34", "instance gp": "0.17"},
    "sql_licence": {"database gp": "0.1", "database bc": "0.375", "instance gp": "0.1"},
    "sql_dtu": {"standard 50": "2.4", "basic 5": "0.18"},
    "storage": {"postgresql": "0.1", "mysql": "0.1", "database gp": "0.13", "instance gp": "0.13"},
    "blob": {
        "hot lrs": [[0, "0.02"], [51200, "0.01"], [512000, "0.005"]],
        "cool ra-grs": [[0, "0.03"]],
    },
    "lake": {"hot lrs": [[0, "0.025"]]},
}


def price_file(**changes: Any) -> dict[str, Any]:
    body = {
        "schema_version": 1,
        "source": AZURE_RETAIL_SOURCE,
        "generated_at": f"{datetime.now(UTC) - timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}",
        "price_list_version": "test",
        "coverage_gaps": [],
        "region": REGION,
        "currency": "USD",
        "prices": {name: {} for name in (*FLAT_GROUPS, *TIERED_GROUPS)} | copy.deepcopy(LISTED),
    }
    return seal(body | changes)


LIST_PRICES = parse_azure_prices(price_file())


def no_cost(status: str = "denied") -> dict[str, Any]:
    empty = {"lines": [], "charges": [], "resources": []}
    unread = ("cost",) if status in ("denied", "error") else ()
    return subscription("s1", {"status": status, "month": None, "currency": None} | empty, unread)


def inventory(status: str = "denied", **lists: Any) -> Any:
    file = valid() | EMPTY | lists | {"collected_at": "2026-12-22T10:00:00Z"}
    return accept(file | {"subscriptions": [no_cost(status)]})


def estimate(**lists: Any) -> AzureMovePlan:
    plan = plan_azure_move(inventory(**lists), PRICES, SIZES, MUMBAI, {REGION: LIST_PRICES})
    check(plan)
    assert plan.estimated and plan.not_analysed == ()
    return plan


def cents(amount: str | Decimal) -> Decimal:
    return Decimal(amount).quantize(Decimal("0.01"))


@pytest.mark.parametrize(
    ("changes", "hourly"),
    [
        ({}, "0.2"),
        ({"os": "windows"}, "0.4"),
        ({"os": "windows", "licence": "Windows_Server"}, "0.2"),
        ({"state": "stopped"}, "0.2"),
        ({"spot": True}, None),
        ({"size": "Standard_D4s_v9"}, None),
        ({"region": "eastus"}, None),
    ],
)
def test_a_server(changes: dict[str, Any], hourly: str | None) -> None:
    item = only(estimate(servers=[vm() | changes]))
    if hourly is None:
        assert (item.today, item.currency) == (None, None)
        assert item.reasons == (Reason.NO_AZURE_PRICE,)
    else:
        assert item.today == item.today_usd == cents(Decimal(hourly) * HOURS)
        assert (item.currency, item.reasons) == ("USD", ())


def test_a_scale_set_costs_all_its_servers_and_shares_no_id_with_a_server() -> None:
    """A server and a scale set can have the same name in one resource group."""
    same = scale_set(id=vm()["id"], size="Standard_D4s_v5", count=20, spot=False)
    items = {one.kind: one for one in estimate(servers=[vm()], scale_sets=[same]).items}
    assert items[Kind.SERVER].today == cents(Decimal("0.2") * HOURS)
    assert items[Kind.SCALE_SET].today == cents(20 * Decimal("0.2") * HOURS)
    assert Reason.COUNT_CAN_DIFFER not in items[Kind.SCALE_SET].reasons


def test_a_region_without_a_file_leaves_only_its_own_items_without_a_price() -> None:
    plan = estimate(servers=[vm("here"), vm("there", region="eastus")])
    assert [(one.region, one.today is None) for one in plan.items] == [
        (REGION, False),
        ("eastus", True),
    ]
    assert plan.comparison.no_saving is NoSaving.TOO_FEW_PRICES


def test_a_deallocated_server_needs_no_price() -> None:
    item = only(estimate(servers=[vm(state="deallocated")]))
    assert (item.today, item.reasons) == (None, (Reason.DEALLOCATED,))


def test_what_only_a_bill_can_have_is_no_reason() -> None:
    """A new server has a list price for a full month, on both sides."""
    item = only(estimate(servers=[vm(created_at="2026-12-20T00:00:00Z")]))
    assert item.reasons == ()


@pytest.mark.parametrize(
    ("changes", "monthly"),
    [
        ({"type": "Premium_LRS", "size_gib": 65, "tier": None}, "20"),
        ({"type": "Premium_LRS", "size_gib": 128, "tier": "P10"}, "20"),
        ({"type": "Premium_LRS", "size_gib": 100, "tier": "P30"}, "140"),
        ({"type": "Premium_LRS", "size_gib": 129, "tier": None}, None),
        ({"type": "StandardSSD_LRS", "size_gib": 100, "tier": None}, "10"),
        ({"type": "Standard_LRS", "size_gib": 4, "tier": None}, "1.5"),
        ({"type": "PremiumV2_LRS", "size_gib": 100, "tier": None}, None),
        ({"type": "UltraSSD_LRS", "size_gib": 100, "tier": None}, None),
    ],
)
def test_a_disk_costs_the_next_size_that_is_offered(changes: Any, monthly: str | None) -> None:
    item = only(estimate(disks=[volume(**changes)]))
    assert item.today == (None if monthly is None else cents(monthly))
    assert (Reason.NO_AZURE_PRICE in item.reasons) == (monthly is None)


@pytest.mark.parametrize(
    ("changes", "monthly"),
    [
        ({}, "2.00"),
        ({"blobs": blobs(Hot=60_000)}, "1112.00"),
        ({"blobs": blobs(Hot=100, Cool=100)}, None),
        ({"data_lake": True}, "2.50"),
        ({"blobs": blobs(Untiered=100)}, None),
        ({"kind": "BlockBlobStorage", "sku": "Premium_LRS"}, None),
        ({"sku": "Standard_RAGRS", "blobs": blobs(Cool=100)}, "3.00"),
    ],
)
def test_a_storage_account(changes: dict[str, Any], monthly: str | None) -> None:
    item = only(estimate(storage_accounts=[account(**LOCAL | changes)]))
    assert item.today == (None if monthly is None else Decimal(monthly))
    assert Note.TODAY_HAS_REQUESTS not in item.notes


def test_an_account_without_blobs_has_only_that_reason() -> None:
    item = only(estimate(storage_accounts=[account(blobs=[])]))
    assert item.reasons == (Reason.NO_BLOBS,)


LOCAL = {"region": REGION, "sku": "Standard_LRS", "data_lake": False}


PG = {"storage_gib": 100, "high_availability": False}
SQL = {
    "sku": "GP_Gen5",
    "tier": "GeneralPurpose",
    "capacity": 4,
    "capacity_unit": "vcores",
    "licence": "LicenseIncluded",
    "storage_gib": 100,
    "high_availability": False,
    "replicas": 0,
    "serverless": False,
}
DTU = {"sku": "Standard", "tier": "Standard", "capacity": 50, "capacity_unit": "dtus"}


@pytest.mark.parametrize(
    ("row", "monthly"),
    [
        (flexible(**PG), 2 * Decimal("0.125") * HOURS + 10),
        (flexible(**PG | {"high_availability": True}), 2 * (Decimal("0.25") * HOURS + 10)),
        (flexible(**PG, kind="mysql"), 2 * Decimal("0.12") * HOURS + 10),
        (flexible(**PG, sku="Standard_B2ms", tier="Burstable"), Decimal("0.196") * HOURS + 10),
        (flexible(**PG, kind="mysql", sku="Standard_E4ds_v5"), Decimal("0.5") * HOURS + 10),
        (flexible(**PG, sku="Standard_E2ds_v5"), None),
        (flexible(**PG, sku="Standard_E4-2ds_v5"), None),
        (db(**SQL), 4 * Decimal("0.27") * HOURS + 13),
        (db(**SQL | {"licence": "BasePrice"}), 4 * Decimal("0.17") * HOURS + 13),
        (db(**SQL | {"licence": None}), None),
        (db(**SQL | {"high_availability": True}), None),  # zones have a price of their own
        (db(**SQL | {"serverless": True, "sku": "GP_S_Gen5"}), None),
        (db(**SQL | {"sku": "HS_Gen5", "tier": "Hyperscale"}), None),
        (db(**SQL | {"sku": "BC_Gen5", "tier": "BusinessCritical"}), None),  # no storage price
        (db(**SQL | DTU), Decimal("2.4") * HOURS / 24),
        (db(**SQL | DTU | {"capacity": 75}), None),
        (flexible(**PG, nodes=2), None),
        (flexible(**PG, state="stopped"), None),
        (managed(**SQL | {"storage_gib": 16}), 4 * Decimal("0.27") * HOURS),  # not below zero
        (managed(**SQL), 4 * Decimal("0.27") * HOURS + 68 * Decimal("0.13")),
    ],
)
def test_a_database(row: dict[str, Any], monthly: Decimal | None) -> None:
    item = only(estimate(databases=[row]))
    assert item.today == (None if monthly is None else cents(monthly))
    assert Note.TODAY_HAS_BACKUPS not in item.notes


def test_a_database_in_a_pool_costs_what_the_pool_costs() -> None:
    rows = [pool(**SQL), member("a"), member("b"), db("own", **SQL)]
    item = only(estimate(databases=rows))
    assert item.today == cents(2 * (4 * Decimal("0.27") * HOURS + 13))
    # One database without a price leaves the server without one.
    item = only(estimate(databases=[*rows, db("odd", **SQL | {"licence": None})]))
    assert (item.today, item.reasons) == (None, (Reason.NO_AZURE_PRICE,))


def test_a_server_whose_pool_is_missing_is_not_priced_in_part() -> None:
    item = only(estimate(databases=[member("a"), db("own", **SQL)]))
    assert item.today is None and Reason.NO_AZURE_PRICE in item.reasons


def test_one_large_server_without_a_price_leaves_no_saving() -> None:
    small = [account(f"files{n}", hot=1, **LOCAL) for n in range(9)]
    plan = estimate(servers=[vm(size="Standard_D4s_v9", vcpus=4)], storage_accounts=small)
    assert sum(one.today is not None for one in plan.items) == 9
    assert plan.comparison.no_saving is NoSaving.TOO_FEW_PRICES


def test_what_is_free_does_not_count_as_priced() -> None:
    stopped = [vm(f"off{n}", state="deallocated") for n in range(9)]
    plan = estimate(servers=[vm("on"), vm("odd", size="Standard_D4s_v9"), *stopped])
    assert plan.comparison.no_saving is NoSaving.TOO_FEW_PRICES
    # And it is not missing a price.
    assert estimate(servers=[vm("on"), *stopped]).comparison.no_saving is None


def test_the_saving_needs_prices_for_most_items() -> None:
    known = [vm(f"web{n}") for n in range(4)]
    odd = [vm(f"odd{n}", size="Standard_X") for n in range(2)]
    plan = estimate(servers=[*known, odd[0]])
    assert plan.comparison.no_saving is None
    assert plan.comparison.today_usd == cents(4 * Decimal("0.2") * HOURS)
    [total] = plan.totals
    assert (total.currency, total.total, total.not_analysed) == ("USD", total.compared, 0)
    # The share of the cost cannot show it: an item without a price has none.
    plan = estimate(servers=[*known, *odd])
    assert plan.totals[0].compared_share == 1
    assert plan.comparison.no_saving is NoSaving.TOO_FEW_PRICES
    assert plan.comparison.saving_on_demand is None


def test_paid_extras_of_a_bill_change_no_estimate() -> None:
    extras = {"iops": 10_000, "engine_version": "13"}
    disk = volume(type="Premium_LRS", size_gib=1024, tier="P30", region=REGION)
    plan = estimate(databases=[flexible(**PG, **extras)], disks=[disk])
    premium, database = plan.items
    assert not premium.reasons + premium.notes + database.reasons
    assert database.notes == (Note.PERFORMANCE_NOT_INCLUDED,)
    assert premium.confidence is database.confidence is Confidence.NORMAL
    plain = estimate(databases=[flexible(**PG)], disks=[disk])
    assert [(one.today, one.aws_on_demand) for one in plan.items] == [
        (one.today, one.aws_on_demand) for one in plain.items
    ]
    assert premium.today and database.today


def test_an_estimate_is_never_mixed_with_a_bill() -> None:
    paying = subscription("s1", costs([paid("servers", "web", "Virtual Machines", "10")]))
    file = (
        valid() | EMPTY | {"servers": [vm()], "subscriptions": [paying, no_cost() | {"key": "s2"}]}
    )
    with pytest.raises(ValueError, match="cost of its own"):
        plan_azure_move(accept(file), PRICES, SIZES, MUMBAI, {REGION: LIST_PRICES})
    asked: list[str] = []
    document = built(accept(file), asked.append)
    assert asked == []
    assert document["azure"]["move"]["azure_prices_as_of"] is None
    assert "azure_pricing_source" not in document


def test_an_estimate_from_old_prices_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    assert estimate(servers=[vm()]).customer_presentable
    monkeypatch.setattr(type(LIST_PRICES), "presentable", property(lambda _: False))
    assert not estimate(servers=[vm()]).customer_presentable


def test_prices_of_another_azure_region_are_refused() -> None:
    with pytest.raises(ValueError, match="Azure region"):
        plan_azure_move(inventory(servers=[vm()]), PRICES, SIZES, MUMBAI, {"eastus": LIST_PRICES})


# -- The stored result ------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fresh_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The AWS files of the tests have a fixed date."""
    monkeypatch.setattr("migrateiq.core.price_snapshot.assert_fresh", lambda *args: None)


def built(found: Any, load: Any) -> dict[str, Any]:
    logger = SimpleNamespace(error=pytest.fail, warning=pytest.fail)
    return azure_document("a", found, MUMBAI, lambda _: PRICES, lambda _: SIZES, load, logger)


@pytest.mark.parametrize("status", ["denied", "error", "no_data"])
def test_the_stored_result_names_the_date_and_the_source(status: str) -> None:
    document = built(inventory(status, servers=[vm()]), {REGION: LIST_PRICES}.get)
    azure = document["azure"]
    assert (azure["cost"], azure["month"]) == ([], None)
    date = LIST_PRICES.generated_at.date().isoformat()
    assert azure["move"]["azure_prices_as_of"] == date
    assert document["azure_pricing_source"] == AZURE_RETAIL_SOURCE
    assert azure["move"]["items"][0]["today"] == "146.00"
    assert results._azure_estate(document)["move"]["azure_prices_as_of"] == date
    for wrong in (None, AWS_PRICE_LIST_SOURCE, "fixture"):
        with pytest.raises(ServiceUnavailableError):
            results._azure_estate(document | {"azure_pricing_source": wrong})


def test_without_list_prices_it_is_as_before() -> None:
    document = built(inventory(servers=[vm()]), lambda _: None)
    move = document["azure"]["move"]
    assert move["azure_prices_as_of"] is None
    assert move["items"][0]["reasons"] == ["no_cost"]
    assert "azure_pricing_source" not in document


def test_an_older_result_has_no_date() -> None:
    document = built(inventory(servers=[vm()]), lambda _: None)
    del document["azure"]["move"]["azure_prices_as_of"]
    assert results._azure_estate(document)["move"]["azure_prices_as_of"] is None


# -- The packaged files -----------------------------------------------------------------------


@pytest.mark.parametrize("region", ["../service_prices/ap-south-1", "", "nowhere", "Centralindia"])
def test_a_region_is_only_compared_with_the_names_of_the_files(region: str) -> None:
    assert pricing_source.get_azure_prices(region) is None


def test_the_packaged_files() -> None:
    names = sorted(path.stem for path in pricing_source.AZURE_PRICES_DIR.glob("*.json"))
    assert len(names) > 50 and {REGION, "eastus", "westeurope"} <= set(names)
    for name in names:
        prices = pricing_source.get_azure_prices(name)
        assert isinstance(prices, AzurePrices)
        assert prices.price("vm_linux", "standard_d2s_v3")
        assert prices.price("disk", "s10 lrs")


@pytest.mark.parametrize("name", ["eastus", REGION])
def test_a_refused_file_leaves_no_estimate(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, log_capture: Any, name: str
) -> None:
    """One of another region, and one with a price that was changed by hand."""
    document = price_file()
    if name == REGION:
        document["prices"]["disk"]["p10 lrs"] = "0.01"
    (tmp_path / f"{name}.json").write_text(json.dumps(document))
    monkeypatch.setattr(pricing_source, "AZURE_PRICES_DIR", tmp_path)
    monkeypatch.setattr(pricing_source, "_logger", log_capture.logger)
    assert pricing_source.get_azure_prices(name) is None
    # The existing alarm matches this event.
    assert [r["message"] for r in log_capture.records] == ["price_snapshot_refused"]


def test_sizes_are_in_gib() -> None:
    item = only(estimate(storage_accounts=[account(hot=1, **LOCAL)]))
    assert GIB == 1024**3 and item.today == Decimal("0.02")
