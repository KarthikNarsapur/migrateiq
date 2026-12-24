"""What the bill says about load balancers, NAT gateways, addresses, snapshots, EFS and transfer.

The bill has these by usage type and Region, not by resource. Pure code.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from migrateiq.core.aws_inventory import AwsInventory, CostLine
from migrateiq.core.service_prices import BILLED_ITEMS, USAGE_PREFIX, ServicePrices, TieredPrice

LOAD_BALANCING = "Amazon Elastic Load Balancing"
TRANSFER = "transfer"
# What the customer pays has to be near the list price, or the usage is not what we take it for, or
# is in another unit. No discount goes below the first.
MIN_PAID_TO_LIST = Decimal("0.2")
MAX_PAID_TO_LIST = Decimal("1.25")
_KIND_OF_BALANCER = "load_balancer"


@dataclass(frozen=True, slots=True)
class Usage:
    """One usage type in one Region, for the whole month."""

    region: str
    service: str
    name: str  # the usage type without the prefix of its Region
    group: str  # with `items`, what the price list calls it
    items: tuple[str, ...]  # several when the usage type does not tell which one it is
    amount: Decimal
    quantity: Decimal


def usage_group(line: CostLine) -> str | None:
    """None for a line that is not one of these services."""
    known = BILLED_ITEMS.get((line.service, USAGE_PREFIX.sub("", line.usage_type)))
    return known[0] if known else None


def transfer_kind(line: CostLine) -> str | None:
    """Where the data went: "internet", "zones" or "regions". None when it is not transfer that we
    know."""
    name = line.usage_type
    if name.endswith("AWS-Out-Bytes"):  # "APS3-USE1-AWS-Out-Bytes"
        return "regions"
    ends = {"DataTransfer-Out-Bytes": "internet", "DataTransfer-Regional-Bytes": "zones"}
    return ends.get(USAGE_PREFIX.sub("", name))


def read_usage(inventory: AwsInventory) -> dict[tuple[str, str, str], Usage]:
    """By Region, service and usage type. Net amounts, when the bill has them for every line."""
    lines = inventory.cost.lines
    net = all(line.net_amortized is not None for line in lines)
    sums: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = {}
    for line in lines:
        if usage_group(line) is None:
            continue
        key = line.region, line.service, USAGE_PREFIX.sub("", line.usage_type)
        amount = line.net_amortized if net and line.net_amortized is not None else line.amortized
        before = sums.get(key, (Decimal(0), Decimal(0)))
        sums[key] = before[0] + amount, before[1] + line.usage
    kinds = _balancer_kinds(inventory)
    found = {}
    for key, (amount, quantity) in sums.items():
        group, items = BILLED_ITEMS[key[1], key[2]]
        if group == _KIND_OF_BALANCER:
            here = tuple(i for i in items if i.partition("_")[0] in kinds.get(key[0], ()))
            items = here or items
        found[key] = Usage(*key, group, items, amount, quantity)
    return found


def _balancer_kinds(inventory: AwsInventory) -> Mapping[str, set[str]]:
    """The kinds in each Region whose list of load balancers was read."""
    unread = {r.region for r in inventory.regions if "load_balancers" in r.unread}
    kinds: dict[str, set[str]] = {}
    for one in inventory.load_balancers:
        if one.region not in unread:
            kinds.setdefault(one.region, set()).add(one.type)
    return kinds


def dearest(prices: ServicePrices, usage: Usage) -> TieredPrice | None:
    """Of the kinds in the table, and AWS can sell a dearer one. None when one has no price."""
    found = [prices.unit_price(usage.group, item) for item in usage.items]
    known = [one for one in found if one is not None]
    if len(known) < len(found):
        return None
    return max(known, key=lambda one: one.cost(max(usage.quantity, Decimal(0))))


def fits(paid_to_list: Decimal) -> bool:
    return MIN_PAID_TO_LIST <= paid_to_list <= MAX_PAID_TO_LIST
