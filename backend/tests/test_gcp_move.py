"""Mapping a Google Cloud estate to AWS and comparing the cost (docs/gcp-move.md).

The price files are SYNTHETIC, with round numbers, as in test_azure_move.py. Every inventory goes
through the strict reader. The names of the price items are from Google's public list.
"""

from __future__ import annotations

import random
import time
from collections import defaultdict
from dataclasses import fields
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from migrateiq.core.aws_move import MIN_REAL_TO_LIST
from migrateiq.core.gcp_inventory import GcpInventory, parse_gcp_inventory
from migrateiq.core.gcp_move import (
    GcpMoveItem,
    GcpMovePlan,
    Kind,
    NoSaving,
    Note,
    OtherCost,
    Reason,
    _speed,
    has_usable_bill,
    plan_gcp_move,
)
from migrateiq.core.price_snapshot import load_snapshot, parse_snapshot, seal
from migrateiq.core.pricing import JsonPricingProvider
from migrateiq.core.service_prices import Deployment, load_service_prices
from migrateiq.core.sizing import Confidence
from test_aws_move import COMMITTED, MUMBAI, SINGAPORE, db_row, document, parsed
from test_azure_move import FIXTURE, NOW, SIZES, instance, services, set_clock
from test_gcp_inventory import (
    COMPUTE,
    accept,
    alloydb_cluster,
    alloydb_instance,
    billing_account,
    bucket,
    commitment,
    disk,
    encode,
    large_estate,
    node_group,
    price_item,
    server,
    spanner_instance,
    sql_instance,
    usage,
    valid,
    without_cost,
)

D = Decimal
GIB = 2**30
ZONE, REGION = "asia-south1-a", "asia-south1"
OLD, IN_NOVEMBER = "2025-03-01T08:30:00Z", "2026-11-10T00:00:00Z"

CORE = "N2 Instance Core running in Mumbai"
RAM = "N2 Instance Ram running in Mumbai"
E2_CORE = "E2 Instance Core running in Mumbai"
WINDOWS = "Licensing Fee for Windows Server 2022 Datacenter Edition (CPU cost)"
BALANCED = "Balanced PD Capacity in Mumbai"
FEE_1 = "Commitment v1: N2 Cpu in Mumbai for 1 Year"
FEE_3 = "Commitment v1: N2 Cpu in Mumbai for 3 Year"
FLEXIBLE = "Commitment - dollar based v1: GCE for 1 year"
SQL_CPU = "Cloud SQL for PostgreSQL: Zonal - vCPU in Mumbai"
STANDARD = "Standard Storage Mumbai"

SERVICES = {
    "Cloud SQL": "9662-B51E-5089",
    "AlloyDB": "C49F-B7F2-7416",
    "Cloud Storage": "95FF-2EF5-5EA1",
    "Cloud Spanner": "CC63-0873-48FD",
    "Support": "2062-016F-44A2",
    "Compute Engine": COMPUTE,
}


def prices_document(**changes: Any) -> dict[str, Any]:
    body = services(**changes)
    for name, size, price in (
        ("db.r6g.large", "2 16 arm64 yes", "0.3"),
        ("db.r6g.xlarge", "4 32 arm64 yes", "0.6"),
    ):
        row = body["databases"].setdefault(name, {"size": size})
        row["0021 io_optimized"] = db_row(price)
    body["databases"]["db.m6i.large"]["0015 single"] = db_row("3")
    return body


PRICES = parsed(prices_document())


def sizes_document(generated_at: str = "2026-12-22T00:00:00Z") -> dict[str, Any]:
    """With burstable types."""
    return {
        "schema_version": 1,
        "source": "aws-price-list",
        "region": MUMBAI,
        "currency": "USD",
        "generated_at": generated_at,
        "price_list_version": "TEST-SYNTHETIC-1",
        "storage_gp3_gb_month": "0.08",
        "coverage_gaps": [],
        "instance_types": [
            instance("m7i.large", 2, 8, "x86_64", linux="0.1"),
            # Cheap, and not to be used: of an old generation, and with a lower CPU share.
            instance("m4.large", 2, 8, "x86_64", linux="0.001"),
            instance("m7i-flex.large", 2, 8, "x86_64", linux="0.001"),
            *(
                instance(f"t3.{size}", vcpu, memory, "x86_64", linux=price)
                | {"category": "burstable"}
                for size, vcpu, memory, price in (
                    ("micro", 2, 1, "0.01"),
                    ("small", 2, 2, "0.02"),
                    ("medium", 2, 4, "0.04"),
                    ("large", 2, 8, "0.08"),
                    ("xlarge", 4, 16, "0.16"),
                )
            ),
        ],
    }


WITH_BURSTABLE = parse_snapshot(seal(sizes_document()), now=NOW)


# -- Inventory --------------------------------------------------------------------------------

IDLE = usage(average=1, p95=5, maximum=9)


def vm(name: str = "web", **changes: Any) -> dict[str, Any]:
    """Linux, 4 vCPU and 16 GiB, always on, and busy enough to keep its size: 146.00 on AWS."""
    busy = usage(average=50, p95=80, maximum=90)
    own = {"id": f"p1/{ZONE}/{name}", "name": name, "cpu": busy, "memory": busy}
    return server(**own, os="linux", licences=["debian-cloud/debian-12"]) | changes


def volume(name: str = "data", **changes: Any) -> dict[str, Any]:
    own = {"id": f"p1/{ZONE}/{name}", "name": name, "attached_to": [], "created_at": OLD}
    return disk(**own) | changes


def sql(name: str = "orders", **changes: Any) -> dict[str, Any]:
    own = {"id": f"p1/{REGION}/{name}", "name": name}
    return sql_instance(**own, standby=False) | changes


def store(name: str = "images", standard: int = 100, **changes: Any) -> dict[str, Any]:
    own = {"id": f"p1/{REGION}/{name}", "name": name}
    return bucket(**own, sizes=stored(STANDARD=standard)) | changes


def stored(kind: str = "live", **classes: int) -> list[dict[str, Any]]:
    return [
        {"storage_class": name, "kind": kind, "size_bytes": size * GIB}
        for name, size in classes.items()
    ]


def ident(where: str, name: str) -> str:
    place = ZONE if where in ("servers", "disks", "node_groups") else REGION
    return f"p1/{place}/{name}"


