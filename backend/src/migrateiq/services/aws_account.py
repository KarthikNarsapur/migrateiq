"""The stored result of an AWS account assessment. docs/aws-assessment-api.md is the contract."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from migrateiq.core.aws_inventory import AwsInventory, AwsServer, summarise
from migrateiq.core.pricing import COST_EXPLORER_SOURCE
from migrateiq.services.models import KIND_AWS_ACCOUNT

MAX_COST_ROWS = 50
MAX_SERVERS_SHOWN = 500
_CENT = Decimal("0.01")


def money(value: Decimal | None) -> str | None:
    # Adding zero turns "-0.00" into "0.00".
    return None if value is None else str(value.quantize(_CENT, rounding=ROUND_HALF_UP) + 0)


def _cost_rows(totals: Mapping[str, Decimal]) -> list[dict[str, Any]]:
    """`totals` is sorted, largest first."""
    rows = list(totals.items())
    shown, others = rows[:MAX_COST_ROWS], rows[MAX_COST_ROWS:]
    if others:
        shown.append(("Other", sum((amount for _, amount in others), Decimal(0))))
    return [{"name": name, "amount": money(amount)} for name, amount in shown]


def _server_order(server: AwsServer) -> tuple[str, bool, str, str]:
    """Region, then name, then id. Servers without a name come last in their Region."""
    return server.region, server.name is None, server.name or "", server.id


def aws_account_document(assessment_id: str, inventory: AwsInventory) -> dict[str, Any]:
    summary = summarise(inventory)
    servers = sorted(inventory.servers, key=_server_order)[:MAX_SERVERS_SHOWN]
    return {
        "assessment_id": assessment_id,
        "kind": KIND_AWS_ACCOUNT,
        # Checked again before the result is shown (services/results.py).
        "customer_presentable": True,
        "pricing_source": COST_EXPLORER_SOURCE,
        "aws": {
            "label": inventory.label,
            "collected_at": inventory.collected_at.isoformat().replace("+00:00", "Z"),
            "complete": not summary.incomplete,
            "unread": [
                {"region": region, "parts": list(parts)} for region, parts in summary.unread.items()
            ],
            "counts": {
                "servers": summary.servers,
                "disks": summary.disks,
                "databases": summary.databases,
                "buckets": summary.buckets,
                "commitments": summary.commitments,
                **(summary.network or {}),
            },
            "cost": {
                "status": inventory.cost.status,
                "month": summary.month,
                "currency": summary.currency,
                "total": money(summary.monthly_cost),
                "net_total": money(summary.net_monthly_cost),
                "credits": money(summary.credits),
                "by_service": _cost_rows(summary.cost_by_service),
                "by_region": _cost_rows(summary.cost_by_region),
            },
            "servers": [
                {
                    "id": server.id,
                    "name": server.name,
                    "region": server.region,
                    "type": server.type,
                    "state": server.state,
                    "platform": server.platform,
                    "cpu_average": server.cpu.average if server.cpu else None,
                    "cpu_p95": server.cpu.p95 if server.cpu else None,
                }
                for server in servers
            ],
            "servers_shown": len(servers),
        },
    }