def paid(
    where: str | None,
    name: str | None,
    item: str | None,
    amount: str,
    service: str = "Compute Engine",
    usd: str | None = "same",
    credits: dict[str, str] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    """One line of the bill. `credits` is type to amount. A name with "/" is a whole ID."""
    return {
        "project": "p1",
        "list": where,
        "id": name if name is None or "/" in name else ident(where or "", name),
        "price_item": item and (item, service),
        "region": REGION,
        "kind": "usage",
        "amount": amount,
        "usd": amount if usd == "same" else usd,
        "credits": [
            {"type": kind, "amount": value, "usd": None if usd is None else value}
            for kind, value in (credits or {}).items()
        ],
    } | changes


def fee(amount: str, item: str = FEE_3, project: str | None = "p1", **changes: Any) -> Any:
    return paid(None, None, item, amount, kind="commitment_fee", project=project, **changes)


def covered(name: str, amount: str = "100", item: str = CORE, **changes: Any) -> Any:
    """A server that a commitment covers completely: it looks free."""
    credits = {"COMMITTED_USAGE_DISCOUNT": f"-{amount}"}
    return paid("servers", name, item, amount, credits=credits, **changes)


EMPTY: dict[str, list[Any]] = {str(kind): [] for kind in Kind} | {
    "alloydb_instances": [],
    "commitments": [],
}


def account(*rows: dict[str, Any], currency: str = "USD", **changes: Any) -> dict[str, Any]:
    rows = rows or (paid(None, None, "Support", "1", "Support"),)
    return billing_account(currency=currency, lines=list(rows), counted=[], **changes)


def inventory_file(accounts: list[dict[str, Any]], **lists: Any) -> dict[str, Any]:
    """Gives every price item of the bill its ID."""
    known: dict[tuple[str, str], str] = {}
    billed = []
    for one in accounts:
        rows = []
        for row in one["lines"]:
            item = row["price_item"]
            if item is not None:
                item = known.setdefault(tuple(item), f"0AAA-0000-{len(known):04}")
            rows.append(row | {"price_item": item})
        billed.append(one | {"lines": rows})
    own = {
        "projects": [
            {"key": f"p{n}", "name": f"P{n}", "billing_account": "b1", "unread": []}
            for n in (1, 2, 3)
        ],
        "billing_accounts": billed,
        "price_items": [
            price_item(id=key, name=name, service=service, service_id=SERVICES[service])
            for (name, service), key in known.items()
        ],
    }
    return valid() | EMPTY | own | lists


def move(
    *rows: dict[str, Any],
    currency: str = "USD",
    accounts: list[dict[str, Any]] | None = None,
    prices: Any = PRICES,
    sizes: Any = SIZES,
    **lists: Any,
) -> GcpMovePlan:
    file = accept(inventory_file(accounts or [account(*rows, currency=currency)], **lists))
    plan = plan_gcp_move(file, prices, sizes, MUMBAI)
    check(plan)
    return plan


def only(plan: GcpMovePlan) -> GcpMoveItem:
    (item,) = plan.items
    return item


def by_name(plan: GcpMovePlan) -> dict[str, GcpMoveItem]:
    return {item.id.rsplit("/", 1)[1]: item for item in plan.items if item.kind is not Kind.DISK}


def rest(plan: GcpMovePlan) -> dict[str, Decimal]:
    return {str(one.category): one.amount for one in (*plan.not_analysed, *plan.other_costs)}


def with_disk(*names: str) -> list[dict[str, Any]]:
    """The root disk, without which a server is unsure."""
    return [volume("root", attached_to=[ident("servers", name) for name in names])]


def one_server(sizes: Any = SIZES, **changes: Any) -> GcpMoveItem:
    row = paid("servers", "web", CORE, "500")
    return move(row, servers=[vm(**changes)], disks=with_disk("web"), sizes=sizes).items[0]


def one_disk(**changes: Any) -> GcpMoveItem:
    return only(move(paid("disks", "data", BALANCED, "10"), disks=[volume(**changes)]))


def one_sql(**changes: Any) -> GcpMoveItem:
    row = paid("sql_instances", "orders", SQL_CPU, "500", "Cloud SQL")
    return only(move(row, sql_instances=[sql(**changes)]))


def one_bucket(**changes: Any) -> GcpMoveItem:
    row = paid("buckets", "images", STANDARD, "2", "Cloud Storage")
    return only(move(row, buckets=[store(**changes)]))


ABOUT_COST = {
    Reason.NEW,
    Reason.NO_COST,
    Reason.BILL_INCOMPLETE,
    Reason.TWO_BILLS,
    Reason.COMMITMENT_FEE_MISSING,
    Reason.DISCOUNT_NOT_FINAL,
}


def check(plan: GcpMovePlan) -> None:
    """What must hold for every plan."""
    for item in plan.items:
        no_price = item.aws_on_demand is None
        assert not no_price or set(item.reasons) - ABOUT_COST, item
        assert no_price or item.aws_on_demand >= 0
        assert no_price == (item.target is None) or item.kind is Kind.BUCKET, item
        assert item.reasons or item.today is not None and item.today > 0
        assert (item.currency is None) == (item.today is None)
    others: dict[str, Decimal] = defaultdict(Decimal)
    for one in (*plan.not_analysed, *plan.other_costs):
        others[one.currency] += one.amount
    rows = len(plan.not_analysed) + len(plan.other_costs)
    for total in plan.totals:
        # Compared cost and rest are the whole bill, and every part of the rest is visible.
        assert total.total == total.compared + total.not_compared + total.not_analysed, total
        assert abs(others[total.currency] - total.not_analysed) <= D("0.005") * (rows + 2)
        assert total.compared_share is None or 0 <= total.compared_share <= 1
    found = plan.comparison
    assert (found.no_saving is None) == (found.saving_on_demand is not None)
    assert found.items == sum(not item.reasons for item in plan.items)
    if found.today_usd is not None:
        assert found.aws_on_demand is not None
        assert found.aws_on_demand >= found.today_usd * MIN_REAL_TO_LIST - D("0.01")


# -- Commitments ------------------------------------------------------------------------------


def test_the_fee_of_a_commitment_is_spread_in_proportion_to_the_credits() -> None:
    # At 55 percent off, 400 of use cost 180: nothing is unused.
    plan = move(
        covered("a", "100"),
        covered("b", "300"),
        paid("servers", "c", CORE, "50"),
        fee("180"),
        servers=[vm("a"), vm("b"), vm("c")],
        disks=with_disk("a", "b", "c"),
    )
    found = by_name(plan)
    assert [found[name].today for name in "abc"] == [D("45.00"), D("135.00"), D("50.00")]
    for name in "ab":
        assert Note.COMMITMENT_FEE in found[name].notes
        assert found[name].confidence is Confidence.LOW and not found[name].reasons
    assert found["c"].confidence is Confidence.NORMAL and not found["c"].notes
    assert rest(plan) == {}
    assert plan.comparison.low_confidence_usd == D("180.00")


@pytest.mark.parametrize(
    ("item", "amount", "today", "unused"),
    [
        (FEE_3, "90", "90.00", None),  # 200 of use at 55 percent off
        (FEE_3, "180", "90.00", "90.00"),  # half of it was used
        (FEE_1, "126", "126.00", None),  # 37 percent off
        (FEE_1, "252", "126.00", "126.00"),
        # Without a term: the largest discount, which is the careful side.
        ("Commitment v1: N2 Cpu in Mumbai", "126", "90.00", "36.00"),
        # For another kind of server.
        ("Commitment v1: M3 Memory-optimized Ram in Mumbai for 3 Years", "90", None, "90.00"),
        ("Commitment v1: A2 Cpu in Mumbai for 3 Years", "90", None, "90.00"),
    ],
)
def test_the_unused_part_of_a_fee_is_a_line_of_its_own(
    item: str, amount: str, today: str | None, unused: str | None
) -> None:
    plan = move(covered("web", "150"), covered("web", "50", RAM), fee(amount, item), servers=[vm()])
    web = only(plan)
    assert web.today == D(today or "0.00")
    assert rest(plan) == ({OtherCost.COMMITMENT_UNUSED: D(unused)} if unused else {})
    assert (Reason.COMMITMENT_FEE_MISSING in web.reasons) == (today is None)


@pytest.mark.parametrize(
    ("use", "commitment_for", "one_year", "three_years"),
    [
        ("N2 Instance Core", "N2 Cpu", "63", "45"),
        ("Compute optimized Core", "Compute optimized Cpu", "63", "40"),
        ("C2D AMD Instance Core", "C2D AMD Cpu", "63", "45"),
        ("M3 Memory-optimized Instance Core", "M3 Memory-optimized Cpu", "59", "30"),
        ("M4Ultramem224 Instance Core", "M4Ultramem224 Cpu", "59", "30"),
        ("Z4M Instance Core", "Z4M Cpu", "68", "44"),
        ("A2 Instance Core", "A2 Cpu", "35", "35"),
        ("G4 Instance Ram", "G4 Ram", "35", "35"),
    ],
)
def test_the_largest_discount_of_each_kind(
    use: str, commitment_for: str, one_year: str, three_years: str
) -> None:
    """What 100 of use can cost at the least, by the price pages of Google."""
    for term, cost in ((1, one_year), (3, three_years)):
        name = f"Commitment v1: {commitment_for} in Mumbai for {term} Year"
        plan = move(covered("web", item=f"{use} in Mumbai"), fee("80", name), servers=[vm()])
        assert only(plan).today == D(cost)
        assert rest(plan) == {OtherCost.COMMITMENT_UNUSED: 80 - D(cost)}


@pytest.mark.parametrize(
    ("use", "commitment_for", "cost"),
    [
        ("Licensing Fee for RedHat Enterprise Linux 9", "RHEL for VM with 1 to 8 VCPU", "21"),
        ("Nvidia Tesla T4 GPU running in Mumbai", "Nvidia Tesla T4 GPU in Mumbai", "35"),
        ("SSD backed Local Storage in Mumbai", "Local SSD in Mumbai", "45"),
    ],
)
def test_the_largest_discount_of_what_is_not_a_server(
    use: str, commitment_for: str, cost: str
) -> None:
    for term in (1, 3):
        name = f"Commitment v1: {commitment_for} for {term} Year"
        plan = move(covered("web", item=use), fee("80", name), servers=[vm()])
        assert rest(plan) == {
            "Compute Engine": D(cost),
            OtherCost.COMMITMENT_UNUSED: 80 - D(cost),
        }


def test_extended_memory_uses_less_of_a_fee() -> None:
    # The same commitment price as for other memory, on a list price more than twice as high.
    extended = "N2 Custom Extended Instance Ram running in Mumbai"
    plan = move(covered("web", item=extended), fee("80"), servers=[vm(custom=True)])
    assert only(plan).today == D("19.80") and not only(plan).reasons


@pytest.mark.parametrize(
    "item", ["F61D-4D51-AAFC", "5515-81A8-03A2", "6723-40D7-8BDC", "B22F-51BE-D599"]
)
def test_the_fees_that_google_lists_as_spend_based(item: str) -> None:
    document = inventory_file(
        [account(covered("web"), fee("45", "Commitment for 3 Years"))], servers=[vm()]
    )
    price_items = document["price_items"]
    old = price_items[1]["id"]
    price_items[1]["id"] = item
    for row in document["billing_accounts"][0]["lines"]:
        row["price_item"] = item if row["price_item"] == old else row["price_item"]
    plan = plan_gcp_move(accept(document), PRICES, SIZES, MUMBAI)
    assert rest(plan) == {OtherCost.COMMITMENT_NOT_ASSIGNED: D("45.00")}
    assert plan.spend_based_commitments
    assert Reason.COMMITMENT_FEE_MISSING in only(plan).reasons


def test_with_two_terms_the_cheaper_one_counts_as_used_first() -> None:
    # Otherwise an unused part could make Google look more expensive than it is.
    plan = move(covered("web", "100"), fee("45"), fee("63", FEE_1), servers=[vm()])
    assert only(plan).today == D("45.00")
    assert rest(plan) == {OtherCost.COMMITMENT_UNUSED: D("63.00")}


def test_the_share_of_a_deleted_server_stays_in_the_rest() -> None:
    gone = paid(None, None, CORE, "100", credits={"COMMITTED_USAGE_DISCOUNT": "-100"})
    plan = move(covered("web", "100"), gone, fee("90"), servers=[vm()])
    assert only(plan).today == D("45.00")
    assert rest(plan) == {"Compute Engine": D("45.00")}


def test_a_shared_commitment_has_its_fee_in_each_project() -> None:
    other = f"p2/{ZONE}/b"
    plan = move(
        covered("a", "100"),
        covered(other, "200", project="p2"),
        fee("45"),
        fee("90", project="p2"),
        servers=[vm("a"), vm("b", id=other)],
    )
    found = by_name(plan)
    assert (found["a"].today, found["b"].today) == (D("45.00"), D("90.00"))


def test_a_fee_without_a_project_is_never_put_on_a_server() -> None:
    # Google: this is what nobody used.
    plan = move(covered("web", "100"), fee("45"), fee("30", project=None), servers=[vm()])
    assert only(plan).today == D("45.00") and not only(plan).reasons
    assert rest(plan) == {OtherCost.COMMITMENT_NOT_ASSIGNED: D("30.00")}
    # It is a cost that is not compared: 45 of 75, and too few for a saving.
    assert plan.totals[0].compared_share == D("0.6")
    assert plan.comparison.no_saving is NoSaving.SHARE_TOO_SMALL
    few = move(covered("web", "100"), fee("45"), fee("5", project=None), servers=[vm()])
    assert few.totals[0].compared_share == D("0.9") and few.comparison.no_saving is None


@pytest.mark.parametrize("project", [None, "p2"])
def test_a_credit_without_its_fee_is_not_compared(project: str | None) -> None:
    plan = move(
        covered("web", "100"),
        paid("servers", "web", RAM, "60"),
        fee("45", project=project),
        servers=[vm()],
    )
    assert only(plan).today == D("60.00")  # and not the price without the commitment
    assert only(plan).reasons == (Reason.COMMITMENT_FEE_MISSING,)
    assert plan.comparison.no_saving is NoSaving.NOTHING_COMPARED


def test_a_part_of_the_fee_is_not_enough() -> None:
    few = move(covered("web", "100"), fee("35"), servers=[vm()])
    assert only(few).reasons == (Reason.COMMITMENT_FEE_MISSING,)
    enough = move(covered("web", "100"), fee("36"), servers=[vm()])
    assert only(enough).reasons == () and only(enough).today == D("36.00")


@pytest.mark.parametrize(
    "item",
    [
        FLEXIBLE,
        "Commitment v1: RHEL for VM with 1 to 8 VCPU for 1 Year",
        "Commitment v1: Local SSD in Mumbai for 1 Year",
        "Commitment v1: Nvidia Tesla T4 GPU running in Mumbai for 1 Year",
        "Commitment v1: TpuV5p running in Mumbai for 1 Year",
    ],
)
def test_the_fee_of_something_else_is_not_put_on_a_server(item: str) -> None:
    plan = move(paid("servers", "web", CORE, "100"), fee("70", item), servers=[vm()])
    assert only(plan).today == D("100.00") and not only(plan).reasons
    assert sum(rest(plan).values()) == D("70.00")
    free = move(covered("web", "100"), fee("70", item), servers=[vm()])
    assert only(free).today == D("0.00")
    assert Reason.COMMITMENT_FEE_MISSING in only(free).reasons


def test_a_fee_with_a_new_name_is_taken_with_the_largest_discount() -> None:
    # The rule of the format: resource-based, unless something says otherwise.
    plan = move(covered("web", "100"), fee("70", "Commitment of a new kind"), servers=[vm()])
    assert only(plan).today == D("45.00")
    assert rest(plan) == {OtherCost.COMMITMENT_UNUSED: D("25.00")}


def test_only_compute_engine_has_commitments_for_resources() -> None:
    plan = move(covered("web", "100"), fee("45", service="Cloud SQL"), servers=[vm()])
    assert rest(plan) == {OtherCost.COMMITMENT_NOT_ASSIGNED: D("45.00")}


def test_the_new_form_of_a_commitment_for_an_amount_of_money() -> None:
    # The server has the lower price, and a credit is on the fee. What is left was not used.
    plan = move(
        paid("servers", "web", CORE, "72"),
        fee("90", FLEXIBLE, project=None, credits={"FEE_UTILIZATION_OFFSET": "-72"}),
        fee("50", credits={"FEE_UTILIZATION_OFFSET": "-20"}),  # whatever its name says
        servers=[vm()],
    )
    assert only(plan).today == D("72.00") and not only(plan).reasons
    assert rest(plan) == {OtherCost.COMMITMENT_NOT_ASSIGNED: D("48.00")}
    assert plan.spend_based_commitments


def test_the_older_form_of_a_commitment_for_an_amount_of_money_is_not_compared() -> None:
    credits = {"COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE": "-60"}
    row = paid("servers", "web", CORE, "100", credits=credits)
    plan = move(row, fee("43.2", FLEXIBLE), servers=[vm()])
    assert only(plan).today == D("40.00")
    assert only(plan).reasons == (Reason.COMMITMENT_FEE_MISSING,)
    assert plan.spend_based_commitments


def test_a_fee_can_name_its_commitment() -> None:
    row = fee("45") | {"list": "commitments", "id": f"p1/{REGION}/one-year"}
    plan = move(covered("web", "100"), row, servers=[vm()], commitments=[commitment()])
    assert only(plan).today == D("45.00") and rest(plan) == {}


def test_running_commitments_are_listed_with_their_end() -> None:
    rows = [
        commitment(id=f"p1/{REGION}/late", ends_at="2029-01-01T08:00:00Z"),
        commitment(id=f"p1/{REGION}/open", ends_at=None),
        commitment(),
    ]
    plan = move(commitments=rows)
    assert [one.id.rsplit("/", 1)[1] for one in plan.commitments] == ["one-year", "late", "open"]
    assert not plan.spend_based_commitments and not plan.items


# -- Discounts, one-time credits and what is not a cost of the month --------------------------


def test_automatic_discounts_are_taken_off_and_one_time_credits_are_not() -> None:
    credits = {"SUSTAINED_USAGE_DISCOUNT": "-20", "DISCOUNT": "-5", "PROMOTION": "-300"}
    plan = move(paid("servers", "web", CORE, "300", credits=credits), servers=[vm()])
    assert only(plan).today == D("275.00")
    assert rest(plan) == {OtherCost.ONE_TIME_CREDITS: D("-300.00")}
    assert plan.totals[0].total == D("-25.00")  # what the invoice says


@pytest.mark.parametrize("kind", ["tax", "earlier_month", "adjustment", "rounding", "other"])
def test_what_is_not_a_cost_of_the_month_is_beside_it(kind: str) -> None:
    named = kind in ("earlier_month", "adjustment")
    row = paid(*(("servers", "web") if named else (None, None)), CORE, "90", kind=kind)
    plan = move(paid("servers", "web", CORE, "200"), row, servers=[vm()])
    assert only(plan).today == D("200.00")
    assert rest(plan) == {kind: D("90.00")}


def test_a_discount_on_a_line_of_its_own_is_taken_off_the_servers_that_can_have_it() -> None:
    # One page of Google says that the sustained use discount is one line for the whole account.
    credits = {"SUSTAINED_USAGE_DISCOUNT": "-60"}
    plan = move(
        paid("servers", "a", CORE, "100"),
        paid("servers", "b", CORE, "200"),
        paid("servers", "e2", E2_CORE, "70"),
        paid(None, None, None, "0", project=None, credits=credits),
        servers=[vm("a"), vm("b"), vm("e2", machine_type="e2-standard-4")],
    )
    found = by_name(plan)
    assert [found[name].today for name in ("a", "b", "e2")] == [
        D("80.00"),
        D("160.00"),
        D("70.00"),
    ]
    assert Note.DISCOUNT_SPREAD in found["a"].notes
    assert Note.DISCOUNT_SPREAD not in found["e2"].notes
    assert found["a"].confidence is Confidence.LOW
    assert rest(plan) == {}


def test_a_contract_discount_on_a_line_of_its_own_is_taken_off_everything() -> None:
    plan = move(
        paid("servers", "web", CORE, "150"),
        paid(None, None, "Support", "50", "Support"),
        paid(None, None, None, "0", project=None, credits={"DISCOUNT": "-20"}),
        servers=[vm()],
    )
    assert only(plan).today == D("135.00")
    assert sum(rest(plan).values()) == D("45.00")


def test_a_discount_larger_than_its_servers_stays_in_the_rest() -> None:
    credits = {"SUSTAINED_USAGE_DISCOUNT": "-60"}
    plan = move(
        paid("servers", "web", CORE, "50"),
        paid(None, None, None, "0", credits=credits),
        servers=[vm()],
    )
    assert only(plan).today == D("0.00")
    assert sum(rest(plan).values()) == D("-10.00")


def test_the_dollars_of_a_discount_are_capped_with_it() -> None:
    credit = {"type": "SUSTAINED_USAGE_DISCOUNT", "amount": "-8500", "usd": "-100"}
    loose = paid(None, None, None, "0") | {"credits": [credit]}
    row = paid("servers", "web", CORE, "4250", usd="60")
    plan = move(row, loose, currency="INR", servers=[vm()])
    # Half of it could be taken off.
    assert (only(plan).today, only(plan).today_usd) == (D("0.00"), D("10.00"))


def test_a_credit_larger_than_its_cost_is_not_a_discount_for_others() -> None:
    credits = {"COMMITTED_USAGE_DISCOUNT": "-100.000000001"}
    gone = paid(None, None, CORE, "100", credits=credits)
    plan = move(paid("servers", "web", CORE, "150"), gone, servers=[vm()])
    assert only(plan).today == D("150.00") and not only(plan).reasons


def test_the_sustained_use_discount_comes_at_the_end_of_the_month() -> None:
    lists = {"servers": [vm(), vm("e2", machine_type="e2-standard-4")]}
    rows = paid("servers", "web", CORE, "200"), paid("servers", "e2", E2_CORE, "200")
    early = {"collected_at": "2026-12-05T10:00:00Z"}
    found = by_name(move(*rows, **lists, **early))
    assert found["web"].reasons == (Reason.DISCOUNT_NOT_FINAL,) and not found["e2"].reasons
    assert not by_name(move(*rows, **lists, collected_at="2026-12-06T10:00:00Z"))["web"].reasons
    with_it = rows[0] | paid(
        "servers", "web", CORE, "200", credits={"SUSTAINED_USAGE_DISCOUNT": "-1"}
    )
    assert not by_name(move(with_it, rows[1], **lists, **early))["web"].reasons


def test_a_commitment_credit_on_a_line_of_its_own_leaves_no_comparison() -> None:
    loose = paid(None, None, None, "0", credits={"COMMITTED_USAGE_DISCOUNT": "-100"})
    plan = move(paid("servers", "web", CORE, "150"), loose, fee("45"), servers=[vm()])
    assert Reason.COMMITMENT_FEE_MISSING in only(plan).reasons


# -- Which price items count ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "counts"),
    [
        ("Custom Instance Ram running in Mumbai", True),
        ("Compute optimized Core running in Mumbai", True),
        ("Spot Preemptible N2 Instance Core running in Mumbai", True),
        ("Micro Instance with burstable CPU running in Mumbai", True),
        ("Small Instance with 1 VCPU running in Mumbai", True),
        ("Committed Use Discount Premium for N2 Custom Instance Core running in Mumbai", True),
        ("Network Internet Data Transfer Out from Mumbai to Mumbai", False),
        ("SSD backed Local Storage in Mumbai", False),
        ("C4A Instance Local SSD running in Mumbai", False),
        ("Nvidia Tesla T4 GPU running in Mumbai", False),
        (BALANCED, False),
        ("Something new", False),
        (None, False),
    ],
)
def test_only_vcpu_and_memory_are_the_cost_of_a_server(item: str | None, counts: bool) -> None:
    rows = paid("servers", "web", E2_CORE, "100"), paid("servers", "web", item, "30")
    plan = move(*rows, servers=[vm()])
    assert only(plan).today == D("130.00" if counts else "100.00")
    assert sum(rest(plan).values()) == (0 if counts else 30)


def test_only_the_licence_that_is_in_the_aws_price_counts() -> None:
    rows = [
        paid("servers", "web", CORE, "300"),
        paid("servers", "web", WINDOWS, "134"),
        paid("servers", "web", "Licensing Fee for SQL Server 2022 Standard on VM with 4 VCPU", "9"),
        paid("servers", "web", "Licensing Fee for RedHat Enterprise Linux 9", "7"),
    ]
    windows = vm(os="windows", licences=["windows-cloud/windows-server-2022-dc"])
    assert only(move(*rows, servers=[windows])).today == D("434.00")
    assert only(move(*rows, servers=[vm()])).today == D("300.00")


PG = "Cloud SQL for PostgreSQL:"


@pytest.mark.parametrize(
    ("where", "item", "service", "counts"),
    [
        ("disks", "Hyperdisk Balanced IOPS in Mumbai", "Compute Engine", True),
        ("disks", "Hyperdisk Throughput Throughput in Mumbai", "Compute Engine", True),
        ("disks", "Extreme PD Capacity in Mumbai", "Compute Engine", True),
        ("disks", "Storage PD Snapshot in Mumbai", "Compute Engine", False),
        ("disks", "Hyperdisk Balanced Asynchronous Replication", "Compute Engine", False),
        ("sql_instances", f"{PG} Zonal - RAM in Mumbai", "Cloud SQL", True),
        ("sql_instances", f"{PG} Regional - Standard storage in Mumbai", "Cloud SQL", True),
        # Provisioned speed is not in the AWS price.
        (
            "sql_instances",
            f"{PG} Zonal - Enterprise Storage Hyperdisk Balanced IOPS in Mumbai",
            "Cloud SQL",
            False,
        ),
        (
            "sql_instances",
            f"{PG} Zonal - Enterprise Plus Standard Storage HyperDisk Throughput in Mumbai",
            "Cloud SQL",
            False,
        ),
        (
            "sql_instances",
            f"{PG} Zonal - Enterprise Plus Standard Storage HyperDisk Capacity in Mumbai",
            "Cloud SQL",
            True,
        ),
        ("sql_instances", "Cloud SQL: Backups in Mumbai", "Cloud SQL", False),
        (
            "sql_instances",
            f"{PG} Regional - Enterprise Plus Data Cache Storage in Mumbai",
            "Cloud SQL",
            False,
        ),
        (
            "sql_instances",
            f"{PG} Zonal - Enterprise Plus Extended support vCPU v12 in Mumbai",
            "Cloud SQL",
            False,
        ),
        ("buckets", "Nearline Storage Mumbai", "Cloud Storage", True),
        ("buckets", "Autoclass Standard Storage Mumbai", "Cloud Storage", True),
        ("buckets", "Nearline Storage Mumbai (Early Delete)", "Cloud Storage", False),
        ("buckets", "Regional Standard Class A Operations", "Cloud Storage", False),
        ("buckets", "Archive Data Retrieval", "Cloud Storage", False),
    ],
)
def test_the_price_items_of_other_kinds(where: str, item: str, service: str, counts: bool) -> None:
    kinds: dict[str, Any] = {"disks": volume, "sql_instances": sql, "buckets": store}
    entry = kinds[where]()
    plan = move(paid(where, entry["name"], item, "30", service), **{where: [entry]})
    assert only(plan).today == (D("30.00") if counts else None)
    assert rest(plan) == ({} if counts else {service: D("30.00")})


# -- What was billed is not what it is today --------------------------------------------------

E2 = {"machine_type": "e2-standard-4"}


@pytest.mark.parametrize(
    ("where", "changes", "item", "differs"),
    [
        ("servers", E2, CORE, True),
        ("servers", E2, E2_CORE, False),
        ("servers", E2, "Spot Preemptible N2D AMD Instance Ram in Mumbai", True),
        ("servers", {}, "N2 Custom Instance Core running in Mumbai", True),
        ("servers", {"machine_type": "n2-custom-4-16384", "custom": True}, CORE, True),
        (
            "servers",
            {"machine_type": "n2-custom-4-16384-ext", "custom": True},
            "N2 Custom Extended Instance Ram running in Mumbai",
            False,
        ),
        # N1, in its older names.
        (
            "servers",
            {"machine_type": "custom-4-16384", "custom": True},
            "Custom Instance Core",
            False,
        ),
        ("servers", {"machine_type": "n1-standard-4"}, "N1 Predefined Instance Core", False),
        ("servers", {"machine_type": "n1-standard-4"}, "Custom Instance Core", True),
        ("servers", {"machine_type": "c2-standard-4"}, "Compute optimized Core", False),
        ("servers", {"machine_type": "m1-megamem-96"}, "Memory-optimized Instance Core", False),
        ("servers", {"machine_type": "m2-ultramem-208"}, "Memory-optimized Instance Core", False),
        ("servers", {"machine_type": "m4-ultramem-224"}, "M4Ultramem224 Instance Core", False),
        ("servers", {"machine_type": "h4d-highmem-2"}, "H4D-Megamem-192 Instance Core", False),
        ("servers", {}, "Micro Instance with burstable CPU", True),
        ("servers", {}, "A new name for a Core", False),  # it says nothing
        ("disks", {}, BALANCED, False),
        ("disks", {}, "SSD backed PD Capacity in Mumbai", True),
        ("disks", {"type": "pd-standard"}, "Storage PD Capacity in Mumbai", False),
        (
            "disks",
            {"type": "hyperdisk-balanced", "iops": 3000, "throughput_mibps": 140},
            "Hyperdisk Balanced Throughput in Mumbai",
            False,
        ),
        (
            "disks",
            {"type": "hyperdisk-balanced", "iops": 3000, "throughput_mibps": 140},
            "Hyperdisk Extreme IOPS in Mumbai",
            True,
        ),
        ("sql_instances", {}, SQL_CPU, False),
        ("sql_instances", {}, f"{PG} Regional - RAM in Mumbai", True),
        ("sql_instances", {"standby": True}, f"{PG} Regional - RAM in Mumbai", False),
        ("sql_instances", {}, f"{PG} Zonal - Enterprise Plus N vCPU in Mumbai", True),
        ("sql_instances", {"edition": "enterprise_plus"}, f"{PG} Zonal - vCPU in Mumbai", True),
        (
            "sql_instances",
            {"edition": "enterprise_plus"},
            f"{PG} Zonal - Standard storage in Mumbai",
            False,
        ),
        ("sql_instances", {}, f"{PG} Zonal - Small instance in Mumbai", True),
        # Only the older names have the size.
        ("sql_instances", {"vcpus": 2}, f"{PG} Zonal - 8 vCPU + 30GB RAM in Mumbai", True),
        ("sql_instances", {"vcpus": 2}, f"{PG} Zonal - 2 vCPU + 7.5GB RAM in Mumbai", False),
        ("buckets", {}, STANDARD, False),
        ("buckets", {}, "Nearline Storage Mumbai", True),
        ("buckets", {}, "Autoclass Archive Storage Mumbai", True),
        ("buckets", {"sizes": None}, "Archive Storage Mumbai", False),  # it has another reason
    ],
)
def test_a_bill_for_something_else_than_today_is_not_compared(
    where: str, changes: dict[str, Any], item: str, differs: bool
) -> None:
    kinds: dict[str, Any] = {"servers": vm, "disks": volume, "sql_instances": sql, "buckets": store}
    services = {"sql_instances": "Cloud SQL", "buckets": "Cloud Storage"}
    entry = kinds[where](**changes)
    line = paid(where, entry["name"], item, "3", services.get(where, "Compute Engine"))
    found = only(move(line, **{where: [entry]}))
    assert (Reason.CHANGED in found.reasons) is differs, found
    assert found.today == D("3.00")


def test_a_short_time_with_another_size_does_not_matter() -> None:
    def reasons(other: str, credits: dict[str, str] | None = None) -> tuple[Any, ...]:
        rows = (
            paid("servers", "web", CORE, other, credits=credits),
            paid("servers", "web", E2_CORE, "95"),
        )
        return by_name(move(*rows, servers=[vm(**E2)]))["web"].reasons

    assert reasons("5") == ()
    assert reasons("5.1") == (Reason.CHANGED,)
    # A credit can hide the cost, and not the use.
    assert reasons("315", {"SUSTAINED_USAGE_DISCOUNT": "-315"}) == (Reason.CHANGED,)


def test_a_bucket_that_was_emptied_is_not_compared() -> None:
    """S3 and Cloud Storage cost about the same, so half the price means less data than billed."""

    def reasons(cost: str) -> tuple[Any, ...]:
        line = paid("buckets", "images", STANDARD, cost, "Cloud Storage")
        return only(move(line, buckets=[store(standard=2500)])).reasons

    price = one_bucket(sizes=stored(STANDARD=2500)).aws_on_demand
    assert price is not None
    assert reasons(str(price * 2)) == ()
    assert reasons(str(price * 2 + D("0.1"))) == (Reason.CHANGED,)


# -- The two sides ----------------------------------------------------------------------------


def test_dollars_are_only_from_the_rate_of_google() -> None:
    row = paid("servers", "web", CORE, "42500", usd="500")
    plan = move(row, currency="INR", servers=[vm()])
    web = only(plan)
    assert (web.currency, web.today, web.today_usd) == ("INR", D("42500.00"), D("500.00"))
    assert plan.comparison.saving_on_demand == D("354.00")  # 500 - 146
    unknown = move(row | {"usd": None}, currency="INR", servers=[vm()])
    assert only(unknown).today == D("42500.00") and only(unknown).today_usd is None
    assert unknown.comparison.no_saving is NoSaving.NO_USD
    assert unknown.comparison.aws_on_demand == D("146.00")


def test_a_fee_without_dollars_in_another_account_leaves_no_saving() -> None:
    def beside(amount: str, usd: str | None) -> GcpMovePlan:
        accounts = [
            account(paid("servers", "web", CORE, "580")),
            account(fee(amount, FLEXIBLE, project=None, usd=usd), key="b2", currency="EUR"),
        ]
        file = inventory_file(accounts, servers=[vm()])
        return plan_gcp_move(accept(file), PRICES, SIZES, MUMBAI)

    unknown = beside("5000", None).comparison
    assert (unknown.no_saving, unknown.saving_on_demand) == (NoSaving.NO_USD, None)
    assert unknown.saving_savings_plan is None and unknown.today_usd == D("580.00")
    assert beside("5000", "5400").comparison.no_saving is NoSaving.SHARE_TOO_SMALL
    assert beside("50", "54").comparison.no_saving is None
    # Nothing is hidden by a refund, nor by no fee at all.
    for amount in ("0", "-5"):
        assert beside(amount, None).comparison.no_saving is None


def test_a_fee_is_spread_in_dollars_too() -> None:
    credit = {"type": "COMMITTED_USAGE_DISCOUNT", "amount": "-8500", "usd": "-100"}
    server_row = paid("servers", "web", CORE, "8500", usd="100") | {"credits": [credit]}
    plan = move(server_row, fee("7650", usd="90"), currency="INR", servers=[vm()])
    assert (only(plan).today, only(plan).today_usd) == (D("3825.00"), D("45.00"))
    assert rest(plan) == {OtherCost.COMMITMENT_UNUSED: D("3825.00")}


@pytest.mark.parametrize(
    ("bill", "gap"),
    [
        (without_cost("no_export", "b1"), NoSaving.NO_BILL),
        (without_cost("denied", "b1"), NoSaving.NO_BILL),
        (
            account(paid(None, None, CORE, "500"), status="standard_only"),
            NoSaving.BILL_WITHOUT_RESOURCES,
        ),
        (
            account(paid("servers", "web", CORE, "500"), first_usage="2026-11-20T07:00:00Z"),
            NoSaving.BILL_INCOMPLETE,
        ),
    ],
)
def test_without_a_usable_bill_there_is_no_saving(bill: dict[str, Any], gap: NoSaving) -> None:
    assert not has_usable_bill(accept(inventory_file([bill], servers=[vm()])))
    plan = move(accounts=[bill], servers=[vm()])
    assert plan.comparison.no_saving is gap and plan.comparison.items == 0
    assert plan.comparison.saving_on_demand is None
    assert plan.aws_on_demand == D("146.00") and only(plan).target == "m7i.xlarge"
    assert not plan.estimated
    assert sum(one.total for one in plan.totals) == (0 if gap is NoSaving.NO_BILL else 500)


def test_a_part_of_a_month_is_not_compared() -> None:
    other = f"p2/{ZONE}/b"
    late = account(paid("servers", "web", CORE, "50"), last_usage="2026-11-20T07:00:00Z")
    good = account(paid("servers", other, CORE, "200", project="p2"), key="b2")
    plan = move(accounts=[late, good], servers=[vm(), vm("b", id=other)])
    found = by_name(plan)
    assert found["web"].reasons == (Reason.BILL_INCOMPLETE,) and not found["b"].reasons


@pytest.mark.parametrize("note", ["late_costs_missing", "small_costs_merged"])
def test_a_bill_that_can_be_too_low_is_compared_with_a_warning(note: str) -> None:
    """Today then looks too cheap, so the saving is never too high."""
    plan = move(
        accounts=[account(paid("servers", "web", CORE, "500"), notes=[note])], servers=[vm()]
    )
    assert plan.summary.warnings == {"b1": (note,)}
    assert plan.comparison.items == 1


def test_a_project_that_changed_its_bill_in_the_month_is_not_compared() -> None:
    first = account(paid("servers", "web", CORE, "50"))
    second = account(paid("servers", "web", CORE, "4000", usd="50"), key="b2", currency="INR")
    plan = move(accounts=[first, second], servers=[vm()])
    assert only(plan).reasons == (Reason.TWO_BILLS,) and only(plan).today == D("50.00")
    assert [(one.currency, one.total) for one in plan.totals] == [
        ("INR", D("4000.00")),
        ("USD", D("50.00")),
    ]


def test_an_item_needs_a_cost_and_a_whole_month() -> None:
    assert only(move(servers=[vm()])).reasons == (Reason.NO_COST,)
    assert only(move(paid("servers", "web", CORE, "0"), servers=[vm()])).reasons == (
        Reason.NO_COST,
    )
    new = move(paid("servers", "web", CORE, "50"), servers=[vm(created_at=IN_NOVEMBER)])
    assert only(new).reasons == (Reason.NEW,)
    dear = move(paid("servers", "web", CORE, "731"), servers=[vm()])
    assert only(dear).reasons == (Reason.PRICE_FAR_BELOW_COST,)


def test_a_saving_needs_80_percent_of_the_analysed_cost() -> None:
    lists = {"servers": [vm(), vm("gpu", gpus=1, gpu_type="nvidia-tesla-t4")]}
    enough = move(paid("servers", "web", CORE, "80"), paid("servers", "gpu", CORE, "20"), **lists)
    assert enough.comparison.no_saving is None
    few = move(paid("servers", "web", CORE, "79"), paid("servers", "gpu", CORE, "21"), **lists)
    assert few.comparison.no_saving is NoSaving.SHARE_TOO_SMALL


# -- Servers ----------------------------------------------------------------------------------


def test_a_server_is_sized_on_its_use() -> None:
    item = one_server()
    assert (item.target, item.aws_on_demand) == ("m7i.xlarge", D("146.00"))
    assert item.aws_savings_plan == D("102.20")
    assert (item.confidence, item.notes, item.reasons) == (Confidence.NORMAL, (), ())
    small = one_server(cpu=IDLE, memory=IDLE)
    assert small.target == "m7i.large" and small.aws_on_demand == D("73.00")
    assert small.notes == (Note.SMALLER,) and small.confidence is Confidence.NORMAL
    assert one_server(architecture="arm64").target == "m7g.xlarge"
    custom = one_server(machine_type="n2-custom-4-9216", custom=True, memory_gib=9.0)
    assert custom.target == "m7i.xlarge"


@pytest.mark.parametrize(
    "missing", [{"cpu": None}, {"memory": None}, {"cpu": None, "memory": None}]
)
def test_without_one_of_the_two_figures_a_server_keeps_its_size(missing: dict[str, Any]) -> None:
    item = one_server(**{"cpu": IDLE, "memory": IDLE} | missing)
    assert item.target == "m7i.xlarge" and item.confidence is Confidence.LOW
    assert item.notes == (Note.ALLOCATED,)


@pytest.mark.parametrize(
    "changes",
    [
        {"kubernetes": True},
        # The file can lack the label, and these names are those of Google alone.
        {"name": "gke-shop-pool-1a2b3c4d-x9zz", "id": f"p1/{ZONE}/gke-shop-pool-1a2b3c4d-x9zz"},
        {"name": "gk3-shop-pool-1a2b3c4d-x9zz", "id": f"p1/{ZONE}/gk3-shop-pool-1a2b3c4d-x9zz"},
    ],
)
@pytest.mark.parametrize("figures", [IDLE, None])
def test_a_node_of_kubernetes_keeps_its_size(changes: dict[str, Any], figures: Any) -> None:
    """Containers are placed by what they reserve, not by what they use."""
    server = vm(**changes, cpu=figures, memory=figures)
    row = paid("servers", server["name"], CORE, "500")
    disks = [volume("root", attached_to=[server["id"]])]
    item = move(row, servers=[server], disks=disks).items[0]
    assert item.target == "m7i.xlarge" and item.notes == (Note.KUBERNETES,)
    assert item.confidence is Confidence.NORMAL


@pytest.mark.parametrize("series", ["t2d-standard-2", "h3-standard-2", "h4d-highmem-2"])
def test_a_vcpu_that_is_a_full_core_counts_twice(series: str) -> None:
    changes = {"machine_type": series, "vcpus": 2, "memory_gib": 8}
    item = one_server(**changes)
    assert item.target == "m7i.xlarge" and item.notes == (Note.FULL_CORES,)
    idle = one_server(**changes, cpu=IDLE, memory=IDLE)
    assert idle.target == "m7i.large" and idle.notes == (Note.SMALLER, Note.FULL_CORES)
    # A vCPU of Graviton is a full core too.
    arm = one_server(**changes | {"machine_type": "c4a-standard-2", "architecture": "arm64"})
    assert arm.target == "m7g.large" and arm.notes == ()


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"state": "stopped"}, Reason.STOPPED),
        ({"state": "suspended"}, Reason.STOPPED),
        ({"sole_tenant": True}, Reason.SOLE_TENANT),
        ({"gpus": 1, "gpu_type": "nvidia-tesla-t4"}, Reason.GPU),
        ({"vcpus": None, "memory_gib": None}, Reason.SIZE_UNKNOWN),
        ({"architecture": "arm64", "os": "windows"}, Reason.WINDOWS_ON_ARM),
        ({"vcpus": 900, "memory_gib": 9000}, Reason.TOO_LARGE),
    ],
)
def test_a_server_without_an_aws_price(changes: dict[str, Any], reason: Reason) -> None:
    item = one_server(**changes)
    assert item.reasons == (reason,) and item.aws_on_demand is None
    assert item.today == D("500.00")


SQL_LICENCE = "windows-sql-cloud/sql-server-2022-{}"


@pytest.mark.parametrize(
    ("changes", "notes", "low"),
    [
        ({"spot": True}, {Note.SPOT}, False),
        ({"kubernetes": True, "managed_group": None}, {Note.KUBERNETES}, False),
        ({"managed_group": f"p1/{REGION}/workers"}, {Note.MANAGED_GROUP}, False),
        ({"state": "other"}, {Note.STATE_UNKNOWN}, False),
        ({"local_ssd_gib": 375}, {Note.LOCAL_SSD}, True),
        ({"os": "unknown", "licences": []}, {Note.OS_UNKNOWN}, True),
        ({"licences": ["rhel-cloud/rhel-9-server"]}, {Note.OS_LICENCE}, True),
        ({"licences": ["suse-sap-cloud/sles-sap-15"]}, {Note.OS_LICENCE}, True),
        ({"licences": ["rhel-cloud/rhel-9-byos"]}, set(), False),
        ({"licences": ["suse-byos-cloud/sles-15-byos"]}, set(), False),
        ({"licences": ["linux-sql-cloud/sql-server-2022-web"]}, {Note.DATABASE_LICENCE}, True),
        ({"licences": ["linux-sql-cloud/sql-server-2022-express"]}, set(), False),
    ],
)
def test_what_a_reader_must_know_about_a_server(
    changes: dict[str, Any], notes: set[Note], low: bool
) -> None:
    item = one_server(**changes)
    assert set(item.notes) == notes and not item.reasons
    assert item.aws_on_demand == D("146.00")
    assert (item.confidence is Confidence.LOW) == low


def test_windows_is_priced_with_its_licence() -> None:
    windows = "windows-cloud/windows-server-2022-dc"
    paid_for = one_server(os="windows", licences=[windows, SQL_LICENCE.format("standard")])
    assert paid_for.aws_on_demand == D("292.00")
    assert paid_for.notes == (Note.DATABASE_LICENCE,)
    for licences in ([f"{windows}-byol"], []):
        own = one_server(os="windows", licences=licences)
        assert own.notes == (Note.NEW_LICENCE_COST,) and own.aws_on_demand == D("292.00")


def test_how_long_a_server_ran() -> None:
    some = usage(hours=100, average=50, p95=80, maximum=90)
    assert one_server(cpu=some, memory=some).notes == (Note.PART_TIME, Note.SHORT_HISTORY)
    bare = move(paid("servers", "web", CORE, "500"), servers=[vm()])
    assert only(bare).notes == (Note.NO_DISK,) and only(bare).confidence is Confidence.LOW


@pytest.mark.parametrize(
    ("machine_type", "vcpus", "memory", "target"),
    [
        # Baselines of two vCPU: 0.2, 0.4 and 0.6. The CPU figure is not used.
        ("e2-micro", 2, 1, "t3.small"),
        ("f1-micro", 1, 0.6, "t3.micro"),
        ("e2-small", 2, 2, "t3.large"),
        ("g1-small", 1, 1.7, "t3.large"),
        ("e2-medium", 2, 4, "m7i.large"),
        ("e2-custom-micro-1024", 2, 1, "t3.small"),
        ("e2-custom-medium-8192", 2, 8, "m7i.large"),
    ],
)
def test_a_shared_core_server_keeps_its_share(
    machine_type: str, vcpus: int, memory: float, target: str
) -> None:
    changes = {"machine_type": machine_type, "vcpus": vcpus, "memory_gib": memory}
    item = one_server(**changes, shared_core=True, sizes=WITH_BURSTABLE)
    assert item.target == target and Note.SHARED_CORE in item.notes
    assert item.confidence is Confidence.LOW


def test_a_shared_core_server_without_a_fit() -> None:
    for changes in ({"memory_gib": 900}, {"machine_type": "e2-new"}):
        own = {"machine_type": "e2-micro", "vcpus": 2, "memory_gib": 1, "shared_core": True}
        assert one_server(**own | changes).aws_on_demand is None


# -- Disks ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "target", "price"),
    [
        # gp3: 0.08 a GiB, 0.005 an IOPS above 3,000, 0.04 a MiB/s above 125.
        ({"type": "pd-standard", "size_gib": 100}, "gp3", "8.00"),  # 150 IOPS, 12 MiB/s
        ({"type": "pd-standard", "size_gib": 20_000}, "gp3", "1703.00"),  # 15,000, 1,200
        ({"type": "pd-balanced", "size_gib": 100}, "gp3", "12.72"),  # 3,600, 168
        ({"type": "pd-ssd", "size_gib": 100}, "gp3", "44.52"),  # 9,000, 288
        ({"type": "hyperdisk-balanced", "iops": 3000, "throughput_mibps": 140}, "gp3", "8.60"),
        ({"type": "hyperdisk-throughput", "throughput_mibps": 100}, "gp3", "8.00"),
    ],
)
def test_the_speed_of_a_disk(changes: dict[str, Any], target: str, price: str) -> None:
    item = one_disk(**{"size_gib": 100, "iops": None, "throughput_mibps": None} | changes)
    assert (item.target, item.aws_on_demand) == (target, D(price))
    assert (Note.SPEED_FROM_SIZE in item.notes) == changes["type"].startswith("pd-")


@pytest.mark.parametrize(
    ("kind", "size", "price"),
    [
        # 8 a 100 GiB, 0.005 an IOPS above 3,000, 0.04 a MiB/s above 125.
        ("pd-ssd", 10, "15.60"),  # 5,000 IOPS and 245 MiB/s
        ("pd-ssd", 1, "4.72"),  # 3,000 and 241
        ("pd-balanced", 1, "0.72"),  # 3,000 and 141
    ],
)
def test_the_base_speed_of_a_small_disk_does_not_need_io2(kind: str, size: int, price: str) -> None:
    item = one_disk(type=kind, size_gib=size)
    assert (item.target, item.aws_on_demand) == ("gp3", D(price))
    assert Note.LOWER_PERFORMANCE in item.notes


def test_a_large_disk_can_still_need_io2() -> None:
    assert one_disk(type="pd-ssd", size_gib=2_600).target == "gp3"  # 78,000 without the base
    large = one_disk(type="pd-ssd", size_gib=3_000)
    assert large.target == "io2" and Note.LOWER_PERFORMANCE not in large.notes


@pytest.mark.parametrize(
    ("changes", "speed"),
    [
        ({"type": "pd-standard", "size_gib": 1}, (2, 1)),
        ({"type": "pd-balanced", "size_gib": 65_536}, (80_000, 1_200)),
        ({"type": "pd-ssd", "size_gib": 65_536}, (100_000, 1_200)),
        ({"type": "pd-extreme", "iops": 10_000}, (10_000, 2_500)),
        ({"type": "pd-extreme", "iops": 120_000}, (120_000, 4_000)),
        ({"type": "pd-extreme", "iops": None}, (None, None)),
        ({"type": "hyperdisk-extreme", "iops": 350_000}, (350_000, 5_000)),
        ({"type": "hyperdisk-ml", "throughput_mibps": 1_000}, (16_000, 1_000)),
        ({"type": "hyperdisk-throughput", "throughput_mibps": 2_400}, (9_600, 2_400)),
        ({"type": "hyperdisk-balanced", "iops": 5}, (5, None)),
        ({"type": "hyperdisk-new", "iops": 5}, None),
    ],
)
def test_the_formulas_of_google(changes: dict[str, Any], speed: Any) -> None:
    own = {"iops": None, "throughput_mibps": None} | changes
    file = accept(inventory_file([account()], disks=[volume(**own)]))
    assert _speed(file.disks[0]) == speed


@pytest.mark.parametrize(
    ("changes", "reason", "priced"),
    [
        ({"zones": [ZONE, "asia-south1-b"], "id": f"p1/{REGION}/data"}, Reason.ZONE_COPIES, True),
        ({"in_storage_pool": True}, Reason.STORAGE_POOL, True),
        ({"type": "hyperdisk-new"}, Reason.DISK_TYPE_UNKNOWN, False),
        ({"type": "hyperdisk-balanced"}, Reason.PERFORMANCE_UNKNOWN, False),
        ({"type": "hyperdisk-extreme", "iops": 350_000}, Reason.TOO_FAST, False),
        ({"size_gib": 65_537}, Reason.TOO_LARGE, False),
        (
            {"attached_to": [f"p1/{ZONE}/s{n}" for n in range(17)]},
            Reason.TOO_MANY_SERVERS,
            False,
        ),
    ],
)
def test_a_disk_that_is_not_compared(changes: dict[str, Any], reason: Reason, priced: bool) -> None:
    entry = volume(**changes)
    item = only(move(paid("disks", entry["id"], BALANCED, "10"), disks=[entry]))
    assert reason in item.reasons and (item.aws_on_demand is not None) == priced


def test_a_disk_of_several_servers_is_io2() -> None:
    two = [f"p1/{ZONE}/a", f"p1/{ZONE}/b"]
    file = inventory_file([account()], disks=[volume(attached_to=two, size_gib=100)])
    item = only(plan_gcp_move(accept(file), PRICES, SIZES, MUMBAI))
    assert (item.target, item.aws_on_demand) == ("io2", D("228.50"))  # 100 GiB and 3,600 IOPS
    assert Note.SHARED in item.notes and Note.UNATTACHED not in item.notes
    # The limit of gp3 is not for io2: a small one keeps its 3,030 IOPS.
    file = inventory_file([account()], disks=[volume(attached_to=two, size_gib=5)])
    small = only(plan_gcp_move(accept(file), PRICES, SIZES, MUMBAI))
    assert (small.target, small.aws_on_demand) == ("io2", D("182.43"))
    assert Note.LOWER_PERFORMANCE not in small.notes


# -- Databases --------------------------------------------------------------------------------


def test_a_database_becomes_the_same_engine() -> None:
    item = one_sql(vcpus=2, memory_gib=7.5, tier="db-custom-2-7680", storage_gib=100)
    assert item.target == "db.r6g.large" and item.multi_az is False
    single = item.aws_on_demand
    storage = PRICES.database_storage("postgres", Deployment.SINGLE_AZ, "gp3_gb_month")
    assert single == (D("182.5") + storage.cost(D(100))).quantize(D("0.01"))
    assert one_sql(standby=True).target == "db.m6i.large"
    assert one_sql(standby=True).multi_az


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"state": "stopped"}, Reason.STOPPED),
        ({"role": "green"}, Reason.TEMPORARY_COPY),
        ({"vcpus": None}, Reason.SIZE_UNKNOWN),
        ({"storage_gib": None}, Reason.STORAGE_UNKNOWN),
        ({"engine": "sqlserver", "version": "SQLSERVER_2022"}, Reason.EDITION_UNKNOWN),
        ({"engine": "sqlserver", "version": "SQLSERVER_2022_WEB"}, Reason.NOT_PRICED),
        ({"tier": "db-perf-optimized-N-128", "vcpus": 128}, Reason.TOO_LARGE),
    ],
)
def test_a_database_without_an_aws_price(changes: dict[str, Any], reason: Reason) -> None:
    item = one_sql(**changes)
    assert item.reasons == (reason,) and item.aws_on_demand is None


@pytest.mark.parametrize(
    ("changes", "note", "low"),
    [
        ({"edition": "enterprise_plus"}, Note.ENTERPRISE_PLUS, False),
        ({"engine": "sqlserver", "version": "SQLSERVER_2022_STANDARD"}, Note.SQL_SERVER, True),
        ({"version": "POSTGRES_13"}, Note.OLD_VERSION, True),
        ({"version": "POSTGRES_9_6"}, Note.OLD_VERSION, True),
        ({"engine": "mysql", "version": "MYSQL_8_0_36"}, Note.OLD_VERSION, True),
        ({"role": "read_replica"}, Note.REPLICA, False),
        ({"storage_gib": 20_000}, Note.STORAGE_ABOVE_LIMIT, True),
        ({"iops": 3001}, Note.PERFORMANCE_NOT_INCLUDED, True),
        ({"iops": 3000, "throughput_mibps": 141}, Note.PERFORMANCE_NOT_INCLUDED, True),
        ({"state": "other"}, Note.STATE_UNKNOWN, False),
    ],
)
def test_what_a_reader_must_know_about_a_database(
    changes: dict[str, Any], note: Note, low: bool
) -> None:
    item = one_sql(**changes)
    assert note in item.notes and item.aws_on_demand is not None
    assert (item.confidence is Confidence.LOW) == low
    for version in ("POSTGRES_14", "POSTGRES_16"):
        assert not one_sql(version=version).notes
    new = one_sql(engine="mysql", version="MYSQL_8_4")
    assert not new.notes


@pytest.mark.parametrize(
    ("changes", "iops", "mibps"),
    [
        ({"storage_gib": 399}, 3_000, 125),
        ({"storage_gib": 400}, 12_000, 500),
        ({"storage_gib": 400, "engine": "mysql", "version": "MYSQL_8_4"}, 12_000, 500),
        (
            {"storage_gib": 400, "engine": "sqlserver", "version": "SQLSERVER_2022_STANDARD"},
            3_000,
            125,
        ),
    ],
)
def test_only_speed_that_rds_does_not_include_is_named(
    changes: dict[str, Any], iops: int, mibps: int
) -> None:
    def named(**speed: int) -> bool:
        item = one_sql(**changes, **speed)
        found = Note.PERFORMANCE_NOT_INCLUDED in item.notes
        assert (item.confidence is Confidence.LOW) == (found or server)
        return found

    server = changes.get("engine") == "sqlserver"
    assert not named(iops=iops, throughput_mibps=mibps)
    assert named(iops=iops + 1, throughput_mibps=mibps)
    assert named(iops=iops, throughput_mibps=mibps + 1)


def test_the_speed_of_a_database_makes_no_saving() -> None:
    plan = move(
        paid("sql_instances", "orders", SQL_CPU, "190", "Cloud SQL"),
        paid("sql_instances", "orders", f"{PG} Zonal - Hyperdisk IOPS", "630", "Cloud SQL"),
        paid("sql_instances", "orders", f"{PG} Zonal - Hyperdisk Throughput", "64", "Cloud SQL"),
        sql_instances=[sql(iops=23_000, throughput_mibps=800)],
    )
    assert only(plan).today == D("190.00") and rest(plan) == {"Cloud SQL": D("694.00")}


def test_a_shared_core_database_can_be_burstable() -> None:
    small = {"tier": "db-f1-micro", "vcpus": None, "memory_gib": 0.6}
    assert one_sql(**small, shared_core=True).target == "db.t3.medium"
    assert one_sql(tier="db-custom-1-3840", vcpus=1, memory_gib=3.75).target != "db.t3.medium"


def test_a_read_pool_has_its_price_for_each_node() -> None:
    one, three = (one_sql(role="read_pool", nodes=nodes) for nodes in (1, 3))
    assert one.aws_on_demand and three.aws_on_demand == one.aws_on_demand * 3
    assert three.count == 3


def alloydb(
    *instances: dict[str, Any], amount: str = "900", **changes: Any
) -> tuple[GcpMoveItem, GcpMovePlan]:
    own = {"id": f"p1/{REGION}/main", "name": "main", "storage_used_bytes": 100 * GIB}
    cluster = alloydb_cluster(**own) | {"created_at": OLD} | changes
    rows = [
        alloydb_instance(
            **{"id": f"p1/{REGION}/main/n{n}", "name": f"n{n}", "vcpus": 2, "memory_gib": 16.0}
            | {"standby": False, "created_at": OLD}
            | one
        )
        for n, one in enumerate(instances)
    ]
    storage = "AlloyDB Cluster Database Storage in Mumbai"
    cpu = "AlloyDB Instance vCPU Cores in Mumbai"
    plan = move(
        paid("alloydb_clusters", "main", storage, amount, "AlloyDB"),
        *(paid("alloydb_instances", one["id"], cpu, amount, "AlloyDB") for one in rows),
        alloydb_clusters=[cluster],
        alloydb_instances=rows,
    )
    return only(plan), plan


def aurora_storage(gib: int) -> Decimal:
    price = PRICES.database_storage(
        "aurora-postgresql", Deployment.IO_OPTIMIZED, "storage_gb_month"
    )
    return price.cost(D(gib))


def test_a_cluster_of_alloydb_becomes_one_of_aurora() -> None:
    pool = {"role": "read_pool", "nodes": 3, "vcpus": 4, "memory_gib": 32.0}
    item, plan = alloydb({"standby": True}, pool)
    # Two of db.r6g.large and three of db.r6g.xlarge.
    price = (2 * D("0.3") + 3 * D("0.6")) * 730 + aurora_storage(100)
    assert item.aws_on_demand == price.quantize(D("0.01"))
    assert (item.target, item.count, item.multi_az) == ("db.r6g.xlarge", 5, True)
    assert item.today == D("2700.00") and not item.reasons
    assert item.confidence is Confidence.LOW and item.notes == (Note.CHECK_FEATURES,)
    assert item.resources == (item.id, f"{item.id}/n0", f"{item.id}/n1")
    assert rest(plan) == {}


@pytest.mark.parametrize(
    ("changes", "instances", "reason"),
    [
        ({"state": "stopped"}, [{}], Reason.STOPPED),
        ({}, [{"state": "stopped"}], Reason.STOPPED),
        ({}, [], Reason.NO_INSTANCES),
        ({"storage_used_bytes": None}, [{}], Reason.STORAGE_UNKNOWN),
        ({}, [{"memory_gib": None}], Reason.SIZE_UNKNOWN),
        ({}, [{}, {"vcpus": 128}], Reason.TOO_LARGE),
    ],
)
def test_a_cluster_without_an_aws_price(
    changes: dict[str, Any], instances: list[dict[str, Any]], reason: Reason
) -> None:
    item, _ = alloydb(*instances, **changes)
    assert item.reasons == (reason,) and item.aws_on_demand is None


def test_a_second_cluster_and_a_stopped_instance() -> None:
    second, _ = alloydb({"role": "secondary"}, role="secondary", amount="300")
    assert second.reasons == (Reason.SECOND_REGION,) and second.aws_on_demand is not None
    some, _ = alloydb({}, {"state": "stopped"})
    assert Note.SOME_STOPPED in some.notes and some.count == 1


def test_spanner_and_sole_tenant_nodes_are_only_listed() -> None:
    spanner = spanner_instance(id="p1/nam3/ledger", config="nam3", region=None)
    nodes = node_group(id=f"p1/{ZONE}/licensed", nodes=3)
    plan = move(
        paid("spanner_instances", "p1/nam3/ledger", "Nodes", "700", "Cloud Spanner"),
        paid("node_groups", "licensed", "Sole Tenancy Instance Core", "900"),
        spanner_instances=[spanner],
        node_groups=[nodes],
    )
    assert [(i.reasons, i.today, i.count, i.aws_on_demand) for i in plan.items] == [
        ((Reason.APPLICATION_CHANGE,), D("700.00"), 1, None),
        ((Reason.SOLE_TENANT,), D("900.00"), 3, None),
    ]
    assert plan.without_aws_price == 2 and plan.aws_on_demand is None


# -- Buckets ----------------------------------------------------------------------------------


def test_each_storage_class_has_its_equal() -> None:
    def price(kind: str, gib: int) -> Decimal:
        return PRICES.bucket_storage(kind).cost(D(gib))

    for name, kind in {
        "STANDARD": "StandardStorage",
        "REGIONAL": "StandardStorage",
        "NEARLINE": "StandardIAStorage",
        "COLDLINE": "GlacierInstantRetrievalStorage",
        "ARCHIVE": "GlacierInstantRetrievalStorage",
    }.items():
        item = one_bucket(sizes=stored(**{name: 1000}))
        assert item.aws_on_demand == price(kind, 1000).quantize(D("0.01")), name
        assert (Note.ARCHIVE_CAN_BE_CHEAPER in item.notes) == (name == "ARCHIVE")
        small = Note.MINIMUM_OBJECT_SIZE in item.notes
        assert small == (name in ("NEARLINE", "COLDLINE", "ARCHIVE"))
    every_kind = one_bucket(sizes=stored(STANDARD=500) + stored("soft_deleted", STANDARD=500))
    assert every_kind.aws_on_demand == price("StandardStorage", 1000).quantize(D("0.01"))


@pytest.mark.parametrize(
    ("changes", "reason", "priced"),
    [
        ({"sizes": None}, Reason.SIZE_UNKNOWN, False),
        ({"sizes": []}, Reason.NO_OBJECTS, False),
        ({"sizes": stored(STANDARD=0)}, Reason.NO_OBJECTS, False),
        ({"sizes": stored(RAPID=1)}, Reason.CLASS_NOT_MAPPED, False),
        ({"location_type": "zone"}, Reason.CLASS_NOT_MAPPED, False),
        ({"location_type": "dual-region"}, Reason.SECOND_REGION, True),
        ({"location_type": "multi-region"}, Reason.SECOND_REGION, True),
    ],
)
def test_a_bucket_that_is_not_compared(
    changes: dict[str, Any], reason: Reason, priced: bool
) -> None:
    item = one_bucket(**changes)
    assert item.reasons == (reason,) and (item.aws_on_demand is not None) == priced


# -- The plan ---------------------------------------------------------------------------------


def test_only_real_prices_of_today_can_be_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, NOW)
    file = accept(inventory_file([account()]))
    assert plan_gcp_move(file, PRICES, SIZES, MUMBAI).customer_presentable
    fixture = JsonPricingProvider.from_path(FIXTURE)
    prices = parsed(document(fixture.region))
    assert not plan_gcp_move(file, prices, fixture, fixture.region).customer_presentable
    old = "2026-12-01T00:00:00Z"
    old_prices = parsed(prices_document() | {"generated_at": old})
    old_sizes = parse_snapshot(seal(sizes_document(old)), now=NOW)
    set_clock(monkeypatch, NOW + timedelta(days=30))
    assert plan_gcp_move(file, PRICES, SIZES, MUMBAI).customer_presentable
    assert not plan_gcp_move(file, old_prices, SIZES, MUMBAI).customer_presentable
    assert not plan_gcp_move(file, PRICES, old_sizes, MUMBAI).customer_presentable


def test_the_price_files_must_be_for_the_target() -> None:
    file = accept(inventory_file([account()]))
    with pytest.raises(ValueError, match="target Region"):
        plan_gcp_move(file, parsed(document(SINGAPORE)), SIZES, MUMBAI)
    with pytest.raises(ValueError, match="target Region"):
        plan_gcp_move(file, PRICES, SIZES, SINGAPORE)


def test_what_only_the_bill_names_is_counted() -> None:
    rows = [
        {"project": "p1", "service": "Cloud Run", "count": 2},
        {"project": "p2", "service": "Cloud Run", "count": 3},
        {"project": None, "service": "Pub/Sub", "count": 1},
    ]
    one = account() | {"counted": rows}
    plan = move(accounts=[one])
    assert [(c.service, c.count) for c in plan.counted] == [("Cloud Run", 5), ("Pub/Sub", 1)]
    assert {"both_sides_at_the_same_time", "data_out_of_google"} <= set(map(str, plan.not_priced))


def test_a_service_with_the_name_of_a_code_stays_apart() -> None:
    SERVICES["tax"] = "0000-0000-0001"
    plan = move(paid(None, None, "x", "5", "tax"), paid(None, None, "y", "7", "tax", kind="tax"))
    assert [(one.category, one.amount) for one in plan.not_analysed] == [("tax", D("5.00"))]
    assert [(one.category, one.amount) for one in plan.other_costs] == [("tax", D("7.00"))]
    assert plan.totals[0].total == D("12.00")


def test_the_data_to_move() -> None:
    plan = move(
        disks=[volume(size_gib=100)],
        sql_instances=[
            sql(storage_gib=50),
            sql("copy", role="read_replica", storage_gib=50),
            sql("unknown", storage_gib=None),
        ],
        buckets=[store(standard=10), store("secret", sizes=None)],
        spanner_instances=[
            spanner_instance(id=f"p1/regional-{REGION}/a", storage_used_bytes=5 * GIB)
        ],
    )
    data = plan.data
    assert (data.disks_gb, data.databases_gb, data.buckets_gb, data.total_gb) == (
        D("100.00"),
        D("55.00"),
        D("10.00"),
        D("165.00"),
    )
    assert data.unknown_sizes == 2


# -- Every estate -----------------------------------------------------------------------------


def random_estate(seed: int, size: int) -> dict[str, list[dict[str, Any]]]:
    """`size` servers, and the other lists in proportion."""
    pick = random.Random(seed)  # noqa: S311 - repeatable test data

    def maybe(value: Any) -> Any:
        return pick.choice((value, value, None))

    def figures() -> dict[str, Any] | None:
        average, p95, maximum = sorted(round(pick.uniform(0, 100), 2) for _ in range(3))
        hours = pick.choice((1, 100, 319, 320, 336))
        return maybe(usage(hours=hours, average=average, p95=p95, maximum=maximum))

    def named(place: str, name: str, number: int) -> dict[str, Any]:
        own = f"{name}{number}"
        return {"id": f"p{number % 3 + 1}/{place}/{own}", "name": own, "created_at": when()}

    def when() -> str | None:
        return pick.choice((OLD, OLD, IN_NOVEMBER, None))

    def machine() -> dict[str, Any]:
        kinds = (
            ("n2-standard-2", 2, 8),
            ("c3-highmem-88", 88, 704),
            ("e2-micro", 2, 1),
            ("n1-custom-64-262144", 64, 256),
            ("new", None, None),
        )
        name, vcpus, memory = pick.choice(kinds)
        gpu = pick.random() < 0.1
        return {
            "machine_type": name,
            "vcpus": vcpus,
            "memory_gib": memory,
            "shared_core": name == "e2-micro",
            "gpus": int(gpu),
            "gpu_type": "nvidia-tesla-t4" if gpu else None,
            "architecture": pick.choice(("x64", "x64", "arm64", None)),
            "os": pick.choice(("windows", "linux", "unknown")),
            "licences": pick.choice(([], ["rhel-cloud/rhel-9"], ["windows-cloud/windows-2022"])),
            "state": pick.choice(("running", "running", "stopped", "other")),
            "spot": pick.random() < 0.1,
            "sole_tenant": pick.random() < 0.1,
            "cpu": figures(),
            "memory": figures(),
        }

    disk_types = ("pd-standard", "pd-balanced", "pd-ssd", "pd-extreme", "hyperdisk-balanced", "x")
    versions = (
        ("postgresql", "POSTGRES_16"),
        ("mysql", "MYSQL_8_0"),
        ("sqlserver", "SQLSERVER_2022_STANDARD"),
        ("sqlserver", "SQLSERVER_2022_NEW"),
    )
    classes = ("STANDARD", "NEARLINE", "COLDLINE", "ARCHIVE", "NEW")
    databases = []
    for n in range(size):
        engine, version = pick.choice(versions)
        role = pick.choice(("primary", "read_replica", "read_pool", "green"))
        vcpus, memory = pick.choice(((2, 8), (4, 32), (128, 864), (None, None)))
        databases.append(
            sql_instance(
                **named(REGION, "sql", n),
                engine=engine,
                version=version,
                role=role,
                nodes=pick.randrange(1, 5) if role == "read_pool" else 1,
                tier="db-other",
                vcpus=vcpus,
                memory_gib=memory,
                storage_gib=maybe(pick.choice((0, 10, 500, 60_000))),
                standby=pick.random() < 0.5,
                state=pick.choice(("running", "running", "stopped", "other")),
            )
        )
    clusters = [
        alloydb_cluster(
            **named(REGION, "alloy", n),
            role=pick.choice(("primary", "secondary")),
            state=pick.choice(("running", "stopped")),
            storage_used_bytes=maybe(10**12),
        )
        for n in range(max(size // 5, 1))
    ]
    return {
        "servers": [server(**named(ZONE, "x", n), **machine()) for n in range(size)],
        "disks": [
            disk(
                **named(ZONE, "x", n),  # the same IDs as the servers
                type=pick.choice(disk_types),
                size_gib=pick.choice((1, 100, 65_536, 1_000_000)),
                iops=maybe(pick.choice((0, 5000, 160_000, 400_000))),
                throughput_mibps=maybe(pick.choice((0, 100, 900, 10_000))),
                in_storage_pool=pick.random() < 0.1,
                attached_to=[],
            )
            for n in range(size * 4)
        ],
        "sql_instances": databases,
        "alloydb_clusters": clusters,
        "alloydb_instances": [
            alloydb_instance(
                id=f"{clusters[n % len(clusters)]['id']}/n{n}",
                name=f"n{n}",
                vcpus=maybe(2),
                memory_gib=16.0,
                standby=False,
                state=pick.choice(("running", "stopped")),
            )
            for n in range(size)
        ],
        "spanner_instances": [
            spanner_instance(**named(f"regional-{REGION}", "s", n))
            for n in range(max(size // 5, 1))
        ],
        "buckets": [
            bucket(
                **named(REGION, "store", n),
                location_type=pick.choice(("region", "region", "dual-region", "zone")),
                sizes=maybe(
                    [
                        one
                        for name in pick.sample(classes, pick.randrange(4))
                        for one in stored(**{name: pick.choice((0, 1, 10**5))})
                    ]
                ),
            )
            for n in range(size * 2)
        ],
        "node_groups": [node_group(**named(ZONE, "g", n)) for n in range(max(size // 5, 1))],
    }


BILLED = [
    (CORE, "Compute Engine"),
    (WINDOWS, "Compute Engine"),
    (BALANCED, "Compute Engine"),
    (SQL_CPU, "Cloud SQL"),
    ("AlloyDB Instance vCPU Cores in Mumbai", "AlloyDB"),
    (STANDARD, "Cloud Storage"),
    ("Something else", "Cloud Spanner"),
    None,
]


def random_bill(
    seed: int, lists: dict[str, list[dict[str, Any]]], limit: int = 10**9
) -> list[dict[str, Any]]:
    """Two bills: rupees with dollars, and euros without. The project p3 is in both."""
    pick = random.Random(seed)  # noqa: S311 - repeatable test data
    kinds = (
        "SUSTAINED_USAGE_DISCOUNT",
        "COMMITTED_USAGE_DISCOUNT",
        "COMMITTED_USAGE_DISCOUNT_DOLLAR_BASE",
        "DISCOUNT",
        "PROMOTION",
        "NEW_KIND",
    )

    def credits(amount: Decimal) -> dict[str, str]:
        found = pick.sample(kinds, pick.choice((0, 0, 1, 2)))
        return {kind: f"{-amount * D(pick.choice(('0.2', '0.5', '1'))):.9f}" for kind in found}

    rows: dict[str, list[dict[str, Any]]] = {"b1": [], "b2": []}
    for name, entries in lists.items():
        for entry in entries:
            project = entry["id"].split("/")[0]
            for item in pick.sample(BILLED, pick.choice((0, 1, 2, 3))):
                key = {"p1": "b1", "p2": "b2"}.get(project) or pick.choice(("b1", "b2"))
                if len(rows[key]) >= limit:
                    continue
                amount = D(f"{pick.uniform(-5, 900):.9f}")
                rows[key].append(
                    paid(name, entry["id"], None, f"{amount:f}", project=project)
                    | paid(None, None, None, "0", credits=credits(amount), usd="0")
                    | {
                        "price_item": item,
                        "list": name,
                        "id": entry["id"],
                        "project": project,
                        "amount": f"{amount:f}",
                        "kind": pick.choice(("usage",) * 9 + ("adjustment",)),
                    }
                )
    for key, project in (("b1", "p1"), ("b1", "p3"), ("b2", "p2"), ("b2", None)):
        for item in (FEE_1, FEE_3, FLEXIBLE, "Commitment v1: M1 Memory-optimized Core for 1 Year"):
            rows[key].append(fee(f"{pick.uniform(0, 3000):.9f}", item, project))
        for kind in kinds:
            loose = {kind: f"{-pick.uniform(0, 900):.9f}"}
            region = f"asia-south{kinds.index(kind)}"
            rows[key].append(
                paid(None, None, None, "0", project=project, credits=loose, region=region)
            )
        rows[key].append(paid(None, None, CORE, "12.3", project=project, credits=credits(D(9))))
        rows[key].append(paid(None, None, "Tax", "99", "Support", project=project, kind="tax"))
    rate = D("85")

    def dollars(value: str) -> str:
        return f"{D(value) / rate:.9f}"

    for row in rows["b1"]:
        row["usd"] = dollars(row["amount"])
        row["credits"] = [one | {"usd": dollars(one["amount"])} for one in row["credits"]]
    for row in rows["b2"]:
        row["usd"] = None
        row["credits"] = [one | {"usd": None} for one in row["credits"]]
    return [
        account(*rows["b1"], currency="INR"),
        account(*rows["b2"], currency="EUR", key="b2"),
    ]


@pytest.fixture(scope="module")
def committed() -> dict[str, Any]:
    folder = COMMITTED.parent
    return {
        "prices": load_service_prices(COMMITTED / f"{MUMBAI}.json"),
        "sizes": load_snapshot(folder / f"price_snapshots/{MUMBAI}.json"),
    }


@pytest.mark.parametrize("seed", range(25))
def test_a_random_estate_keeps_the_sums(seed: int, committed: dict[str, Any]) -> None:
    lists = random_estate(seed, 40)
    accounts = random_bill(seed, lists)
    used = committed if seed % 2 else {}
    plan = move(accounts=accounts, **lists, **used)
    # Every resource is in exactly one item.
    listed = sorted(entry["id"] for rows in lists.values() for entry in rows)
    assert sorted(one for item in plan.items for one in item.resources) == listed
    whole = [
        sum(
            D(row["amount"]) + sum((D(c["amount"]) for c in row["credits"]), D(0))
            for row in one["lines"]
        ).quantize(D("0.01"))
        for one in accounts
    ]
    assert [(t.currency, t.total) for t in plan.totals] == [("EUR", whole[1]), ("INR", whole[0])]
    turned = {name: rows[::-1] for name, rows in lists.items()}
    bills = [one | {"lines": one["lines"][::-1]} for one in accounts[::-1]]
    again = move(accounts=bills, **turned, **used)
    for one in fields(GcpMovePlan):
        assert getattr(plan, one.name) == getattr(again, one.name), one.name


def largest_mixed_file() -> bytes:
    lists = random_estate(1, 5000)
    lists["disks"] = lists["disks"][:15_000]  # room for the bill in the 20 MiB of a file
    return encode(inventory_file(random_bill(1, lists, 8_000), **lists))


@pytest.mark.benchmark
@pytest.mark.parametrize("project", ["p1", None])
def test_many_discounts_without_a_resource_take_bounded_time(project: str | None) -> None:
    """Each is about every server of its project. Going through them for each line took 24 s."""
    credits = {"COMMITTED_USAGE_DISCOUNT": "-1"}
    rows = [
        paid(None, None, None, "0", project=project, credits=credits, region=f"r{n}")
        for n in range(45_000)
    ]
    servers = [vm(f"w{n}") for n in range(5_000)]
    data = encode(inventory_file([account(*rows)], servers=servers))
    inventory = parse_gcp_inventory(data)
    assert isinstance(inventory, GcpInventory), inventory
    started = time.process_time()
    plan = plan_gcp_move(inventory, PRICES, SIZES, MUMBAI)
    seconds = time.process_time() - started
    print(f"{len(data) / 2**20:.1f} MiB of discounts: {seconds:.2f} s")
    assert all("commitment_fee_missing" in one.reasons for one in plan.items)
    assert seconds < 8


@pytest.mark.benchmark
@pytest.mark.parametrize("build", [largest_mixed_file, large_estate])
def test_the_largest_file_takes_bounded_time(build: Any, committed: dict[str, Any]) -> None:
    data = build()
    inventory = parse_gcp_inventory(data)
    assert isinstance(inventory, GcpInventory), inventory
    started = time.process_time()
    plan = plan_gcp_move(inventory, committed["prices"], committed["sizes"], MUMBAI)
    seconds = time.process_time() - started
    print(f"{len(data) / 2**20:.1f} MiB, {len(plan.items)} items: {seconds:.2f} s")
    check(plan)
    assert len(plan.items) >= 15_000
    assert seconds < 15
